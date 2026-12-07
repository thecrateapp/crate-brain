from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from dataclasses import replace
from datetime import date

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.catalog import build as catalog_build
from src.catalog.build import CatalogError, Control, build
from src.common.mbid import mbid_key
from src.common.names import normalize_name
from src.merge import build_canonical
from src.merge.scenes import Place, SceneDefinition
from tests.merge.conftest import build_root, sample_tables
from tests.merge.test_canonical_labels import UA, dated_tables
from tests.merge.test_recordings import _release, _track, recording_tables
from tests.merge.test_tracks import track_tables

TODAY = date(2026, 12, 3)


def make_canonical(root, tables=None):
    build_root(root, tables or sample_tables())
    build_canonical.run(root, TODAY, labels=())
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


def test_a_catalog_builds_from_the_public_dumps_without_any_library(tmp_path):
    tables = {name: rows for name, rows in sample_tables().items() if name != "local_library"}
    canonical = make_canonical(tmp_path / "2026-12-03", tables)

    connection = sqlite3.connect(build(canonical, tmp_path / "catalog", 1, []))
    try:
        # Every MusicBrainz artist is there; the library only ever marked some of them.
        assert connection.execute("select count(*) from artists").fetchone()[0] >= 4
        assert connection.execute("select count(*) from artists where local_priority=1"
                                  ).fetchone() == (0,)
        assert connection.execute("select count(*) from artists where mbid='LOCAL'"
                                  ).fetchone() == (0,)
        assert connection.execute("select count(*) from tracks").fetchone() == (0,)
        meta = dict(connection.execute("select key, value from meta"))
        assert "local_library" in json.loads(meta["missing_sources"])
    finally:
        connection.close()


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


@pytest.fixture
def cli(monkeypatch, out):
    """Run the command line on a synthetic canonical, whose artists meet no real control."""
    monkeypatch.setattr(catalog_build, "DEFAULT_CONTROLS", ())

    def run(canonical, *options, min_recordings="0"):
        floor = [] if min_recordings is None else ["--min-recordings", min_recordings]
        monkeypatch.setattr(sys, "argv", ["build", "--canonical", str(canonical),
                                          "--out-dir", str(out), "--min-artists", "1",
                                          *floor, *options])
        catalog_build.main()

    return run


def test_cli_keeps_two_previous_versions_by_default(canonical, cli, out):
    seed(out, "2026-11-01", "2026-11-02", "2026-11-03")
    cli(canonical, "--min-albums", "0")
    assert catalogs(out) == dated("2026-11-02", "2026-11-03", "2026-12-03")


@pytest.mark.parametrize("keep,kept", [
    ("3", ["2026-11-01", "2026-11-02", "2026-11-03", "2026-12-03"]),
    ("0", ["2026-12-03"]),
])
def test_cli_passes_keep_previous_to_the_build(canonical, cli, out, keep, kept):
    seed(out, "2026-11-01", "2026-11-02", "2026-11-03")
    cli(canonical, "--min-albums", "0", "--keep-previous", keep)
    assert catalogs(out) == dated(*kept)


def test_cli_requires_four_million_albums_by_default(releases_canonical, cli, out):
    seed(out, "2026-11-01", "2026-11-02", "2026-11-03")
    with pytest.raises(CatalogError, match="only 2 albums, expected at least 4,000,000"):
        cli(releases_canonical)
    # Nothing published and nothing pruned.
    assert sorted(path.name for path in out.iterdir()) == dated(
        "2026-11-01", "2026-11-02", "2026-11-03")


def test_cli_rejects_fewer_albums_than_asked(releases_canonical, cli, out):
    # The synthetic canonical with titles has two albums.
    seed(out, "2026-11-01")
    with pytest.raises(CatalogError, match="only 2 albums, expected at least 3"):
        cli(releases_canonical, "--min-albums", "3", "--keep-previous", "0")
    assert sorted(path.name for path in out.iterdir()) == dated("2026-11-01")
    cli(releases_canonical, "--min-albums", "2", "--keep-previous", "0")
    assert catalogs(out) == dated("2026-12-03")


