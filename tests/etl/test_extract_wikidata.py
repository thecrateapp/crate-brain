from __future__ import annotations

import bz2
import json
import os

import pyarrow.parquet as pq
import pytest

from src.etl import extract_wikidata
from src.etl.extract_wikidata import run
from src.etl.snapshot import SourceError, part_paths, read_manifest

MBID = "b071f9fa-14b0-4217-8e97-eb41da73f598"


def statement(value, rank="normal"):
    if isinstance(value, str) and value.startswith("Q"):
        value = {"entity-type": "item", "id": value}
    return {"mainsnak": {"datavalue": {"value": value}}, "rank": rank}


def entity(qid, claims=None, labels=None, sitelinks=None):
    return {"type": "item", "id": qid,
            "labels": {lang: {"language": lang, "value": value}
                       for lang, value in (labels or {}).items()},
            "claims": claims or [],  # the dumps write an empty map as []
            "sitelinks": {site: {"site": site, "title": "T"} for site in sitelinks or ()}
            or []}


def write_dump(path, entities, extra_lines=()):
    lines = [json.dumps(e, separators=(",", ":")) + "," for e in entities] + list(extra_lines)
    path.write_bytes(bz2.compress(("[\n" + "\n".join(lines) + "\n]\n").encode()))
    return path


def table(root, source, name):
    return [row for path in part_paths(root, source, name) for row in pq.read_table(path).to_pylist()]


ARTIST = entity("Q1", {
    "P434": [statement(MBID.upper())],
    "P136": [statement("Q10"), statement("Q11", "preferred"), statement("Q99", "deprecated"),
             {"mainsnak": {"snaktype": "novalue"}, "rank": "normal"}],
    "P495": [statement("Q20")],
    "P31": [statement("Q5")],
})
OTHERS = [entity("Q10", labels={"en": "rock music", "es": "rock"}),
          entity("Q11", labels={"mul": "Blues"}),
          entity("Q20", {"P297": [statement("GB")]}, {"en": "United Kingdom"}),
          entity("Q5", labels={"en": "human"}),
          entity("Q99", labels={"en": "old"})]


@pytest.fixture
def root(tmp_path):
    run(write_dump(tmp_path / "d.json.bz2", [ARTIST, *OTHERS]), tmp_path / "snap", threads=2)
    return tmp_path / "snap"


def test_only_entities_with_a_musicbrainz_id_are_artists(root):
    assert table(root, "wikidata_artist", "artists") == [
        {"qid": "Q1", "mbid": MBID, "kind": "artist", "sitelinks": None}]


def test_claims_keep_rank_and_order_and_drop_deprecated(root):
    claims = [(c["property"], c["target"], c["preferred"], c["ordinal"])
              for c in table(root, "wikidata_artist", "claims")]
    assert claims == [("P136", "Q10", False, 0), ("P136", "Q11", True, 1), ("P495", "Q20", False, 0)]


def test_terms_cover_referenced_items_only(root):
    terms = {t["qid"]: (t["label"], t["iso"]) for t in table(root, "wikidata_term", "terms")}
    assert terms == {"Q10": ("rock music", None), "Q11": ("Blues", None),
                     "Q20": ("United Kingdom", "GB")}


RG = "6b3e4f1a-0000-4000-8000-000000000001"
RECORDING = "6b3e4f1a-0000-4000-8000-000000000002"
WIKIPEDIAS = ("enwiki", "eswiki", "be_x_oldwiki")
# The same site key for a project that is not a Wikipedia, and the shared ones.
NOT_WIKIPEDIAS = ("commonswiki", "wikidatawiki", "specieswiki", "enwikiquote", "enwikisource",
                  "enwiktionary")


def sitelink_tables(tmp_path, entities):
    run(write_dump(tmp_path / "d.json.bz2", entities), tmp_path / "snap", threads=2)
    return {(row["kind"], row["mbid"]): row["sitelinks"]
            for row in table(tmp_path / "snap", "wikidata_artist", "artists")}


def test_sitelinks_are_counted_per_entity(tmp_path):
    found = sitelink_tables(tmp_path, [entity(
        "Q1", {"P434": [statement(MBID)]}, sitelinks=(*WIKIPEDIAS, *NOT_WIKIPEDIAS))])
    # Only the Wikipedia language editions count, not Commons, Wikidata or the sister projects.
    assert found == {("artist", MBID): 3}


def test_an_entity_without_sitelinks_has_none(tmp_path):
    found = sitelink_tables(tmp_path, [
        entity("Q1", {"P434": [statement(MBID)]}),
        entity("Q2", {"P436": [statement(RG)]}, sitelinks=NOT_WIKIPEDIAS)])
    assert found == {("artist", MBID): None, ("album", RG): None}


def test_a_release_group_entity_is_kept_through_p436(tmp_path):
    found = sitelink_tables(tmp_path, [
        entity("Q2", {"P436": [statement(RG.upper())]}, sitelinks=("enwiki", "dewiki"))])
    assert found == {("album", RG): 2}


