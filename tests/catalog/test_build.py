from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import date

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.catalog import build as catalog_build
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


@pytest.fixture
def broken_integrity_check(monkeypatch):
    """Damage every candidate built from now on: an index that disagrees with its table."""
    load = catalog_build._load

    def load_then_damage(db, canonical):
        load(db, canonical)
        db.commit()
        db.execute("PRAGMA writable_schema=ON")
        db.execute("UPDATE sqlite_master SET sql='CREATE INDEX names_norm ON names(mbid)' "
                   "WHERE name='names_norm'")
        db.commit()
        db.execute("PRAGMA writable_schema=RESET")

    monkeypatch.setattr(catalog_build, "_load", load_then_damage)


def catalogs(out):
    return sorted(path.name for path in out.glob("catalog-*.sqlite"))


def seed(out, *versions):
    """Stand-ins for earlier publications; pruning only looks at their names."""
    out.mkdir(parents=True, exist_ok=True)
    for version in versions:
        (out / f"catalog-{version}.sqlite").write_bytes(b"")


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


def test_publication_keeps_two_previous_versions(canonical, out):
    for _ in range(4):
        build(canonical, out, 1, [])
    assert len(list(out.glob("catalog-*.sqlite"))) == 3


def test_names_freed_by_pruning_are_not_reused(canonical, out):
    published = [build(canonical, out, 1, []).name for _ in range(6)]
    assert published == ["catalog-2026-12-03.sqlite",
                         *(f"catalog-2026-12-03-{number}.sqlite" for number in range(2, 7))]
    assert catalogs(out) == sorted(published[-3:])
    assert (out / "catalog.sqlite").resolve().name == published[-1]


def test_previous_versions_are_ordered_by_date_then_number(canonical, out):
    seed(out, "2026-12-01", "2026-12-02", "2026-12-02-2", "2026-12-02-10")
    # Modification times say the opposite of the names, and must not count.
    for age, version in enumerate(("2026-12-02-10", "2026-12-02-2", "2026-12-02", "2026-12-01")):
        os.utime(out / f"catalog-{version}.sqlite", (1_000_000 + age, 1_000_000 + age))
    build(canonical, out, 1, [])
    assert catalogs(out) == [f"catalog-{version}.sqlite"
                             for version in ("2026-12-02-10", "2026-12-02-2", "2026-12-03")]


def test_a_newer_date_outranks_a_higher_number(canonical, out):
    seed(out, "2026-11-30-10", "2026-12-01", "2026-12-02")
    build(canonical, out, 1, [], keep_previous=1)
    assert catalogs(out) == ["catalog-2026-12-02.sqlite", "catalog-2026-12-03.sqlite"]


def test_the_published_file_is_never_pruned(canonical, out):
    seed(out, "2027-01-01", "2027-01-01-2", "2027-02-01")
    published = build(canonical, out, 1, [])
    assert published.name == "catalog-2026-12-03.sqlite" and published.stat().st_size > 0
    assert catalogs(out) == [f"catalog-{version}.sqlite"
                             for version in ("2026-12-03", "2027-01-01-2", "2027-02-01")]


def test_only_files_named_by_the_builder_are_pruned(canonical, out):
    seed(out, "2026-01-01", "backup", "2026-01-01-old", "2026-01-01-1", "2026-01-01-02")
    (out / "catalog-2026-01-01.sqlite.bak").write_bytes(b"")
    (out / "notes.txt").write_text("keep")
    (out / "catalog-2025-01-01.sqlite").symlink_to("notes.txt")
    (out / "catalog-2025-01-02.sqlite").mkdir()
    build(canonical, out, 1, [], keep_previous=0)
    assert sorted(path.name for path in out.iterdir()) == [
        "catalog-2025-01-01.sqlite", "catalog-2025-01-02.sqlite", "catalog-2026-01-01-02.sqlite",
        "catalog-2026-01-01-1.sqlite", "catalog-2026-01-01-old.sqlite",
        "catalog-2026-01-01.sqlite.bak", "catalog-2026-12-03.sqlite", "catalog-backup.sqlite",
        "catalog.sqlite", "notes.txt"]