def test_cli_can_publish_a_canonical_without_albums_on_purpose(canonical_without_releases, cli,
                                                               out):
    cli(canonical_without_releases, "--min-albums", "0")
    assert served(out) == "catalog-2026-12-03.sqlite"


@pytest.mark.parametrize("option", ["--keep-previous", "--min-albums"])
def test_cli_refuses_negative_numbers(canonical, cli, out, capsys, option):
    with pytest.raises(SystemExit) as stopped:
        cli(canonical, option, "-1")
    assert stopped.value.code == 2
    assert f"argument {option}: must not be negative: -1" in capsys.readouterr().err
    assert not out.exists()


def release_tables_with_titles():
    """Albums rg1 and rg2 with every album facet on rg1, plus the library tracks."""
    tables = track_tables()
    groups = tables["mb_release_group"]
    for group, title in zip(groups["release_groups"], ("Who's Next", "Second Álbum")):
        group["title"] = title
    groups["links"] = [{"rg_mbid": "rg1", "discogs_master_id": 10}]
    return tables


@pytest.fixture
def releases_canonical(tmp_path):
    return make_canonical(tmp_path / "2026-12-03", release_tables_with_titles())


@pytest.fixture
def releases_db(releases_canonical, out):
    connection = sqlite3.connect(build(releases_canonical, out, 1, []))
    yield connection
    connection.close()