def test_a_recording_entity_is_kept_through_p4404(tmp_path):
    found = sitelink_tables(tmp_path, [
        entity("Q3", {"P4404": [statement(RECORDING)]}, sitelinks=("enwiki",))])
    assert found == {("recording", RECORDING): 1}


def test_only_artists_contribute_claims(tmp_path):
    run(write_dump(tmp_path / "d.json.bz2", [
        entity("Q2", {"P436": [statement(RG)], "P136": [statement("Q10")]}),
        entity("Q10", labels={"en": "rock music"})]), tmp_path / "snap", threads=2)
    assert table(tmp_path / "snap", "wikidata_artist", "claims") == []


BAD_ARTIST = '{"type":"item","id":"Q2","claims":{"P434": nope'
BAD_TERMS = [f'{{"type":"item","id":"{qid}","labels": nope' for qid in ("Q10", "Q11", "Q20")]
# Lines neither pass decodes: they must not dilute the error ratio.
SKIPPED = [json.dumps(entity(f"Q{n}"), separators=(",", ":")) for n in range(1000, 6000)]


def artists(count):
    return [entity(f"Q{n}", {"P434": [statement(MBID)]}) for n in range(1000, 1000 + count)]


def interrupt(monkeypatch, scan, after):
    """Make the ``scan``-th pass over the dump die once line ``after`` is read."""
    original, calls = extract_wikidata._lines, []

    def lines(dump, threads):
        calls.append(dump)
        for number, line in original(dump, threads):
            if len(calls) == scan and number > after:
                raise OSError("interrupted")
            yield number, line

    monkeypatch.setattr(extract_wikidata, "_lines", lines)


def test_bad_artist_line_is_counted(tmp_path):
    dump = write_dump(tmp_path / "d.json.bz2", artists(2000), [BAD_ARTIST])
    run(dump, tmp_path / "snap", threads=2)
    assert read_manifest(tmp_path / "snap", "wikidata_artist")["errors"] == 1


def test_artist_errors_are_measured_against_decoded_lines(tmp_path):
    dump = write_dump(tmp_path / "d.json.bz2", [ARTIST], [*SKIPPED, BAD_ARTIST])

    with pytest.raises(SourceError, match="wikidata_artist"):
        run(dump, tmp_path / "snap", threads=2)
    assert read_manifest(tmp_path / "snap", "wikidata_artist")["completed"] is False


def test_every_term_line_failing_fails_the_source(tmp_path):
    dump = write_dump(tmp_path / "d.json.bz2", [ARTIST], [*SKIPPED, *BAD_TERMS])

    for _ in range(2):  # running again must not complete it either
        with pytest.raises(SourceError, match="wikidata_term"):
            run(dump, tmp_path / "snap", threads=2)
        assert read_manifest(tmp_path / "snap", "wikidata_term")["completed"] is False


def test_errors_before_an_interruption_still_count(tmp_path, monkeypatch):
    dump = write_dump(tmp_path / "d.json.bz2", [ARTIST], [*BAD_TERMS, *SKIPPED])
    monkeypatch.setattr(extract_wikidata, "CHECKPOINT_LINES", 100)
    interrupt(monkeypatch, scan=2, after=250)
    with pytest.raises(OSError):
        run(dump, tmp_path / "snap", batch_records=100, threads=2)
    assert read_manifest(tmp_path / "snap", "wikidata_term")["errors"] == 3
    monkeypatch.undo()

    with pytest.raises(SourceError, match="wikidata_term"):
        run(dump, tmp_path / "snap", batch_records=100, threads=2)
    assert read_manifest(tmp_path / "snap", "wikidata_term")["completed"] is False


def test_lines_decoded_before_an_interruption_still_count(tmp_path, monkeypatch):
    dump = write_dump(tmp_path / "d.json.bz2", artists(1500), [BAD_ARTIST])
    interrupt(monkeypatch, scan=1, after=1400)
    with pytest.raises(OSError):
        run(dump, tmp_path / "snap", batch_records=100, threads=2)
    assert read_manifest(tmp_path / "snap", "wikidata_artist")["position"] > 1200
    monkeypatch.undo()

    run(dump, tmp_path / "snap", batch_records=100, threads=2)
    manifest = read_manifest(tmp_path / "snap", "wikidata_artist")
    assert (manifest["completed"], manifest["errors"], manifest["decoded"]) == (True, 1, 1501)


def test_truncated_dump_leaves_source_incomplete(tmp_path):
    dump = write_dump(tmp_path / "d.json.bz2",
                      [entity(f"Q{n}", labels={"en": os.urandom(60).hex()}) for n in range(20000)])
    data = dump.read_bytes()
    dump.write_bytes(data[: len(data) // 2])

    with pytest.raises(Exception):
        run(dump, tmp_path / "snap", threads=2)
    assert not (read_manifest(tmp_path / "snap", "wikidata_artist") or {}).get("completed")