def publish_dated(tmp_path, out, *dates):
    """Really publish one catalog per date, each becoming the served one."""
    for day in dates:
        root = tmp_path / day
        canonical = root / "canonical" if root.exists() else make_canonical(root)
        build(canonical, out, 1, [])


def serve(out, target):
    (out / "catalog.sqlite").unlink()
    (out / "catalog.sqlite").symlink_to(target)


def served(out):
    return (out / "catalog.sqlite").resolve().name


def dated(*versions):
    return [f"catalog-{version}.sqlite" for version in versions]


@pytest.mark.parametrize("absolute", [False, True])
def test_rolled_back_version_survives_the_next_publication(tmp_path, out, absolute):
    publish_dated(tmp_path, out, "2026-12-01", "2026-12-02", "2026-12-03")
    name = "catalog-2026-12-01.sqlite"
    serve(out, out.resolve() / name if absolute else name)
    publish_dated(tmp_path, out, "2026-12-04")
    assert catalogs(out) == dated("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04")
    assert served(out) == "catalog-2026-12-04.sqlite"
    # It is no longer the served one, so the next publication lets it go.
    publish_dated(tmp_path, out, "2026-12-05")
    assert catalogs(out) == dated("2026-12-03", "2026-12-04", "2026-12-05")


def test_served_older_date_survives_the_next_publication(tmp_path, out):
    publish_dated(tmp_path, out, "2026-12-01", "2026-12-02", "2026-12-03", "2026-11-01")
    assert served(out) == "catalog-2026-11-01.sqlite"
    publish_dated(tmp_path, out, "2026-11-02")
    assert catalogs(out) == dated("2026-11-01", "2026-11-02", "2026-12-02", "2026-12-03")


def test_unserved_files_cannot_push_out_the_served_catalog(tmp_path, out, monkeypatch):
    publish_dated(tmp_path, out, "2026-12-01")

    def refuse(*args, **kwargs):
        raise OSError("symlink refused")

    with monkeypatch.context() as patch:
        patch.setattr(catalog_build.os, "symlink", refuse)
        for day in ("2026-12-02", "2026-12-03", "2026-12-04"):
            with pytest.raises(OSError, match="symlink refused"):
                publish_dated(tmp_path, out, day)
    assert served(out) == "catalog-2026-12-01.sqlite"
    publish_dated(tmp_path, out, "2026-12-05")
    assert catalogs(out) == dated("2026-12-01", "2026-12-03", "2026-12-04", "2026-12-05")


def test_negative_keep_previous_is_refused(canonical, out):
    with pytest.raises(ValueError):
        build(canonical, out, 1, [], keep_previous=-1)
    assert not out.exists()


def test_failed_publication_prunes_nothing(canonical, out):
    seed(out, "2026-12-01", "2026-12-02")
    with pytest.raises(CatalogError):
        build(canonical, out, 1_000, [], keep_previous=0)
    assert catalogs(out) == ["catalog-2026-12-01.sqlite", "catalog-2026-12-02.sqlite"]


def test_corrupt_candidate_is_not_published(canonical, out, broken_integrity_check):
    with pytest.raises(CatalogError):
        build(canonical, out, 1, [])


def test_corrupt_candidate_keeps_previous_catalog(canonical, out, request):
    previous = build(canonical, out, 1, [])
    request.getfixturevalue("broken_integrity_check")
    with pytest.raises(CatalogError, match="integrity"):
        build(canonical, out, 1, [], keep_previous=0)
    assert (out / "catalog.sqlite").resolve() == previous.resolve()
    assert sorted(p.name for p in out.iterdir()) == ["catalog-2026-12-03.sqlite", "catalog.sqlite"]


def test_canonical_run_reports_peak_memory(tmp_path, capsys):
    make_canonical(tmp_path / "2026-12-03")
    assert re.search(r"canonical: .*peak memory [\d,]+ MB", capsys.readouterr().out)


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
    facets = json.loads(rows[0]["facets_json"])
    facets.pop(field, None)
    rows[0].update(profile_json=json.dumps(profile), facets_json=json.dumps(facets))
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
