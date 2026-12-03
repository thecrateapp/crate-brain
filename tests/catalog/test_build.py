from __future__ import annotations

import json
import sqlite3
from datetime import date

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.catalog.build import CatalogError, Control, build
from src.common.names import normalize_name
from src.merge import build_canonical
from tests.merge.conftest import build_root, sample_tables

TODAY = date(2026, 12, 3)


def make_canonical(root, tables=None):
    build_root(root, tables or sample_tables())
    build_canonical.run(root, TODAY)
    return root / "canonical"


@pytest.fixture
def canonical(tmp_path):
    return make_canonical(tmp_path / "2026-12-03")


@pytest.fixture
def out(tmp_path):
    return tmp_path / "catalog"


@pytest.fixture
def db(canonical, out):
    connection = sqlite3.connect(build(canonical, out, 1, []))
    yield connection
    connection.close()


def test_punctuation_only_names_stay_distinct():
    assert normalize_name("!!!") and normalize_name("!!!") != normalize_name("†††")


def test_latin_accents_fold():
    assert normalize_name("Motörhead") == "motorhead"


def test_dakuten_is_preserved():
    assert normalize_name("が") != normalize_name("か")
    assert normalize_name("がくや") == "がくや"


def test_separators():
    assert normalize_name("  AC/DC ") == "ac dc"


def test_local_only_artist_is_in_catalog(db):
    assert db.execute("select local_priority from artists where mbid='LOCAL'").fetchone() == (1,)


def test_names_aliases_and_fts(db):
    rows = db.execute("select name_norm, kind from names where mbid='A' order by kind").fetchall()
    assert rows == [("alias a", "alias"), ("artist a", "name")]
    assert db.execute("select mbid from names_fts where names_fts match '\"alias\"'").fetchall() == [("A",)]


def test_profile_counts_and_meta(db):
    rg_count, has_genres, profile = db.execute(
        "select rg_count, has_genres, profile_json from artists where mbid='A'").fetchone()
    assert (rg_count, has_genres) == (2, 1) and "rock" in json.loads(profile)["genres"]
    meta = dict(db.execute("select key, value from meta"))
    assert meta["catalog_version"] == "2026-12-03" and json.loads(meta["missing_sources"]) == []
    assert db.execute("select count(*) from vocabulary").fetchone()[0] > 0


def test_unchanged_rebuild_has_no_changes(tmp_path):
    a, b = make_canonical(tmp_path / "a"), make_canonical(tmp_path / "b")
    assert build_canonical.changed_artists(a, b) == ([], [], [])


def test_changed_tag_is_reported(tmp_path):
    tables = sample_tables()
    tables["mb_artist"]["tags"].append({"mbid": "A", "tag": "pop", "votes": 40, "is_genre": True})
    a = make_canonical(tmp_path / "a")
    c = make_canonical(tmp_path / "c", tables)
    assert build_canonical.changed_artists(a, c) == ([], ["A"], [])


def test_failed_control_keeps_previous_catalog(canonical, out):
    previous = build(canonical, out, 1, [])
    with pytest.raises(CatalogError):
        build(canonical, out, 1, [Control("A", "Narnia", "rock")])
    assert (out / "catalog.sqlite").resolve() == previous.resolve()
    assert sorted(p.name for p in out.iterdir()) == ["catalog-2026-12-03.sqlite", "catalog.sqlite"]


def test_passing_control_and_rebuild_keeps_both_versions(canonical, out):
    first = build(canonical, out, 1, [])
    second = build(canonical, out, 1, [Control("LOCAL", "Spain", "")])
    assert first != second and first.exists()
    assert (out / "catalog.sqlite").resolve() == second.resolve()


def test_too_few_artists_is_rejected(canonical, out):
    with pytest.raises(CatalogError):
        build(canonical, out, 1_000, [])


def test_peak_era_without_its_own_source_is_rejected(canonical, out):
    path = canonical / "artists.parquet"
    rows = pq.read_table(path).to_pylist()
    profile = json.loads(rows[0]["profile_json"])
    profile["era"] = {"active_decades": ["1990s"], "peak_era": "1990s"}
    facets = {**json.loads(rows[0]["facets_json"]), "era": {"sources": ["x"], "confidence": "high"}}
    facets.pop("era.peak", None)
    rows[0].update(profile_json=json.dumps(profile), facets_json=json.dumps(facets))
    pq.write_table(pa.Table.from_pylist(rows, schema=pq.read_schema(path)), path)
    with pytest.raises(CatalogError, match="era.peak"):
        build(canonical, out, 1, [])


@pytest.mark.parametrize("field,value", [("labels", ["Decca"]), ("language", "English")])
def test_new_facets_without_source_are_rejected(canonical, out, field, value):
    path = canonical / "artists.parquet"
    rows = pq.read_table(path).to_pylist()
    profile = json.loads(rows[0]["profile_json"])
    profile[field] = value
    rows[0]["profile_json"] = json.dumps(profile)
    pq.write_table(pa.Table.from_pylist(rows, schema=pq.read_schema(path)), path)
    with pytest.raises(CatalogError, match=field):
        build(canonical, out, 1, [])


def test_facet_without_source_is_rejected(canonical, out):
    path = canonical / "artists.parquet"
    rows = pq.read_table(path).to_pylist()
    for row in rows:
        row["facets_json"] = "{}"
    pq.write_table(pa.Table.from_pylist(rows, schema=pq.read_schema(path)), path)
    with pytest.raises(CatalogError):
        build(canonical, out, 1, [])
