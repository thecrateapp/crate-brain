from __future__ import annotations

import bz2
import json
import os

import pyarrow.parquet as pq
import pytest

from src.etl.extract_wikidata import run
from src.etl.snapshot import part_paths, read_manifest

MBID = "b071f9fa-14b0-4217-8e97-eb41da73f598"


def statement(value, rank="normal"):
    if isinstance(value, str) and value.startswith("Q"):
        value = {"entity-type": "item", "id": value}
    return {"mainsnak": {"datavalue": {"value": value}}, "rank": rank}


def entity(qid, claims=None, labels=None):
    return {"type": "item", "id": qid,
            "labels": {lang: {"language": lang, "value": value}
                       for lang, value in (labels or {}).items()},
            "claims": claims or []}  # the dumps write an empty map as []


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
    assert table(root, "wikidata_artist", "artists") == [{"qid": "Q1", "mbid": MBID}]


def test_claims_keep_rank_and_order_and_drop_deprecated(root):
    claims = [(c["property"], c["target"], c["preferred"], c["ordinal"])
              for c in table(root, "wikidata_artist", "claims")]
    assert claims == [("P136", "Q10", False, 0), ("P136", "Q11", True, 1), ("P495", "Q20", False, 0)]


def test_terms_cover_referenced_items_only(root):
    terms = {t["qid"]: (t["label"], t["iso"]) for t in table(root, "wikidata_term", "terms")}
    assert terms == {"Q10": ("rock music", None), "Q11": ("Blues", None),
                     "Q20": ("United Kingdom", "GB")}


def test_bad_artist_line_is_counted(tmp_path):
    filler = [entity(f"Q{n}") for n in range(2000)]
    dump = write_dump(tmp_path / "d.json.bz2", filler, ['{"id":"Q1","claims":{"P434": nope'])
    run(dump, tmp_path / "snap", threads=2)
    assert read_manifest(tmp_path / "snap", "wikidata_artist")["errors"] == 1


def test_truncated_dump_leaves_source_incomplete(tmp_path):
    dump = write_dump(tmp_path / "d.json.bz2",
                      [entity(f"Q{n}", labels={"en": os.urandom(60).hex()}) for n in range(20000)])
    data = dump.read_bytes()
    dump.write_bytes(data[: len(data) // 2])

    with pytest.raises(Exception):
        run(dump, tmp_path / "snap", threads=2)
    assert not (read_manifest(tmp_path / "snap", "wikidata_artist") or {}).get("completed")
