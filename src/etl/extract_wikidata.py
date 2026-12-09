"""Extract Wikidata facts for MusicBrainz artists from the full JSON dump.

The dump is never expanded on disk: ``indexed_bzip2`` decompresses blocks in
parallel in memory, one entity per line, and only the extracted rows are kept.
Two passes: the first keeps entities carrying a MusicBrainz artist ID (P434)
and their claims; the second reads the labels of the items those claims name.
Lines of no interest are discarded without being decoded.
"""
from __future__ import annotations

import argparse
import os
import re
from pathlib import Path
from typing import Any, Callable, Iterator

import indexed_bzip2
import msgspec
import pyarrow as pa
import pyarrow.parquet as pq

from src.etl.snapshot import SnapshotWriter, SourceError, part_paths

ARTIST_SOURCE = "wikidata_artist"
TERM_SOURCE = "wikidata_term"
MUSICBRAINZ_ARTIST_ID = "P434"
# MusicBrainz identifier properties, and what each names. Only artists contribute claims;
# the other two are kept for their sitelink count.
MUSICBRAINZ_IDS = {MUSICBRAINZ_ARTIST_ID: "artist", "P436": "album", "P4404": "recording"}
ID_MARKER = re.compile(rb'"(?:' + b"|".join(p.encode() for p in MUSICBRAINZ_IDS) + rb')"')
# Site keys ending in ``wiki`` that are not a Wikipedia language edition.
NOT_WIKIPEDIAS = frozenset({
    "commonswiki", "wikidatawiki", "specieswiki", "metawiki", "mediawikiwiki", "incubatorwiki",
    "outreachwiki", "foundationwiki", "sourceswiki", "wikimaniawiki", "strategywiki",
    "usabilitywiki", "nostalgiawiki", "donatewiki", "labswiki", "testwiki", "test2wiki"})
# genre, movement, record label, country of origin, place of formation, language
PROPERTIES = ("P135", "P136", "P264", "P495", "P740", "P1412")
ISO_ALPHA2 = "P297"
LANGUAGES = ("en", "mul", "es")
CHECKPOINT_LINES = 100_000
ARTIST_SCHEMAS = {
    # ``kind`` is artist, album (a release group) or recording; ``sitelinks`` counts the
    # Wikipedia language editions and is null for none. Older snapshots have neither.
    "artists": pa.schema([("qid", pa.string()), ("mbid", pa.string()), ("kind", pa.string()),
                          ("sitelinks", pa.int64())]),
    "claims": pa.schema([("qid", pa.string()), ("property", pa.string()), ("target", pa.string()),
                         ("preferred", pa.bool_()), ("ordinal", pa.int32())]),
}
TERM_SCHEMAS = {"terms": pa.schema([("qid", pa.string()), ("label", pa.string()),
                                    ("iso", pa.string())])}


class Datavalue(msgspec.Struct):
    value: Any = None


class Snak(msgspec.Struct):
    datavalue: Datavalue | None = None


class Statement(msgspec.Struct):
    mainsnak: Snak | None = None
    rank: str = "normal"


class Entity(msgspec.Struct):
    id: str | None = None
    # Raw must not be optional: msgspec would then accept only null.
    claims: msgspec.Raw = msgspec.Raw()
    labels: msgspec.Raw = msgspec.Raw()
    sitelinks: msgspec.Raw = msgspec.Raw()


class Label(msgspec.Struct):
    value: str | None = None


ENTITY = msgspec.json.Decoder(Entity)
CLAIMS = msgspec.json.Decoder(dict[str, msgspec.Raw])
STATEMENTS = msgspec.json.Decoder(list[Statement])
LABELS = msgspec.json.Decoder(dict[str, Label])
SITELINKS = msgspec.json.Decoder(dict[str, msgspec.Raw])


def _sitelink_count(raw: msgspec.Raw) -> int | None:
    """Wikipedia language editions of the entity; ``None`` when it has none."""
    sites = _mapping(raw, SITELINKS)
    count = sum(1 for site in sites if site.endswith("wiki") and site not in NOT_WIKIPEDIAS)
    return count or None


def _mapping(raw: msgspec.Raw, decoder) -> dict:
    """The dumps write an empty map as ``[]``."""
    data = bytes(raw)
    return decoder.decode(data) if data.startswith(b"{") else {}


def _values(claims: dict, prop: str) -> list[tuple[Any, bool]]:
    """``(value, preferred)`` of each statement that has a value and is not deprecated."""
    if prop not in claims:
        return []
    result = []
    for statement in STATEMENTS.decode(claims[prop]):
        datavalue = statement.mainsnak.datavalue if statement.mainsnak else None
        if statement.rank != "deprecated" and datavalue and datavalue.value is not None:
            result.append((datavalue.value, statement.rank == "preferred"))
    return result