@pytest.fixture
def canonical_without_releases(canonical):
    """A canonical directory written before albums and tracks existed."""
    manifest = json.loads((canonical / "manifest.json").read_text(encoding="utf-8"))
    for name in ("albums", "tracks"):
        (canonical / f"{name}.parquet").unlink()
        del manifest[name], manifest[f"{name}_with_genres"]
    (canonical / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return canonical


def rewrite(path, change):
    rows = pq.read_table(path).to_pylist()
    pq.write_table(pa.Table.from_pylist(change(rows), schema=pq.read_schema(path)), path)


def counts(db):
    return {table: db.execute(f"select count(*) from {table}").fetchone()[0]
            for table in ("albums", "tracks")}


def test_albums_are_loaded(releases_db):
    row = releases_db.execute(
        "select artist_mbid, title_norm, first_date, official, profile_json, facets_json "
        "from albums where rg_mbid='rg1'").fetchone()
    assert row[:4] == ("A", normalize_name("Who's Next"), "1971", 1)
    assert json.loads(row[4])["album"] == "Who's Next"
    assert set(json.loads(row[5])) == {
        "genres", "decade", "editions", "discogs_master_id", "labels", "track_count"}


def test_tracks_are_loaded_with_their_facets(releases_db):
    row = releases_db.execute(
        "select recording_mbid, artist_key, title_norm, profile_json, facets_json "
        "from tracks where entity_id='rec1'").fetchone()
    assert row[:3] == ("rec1", "A", normalize_name("Baba O'Riley"))
    assert json.loads(row[3])["track"] == "Baba O'Riley"
    assert set(json.loads(row[4])) == {
        "genres", "audio", "audio.moods", "artist_mbid", "release_group_mbid"}


def test_albums_and_tracks_are_indexed(releases_db):
    leading = {}
    for table in ("albums", "tracks"):
        for index in releases_db.execute(f"pragma index_list({table})").fetchall():
            column = releases_db.execute(f"pragma index_info({index[1]})").fetchone()[2]
            leading.setdefault(table, set()).add(column)
    assert leading == {"albums": {"rg_mbid", "artist_mbid", "title_norm"},
                       "tracks": {"entity_id", "recording_mbid"}}


def test_album_and_track_counts_are_recorded(releases_db):
    meta = dict(releases_db.execute("select key, value from meta"))
    loaded = counts(releases_db)
    assert loaded == {"albums": 2, "tracks": 7}
    assert {table: int(meta[table]) for table in loaded} == loaded


def test_catalog_without_releases_still_publishes(canonical_without_releases, out):
    published = build(canonical_without_releases, out, 1, [])
    db = sqlite3.connect(published)
    try:
        assert counts(db) == {"albums": 0, "tracks": 0}
        meta = dict(db.execute("select key, value from meta"))
    finally:
        db.close()
    assert (meta["albums"], meta["tracks"]) == ("0", "0")


@pytest.mark.parametrize("name", ["albums", "tracks"])
def test_a_file_the_manifest_declares_cannot_be_missing(releases_canonical, out, name):
    (releases_canonical / f"{name}.parquet").unlink()
    with pytest.raises(CatalogError, match=name):
        build(releases_canonical, out, 1, [])
    assert not (out / "catalog.sqlite").exists()


@pytest.mark.parametrize("name", ["albums", "tracks"])
def test_rows_lost_since_the_manifest_are_rejected(releases_canonical, out, name):
    previous = build(releases_canonical, out, 1, [])
    rewrite(releases_canonical / f"{name}.parquet", lambda rows: rows[1:])
    with pytest.raises(CatalogError, match=name):
        build(releases_canonical, out, 1, [], keep_previous=0)
    assert (out / "catalog.sqlite").resolve() == previous.resolve()


def drop_source(path, key, entity, facet):
    """Leave ``facet`` of one row listed but without any source."""
    def change(rows):
        row = next(row for row in rows if row[key] == entity)
        facets = json.loads(row["facets_json"])
        facets[facet] = {"sources": [], "confidence": "high"}
        row["facets_json"] = json.dumps(facets)
        return rows

    rewrite(path, change)


@pytest.mark.parametrize(
    "facet", ["genres", "decade", "editions", "discogs_master_id", "labels", "track_count"])
def test_album_facet_without_source_is_rejected(releases_canonical, out, facet):
    drop_source(releases_canonical / "albums.parquet", "rg_mbid", "rg1", facet)
    with pytest.raises(CatalogError, match=rf"rg1.*'{facet}'"):
        build(releases_canonical, out, 1, [])


@pytest.mark.parametrize(
    "facet", ["genres", "audio", "audio.moods", "artist_mbid", "release_group_mbid"])
def test_track_facet_without_source_is_rejected(releases_canonical, out, facet):
    drop_source(releases_canonical / "tracks.parquet", "entity_id", "rec1", facet)
    with pytest.raises(CatalogError, match=rf"rec1.*'{facet}'"):
        build(releases_canonical, out, 1, [])


def test_the_catalog_has_no_open_label_table(db):
    # Tags name only the featured labels, which have their own table.
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "labels" not in tables and "featured_labels" in tables


MADCHESTER = {"mbid": "B", "tag": "madchester", "votes": 3, "is_genre": False}
NEW_YORK = SceneDefinition(name="new york punk", aliases=(), places=(Place("United States"),),
                           genres=("punk rock",), first_year=1974, last_year=1980, reviewed=True)
DISCOGRAPHY = ("featured_labels", "album_labels", "release_years")


def featured_canonical(root, labels=(UA,)):
    tables = dated_tables()
    tables["mb_artist"]["tags"].append(MADCHESTER)
    build_root(root, tables)
    build_canonical.run(root, TODAY, labels=labels, scenes=(NEW_YORK,))
    return root / "canonical"


@pytest.fixture
def labelled(tmp_path):
    return featured_canonical(tmp_path / "2026-12-03")


@pytest.fixture
def featured_db(labelled, out):
    connection = sqlite3.connect(build(labelled, out, 1, []))
    yield connection
    connection.close()


def rows_of(db, table):
    return db.execute(f"SELECT * FROM {table}").fetchall()


def test_featured_labels_and_memberships_are_loaded(featured_db):
    row = featured_db.execute(
        "SELECT artist_mbid, slug, label_mbid, role, confidence, sources_json, first_year, "
        "first_year_editions, first_year_total, countries_json FROM album_labels "
        "WHERE rg_mbid='rg1'").fetchall()
    assert row == [("A", "united-artists", "L-UA", "original", "high",
                    '["musicbrainz_release"]', 1971, 1, 1, "[]")]
    # Three original discs and an undated one, of two artists.
    assert rows_of(featured_db, "featured_labels") == [(
        "united-artists", "united artists", "[]", '["L-UA"]', "[]", "anywhere", 0, 3, 0, 1, 2)]


def test_release_years_are_loaded(featured_db):
    assert featured_db.execute(
        "SELECT release_mbid, rg_mbid, year, first_year FROM release_years ORDER BY 1"
    ).fetchall() == [("r1", "rg1", 1971, 1971), ("r3", "rg3", 1973, 1973),
                     ("rC", "rgC", 1975, 1975)]


def test_artists_carry_their_principal_decades(featured_db):
    assert featured_db.execute(
        "SELECT principal_decades FROM artists WHERE mbid='A'").fetchone() == ('["1970s"]',)


def test_scene_artists_are_listed_by_slug(featured_db):
    assert featured_db.execute(
        "SELECT mbid FROM scene_artists WHERE slug='madchester'").fetchall() == [("B",)]
    assert featured_db.execute("SELECT * FROM scenes ORDER BY slug").fetchall() == [
        ("madchester", "madchester", None, None, 1),
        ("new-york-punk", "new york punk", 1974, 1980, 0)]


def change_first_relation(canonical, **changes):
    rewrite(canonical / "album_labels.parquet",
            lambda rows: [{**rows[0], **changes}, *rows[1:]])


def test_a_membership_without_source_is_rejected(labelled, out):
    change_first_relation(labelled, sources=[])
    with pytest.raises(CatalogError, match="without a source"):
        build(labelled, out, 1, [])


def test_a_membership_of_an_unknown_label_is_rejected(labelled, out):
    change_first_relation(labelled, slug="unlisted")
    with pytest.raises(CatalogError, match="unlisted"):
        build(labelled, out, 1, [])


@pytest.mark.parametrize("table", ["album_labels", "release_years"])
@pytest.mark.parametrize("loss", ["a row", "the file"])
def test_discography_rows_lost_since_the_manifest_are_rejected(labelled, out, table, loss):
    served = build(labelled, out, 1, [])
    path = labelled / f"{table}.parquet"
    if loss == "a row":
        rewrite(path, lambda rows: rows[1:])
    else:
        path.unlink()
    with pytest.raises(CatalogError, match=table):
        build(labelled, out, 1, [])
    assert (out / "catalog.sqlite").resolve() == served.resolve()


def test_a_canonical_without_discography_still_publishes(labelled, out):
    for name in ("album_labels.parquet", "release_years.parquet", "featured_labels.json",
                 "scenes.json"):
        (labelled / name).unlink()
    manifest = json.loads((labelled / "manifest.json").read_text(encoding="utf-8"))
    for key in ("album_labels", "release_years", "featured_labels", "labels_without_albums"):
        del manifest[key]
    (labelled / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    artists = pq.read_table(labelled / "artists.parquet").drop_columns(["principal_decades"])
    pq.write_table(artists, labelled / "artists.parquet")
    db = sqlite3.connect(build(labelled, out, 1, []))
    assert all(rows_of(db, table) == [] for table in DISCOGRAPHY)
    assert db.execute("SELECT principal_decades FROM artists WHERE mbid='A'").fetchone() == (None,)
    db.close()


def test_an_unreviewed_registry_publishes_empty_tables(tmp_path, out):
    canonical = featured_canonical(tmp_path / "2026-12-03", (replace(UA, reviewed=False),))
    db = sqlite3.connect(build(canonical, out, 1, []))
    assert rows_of(db, "featured_labels") == rows_of(db, "album_labels") == []
    # Edition years do not depend on any label.
    assert rows_of(db, "release_years")
    db.close()


RECORDING_UUID = "00000000-0000-4000-8000-000000000001"


def recording_canonical(root, library=False):
    """Two recordings of A on one official release, one with a duration and one without."""
    tables = recording_tables(
        [_track("r1", RECORDING_UUID, title="Song One"), _track("r1", "rec2", length=None)],
        [_release("r1", "rg1")])
    if not library:
        del tables["local_library"]
    return make_canonical(root, tables)


def test_a_catalog_built_without_a_library_has_recordings(tmp_path, out):
    db = sqlite3.connect(build(recording_canonical(tmp_path / "2026-12-07"), out, 1, [],
                               min_recordings=2))
    rows = {row[0]: row for row in db.execute(
        "SELECT recording_mbid, artist_mbid, title, title_norm, release_mbid, rg_mbid, "
        "track_number, disc_number, length_ms, appearances, prominence FROM recordings")}
    # A canonical UUID is stored as 16 bytes; a fixture identifier stays text.
    assert {type(key) for key in rows} == {bytes, str}
    assert rows[mbid_key(RECORDING_UUID)] == (
        mbid_key(RECORDING_UUID), "A", "Song One", "song one", "r1", "rg1", 1, 1, 200_000, 1, None)
    assert rows["rec2"][8] is None
    assert "WITHOUT ROWID" in db.execute(
        "SELECT sql FROM sqlite_master WHERE name='recordings'").fetchone()[0]
    assert db.execute("SELECT name FROM sqlite_master WHERE name='recordings_artist'"
                      ).fetchall() == [("recordings_artist",)]
    meta = dict(db.execute("SELECT key, value FROM meta"))
    assert meta["recordings"] == "2"
    assert json.loads(meta["coverage"])["recordings"] == 2
    assert json.loads(meta["coverage"])["recordings_with_album"] == 2
    assert json.loads(meta["coverage"])["recordings_with_duration"] == 1
    db.close()


def test_min_recordings_stops_a_truncated_build(tmp_path, out):
    canonical = recording_canonical(tmp_path / "2026-12-07")
    with pytest.raises(CatalogError, match="only 2 recordings, expected at least 3"):
        build(canonical, out, 1, [], min_recordings=3)
    assert catalogs(out) == []


def test_the_loaded_recordings_must_match_the_manifest(tmp_path, out):
    canonical = recording_canonical(tmp_path / "2026-12-07")
    manifest = json.loads((canonical / "manifest.json").read_text(encoding="utf-8"))
    manifest["recordings"] = 5
    (canonical / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(CatalogError, match="2 recordings loaded, but the manifest declares 5"):
        build(canonical, out, 1, [])


def test_min_recordings_zero_allows_a_catalog_without_recordings(canonical, out):
    db = sqlite3.connect(build(canonical, out, 1, [], min_recordings=0))
    assert db.execute("SELECT count(*) FROM recordings").fetchone() == (0,)
    assert json.loads(dict(db.execute("SELECT key, value FROM meta"))["coverage"]).keys() \
        .isdisjoint({"recordings", "recordings_with_album", "recordings_with_duration"})
    db.close()


def test_an_old_canonical_without_recordings_builds_with_the_table_empty(tmp_path, out):
    canonical = recording_canonical(tmp_path / "2026-12-07")
    (canonical / "recordings.parquet").unlink()
    manifest = json.loads((canonical / "manifest.json").read_text(encoding="utf-8"))
    for key in [key for key in manifest if key.startswith("recordings")]:
        del manifest[key]
    (canonical / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    db = sqlite3.connect(build(canonical, out, 1, []))
    assert db.execute("SELECT count(*) FROM recordings").fetchone() == (0,)
    db.close()


def test_cli_requires_twenty_million_recordings_by_default(canonical, cli, out):
    with pytest.raises(CatalogError, match="only 0 recordings, expected at least 20,000,000"):
        cli(canonical, "--min-albums", "0", min_recordings=None)
    assert catalogs(out) == []