def _artist_rows(line: bytes) -> dict[str, list[dict]]:
    entity = ENTITY.decode(line)
    claims = _mapping(entity.claims, CLAIMS)
    if not entity.id:
        return {}
    sitelinks = _sitelink_count(entity.sitelinks)
    found: dict[str, dict[str, None]] = {}
    for prop, kind in MUSICBRAINZ_IDS.items():
        found[kind] = dict.fromkeys(value.strip().lower() for value, _ in _values(claims, prop)
                                    if isinstance(value, str))
    if not any(found.values()):
        return {}
    mbids = found["artist"]
    members = [{"qid": entity.id, "mbid": mbid, "kind": kind, "sitelinks": sitelinks}
               for kind, values in found.items() for mbid in values]
    rows = []
    for prop in PROPERTIES if mbids else ():
        targets: dict[str, bool] = {}
        for value, preferred in _values(claims, prop):
            if isinstance(value, dict) and value.get("id"):
                targets[value["id"]] = targets.get(value["id"], False) or preferred
        rows.extend({"qid": entity.id, "property": prop, "target": target,
                     "preferred": preferred, "ordinal": ordinal}
                    for ordinal, (target, preferred) in enumerate(targets.items()))
    return {"artists": members, "claims": rows}


def _term_rows(line: bytes) -> dict[str, list[dict]]:
    entity = ENTITY.decode(line)
    labels = _mapping(entity.labels, LABELS)
    ordered = [labels[lang] for lang in LANGUAGES if lang in labels] or list(labels.values())
    label = next((item.value for item in ordered if item.value), None)
    if not label:
        return {}
    codes = [value for value, _ in _values(_mapping(entity.claims, CLAIMS), ISO_ALPHA2)
             if isinstance(value, str)]
    return {"terms": [{"qid": entity.id, "label": label, "iso": codes[0] if codes else None}]}


def _lines(dump: Path, threads: int) -> Iterator[tuple[int, bytes]]:
    closed = False
    with indexed_bzip2.open(str(dump), parallelization=threads or os.cpu_count()) as source:
        for number, line in enumerate(source, start=1):
            closed = closed or line.startswith(b"]")
            yield number, line
    if not closed:
        raise SourceError(f"{dump} ends before the closing bracket: truncated dump")


def _scan(writer: SnapshotWriter, dump: Path, threads: int, wanted: Callable[[bytes], bool],
          convert: Callable[[bytes], dict[str, list[dict]]]) -> None:
    if writer.completed:
        print(f"{writer.source}: already complete", flush=True)
        return
    number = writer.resume_after
    for number, line in _lines(dump, threads):
        if number <= writer.resume_after:
            continue
        if wanted(line):
            writer.count_decoded()
            try:
                writer.add(number, convert(line.rstrip(b",\r\n")))
            except msgspec.DecodeError:
                writer.error(number)
        elif number % CHECKPOINT_LINES == 0:
            writer.add(number, {})
            if number % 5_000_000 == 0:
                print(f"{writer.source}: {number:,} lines", flush=True)
    writer.finish(max(number, writer.position))


def _line_id(line: bytes) -> bytes | None:
    """The entity ID, which the dumps write at the start of the line."""
    start = line.find(b'"id":"', 0, 100)
    if start < 0:
        return None
    end = line.find(b'"', start + 6)
    return line[start + 6:end]


def run(dump: Path, root: Path, batch_records: int = 2_000_000, threads: int = 0) -> None:
    # Most lines are never decoded, so they cannot count towards the error ratio.
    artists = SnapshotWriter(root, ARTIST_SOURCE, dump, ARTIST_SCHEMAS, batch_records=batch_records,
                             errors_over_decoded=True)
    _scan(artists, dump, threads, lambda line: ID_MARKER.search(line) is not None, _artist_rows)

    targets = {target.encode() for path in part_paths(root, ARTIST_SOURCE, "claims")
               for target in pq.read_table(path, columns=["target"]).column("target").to_pylist()}
    print(f"{TERM_SOURCE}: looking up {len(targets):,} referenced items", flush=True)
    terms = SnapshotWriter(root, TERM_SOURCE, dump, TERM_SCHEMAS, batch_records=batch_records,
                           errors_over_decoded=True)
    _scan(terms, dump, threads, lambda line: _line_id(line) in targets, _term_rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", type=Path, default=Path("data/latest-all.json.bz2"))
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-records", type=int, default=2_000_000)
    parser.add_argument("--threads", type=int, default=0, help="0 uses every core")
    args = parser.parse_args()
    run(args.dump, args.snapshot_dir, args.batch_records, args.threads)


if __name__ == "__main__":
    main()
