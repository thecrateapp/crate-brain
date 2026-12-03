from __future__ import annotations

import json
import sqlite3
from datetime import date

import pytest

from src.etl import extract_mb_artists, extract_mb_release_groups, extract_mb_releases
from src.etl.snapshot import SnapshotWriter
from src.eval import scene_report
from src.eval.scene_report import (Facts, candidates, report, snapshot_facts, tally, warnings,
                                   write_atomic)
from src.merge.scenes import Place, SceneDefinition

TODAY = date(2026, 12, 3)
GRUNGE = SceneDefinition(name="seattle grunge", aliases=("seattle sound",),
                         places=(Place("United States", "Seattle"),), genres=("grunge", "sludge"),
                         first_year=1986, last_year=1997, reviewed=False)
GHOST = SceneDefinition(name="atlantis", aliases=(), places=(Place("Atlantis", "Poseidonia"),),
                        genres=("grunge",), first_year=1990, last_year=None, reviewed=True)


def profile(country, city, genres, decades):
    return json.dumps({"origin": {"country": country, "city": city}, "genres": genres,
                       "era": {"active_decades": decades}})


SEATTLE = ("United States", "Seattle")
ROWS = [
    ("big", "Big", 50, 0, profile(*SEATTLE, ["rock", "pop", "metal", "grunge"], ["1980s", "1990s"])),
    ("small", "Small", 2, 1, profile(*SEATTLE, ["grunge", "seattle sound"], ["1990s"])),
    ("singer", "Singer", 90, 0, profile(*SEATTLE, ["grunge"], ["1990s"])),
    ("late", "Late", 30, 0, profile(*SEATTLE, ["grunge"], ["1990s", "2000s"])),
    ("old", "Old", 9, 0, profile(*SEATTLE, ["grunge"], ["2010s"])),
    ("abroad", "Abroad", 9, 0, profile("United Kingdom", "Seattle", ["grunge"], ["1990s"])),
    ("nowhere", "Nowhere", 9, 0, profile(None, None, ["grunge"], ["1990s"])),
] + [(f"tail{n}", f"Tail {n:02d}", 20 - n, 0, profile(*SEATTLE, ["grunge"], ["1990s"]))
     for n in range(14)]
FACTS = {"big": Facts("Group", 1987), "small": Facts("Group", None),
         "singer": Facts("Person", 1991), "late": Facts("Group", 1999),
         **{f"tail{n}": Facts("Group", 1990) for n in range(14)}}


def test_only_groups_that_debuted_in_time_are_counted():
    found = tally(candidates(ROWS, (GRUNGE,)), FACTS, (GRUNGE,))
    result = found.tallies["seattle grunge"]
    assert (len(result.groups), result.library, result.late, result.not_groups) == (16, 1, 1, 1)
    assert [match.name for match in result.top()][:2] == ["Big", "Tail 00"]


def test_examples_show_the_genres_that_matched_beyond_the_display_cap():
    result = tally(candidates(ROWS, (GRUNGE,)), FACTS, (GRUNGE,)).tallies["seattle grunge"]
    big = result.top()[0]
    assert (big.matched, big.debut) == (("grunge",), 1987)


def test_the_tail_is_sampled_from_the_matches_after_the_top_ten():
    result = tally(candidates(ROWS, (GRUNGE,)), FACTS, (GRUNGE,)).tallies["seattle grunge"]
    top, tail = result.top(), result.tail()
    assert len(top) == 10 and 1 <= len(tail) <= 5
    assert not {m.name for m in top} & {m.name for m in tail}
    assert tail[-1].name == "Small"


def test_warnings_name_unknown_places_genres_and_genre_terms():
    found = tally(candidates(ROWS, (GRUNGE, GHOST)), FACTS, (GRUNGE, GHOST))
    assert warnings(GHOST, found) == ["el país «Atlantis» no aparece en el catálogo"]
    notes = warnings(GRUNGE, found)
    assert any("«sludge» no aparece" in note for note in notes)
    assert any("«seattle sound» es hoy un género (1 artistas): su tag sigue siendo género y la "
               "escena solo sale de la regla" in note for note in notes)


def write_source(root, module, tables, source=None):
    source = source or module.SOURCE
    schemas = module.SCHEMAS
    writer = SnapshotWriter(root, source, None, schemas)
    writer.add(1, {name: [{field: row.get(field) for field in schema.names}
                          for row in tables.get(name, [])]
                   for name, schema in schemas.items()})
    writer.finish(1)


@pytest.fixture
def snapshot(tmp_path):
    root = tmp_path / "snap"
    write_source(root, extract_mb_artists, {"artists": [
        {"mbid": "big", "name": "Big", "type": "Group", "begin_date": "1988", "ended": False},
        {"mbid": "singer", "name": "Singer", "type": "Person", "begin_date": "1960",
         "ended": False},
        {"mbid": "late", "name": "Late", "type": "Group", "begin_date": None, "ended": False}]})
    write_source(root, extract_mb_release_groups, {
        "release_groups": [
            {"rg_mbid": "r1", "primary_type": "Album", "secondary_types": [],
             "first_release_date": "1987-05"},
            {"rg_mbid": "r2", "primary_type": "Album", "secondary_types": [],
             "first_release_date": "1985"},
            {"rg_mbid": "r3", "primary_type": "Album", "secondary_types": ["Live"],
             "first_release_date": "1990"},
            {"rg_mbid": "r4", "primary_type": "Single", "secondary_types": [],
             "first_release_date": "1999"}],
        "credits": [{"rg_mbid": "r1", "artist_mbid": "big"},
                    {"rg_mbid": "r2", "artist_mbid": "big"},
                    {"rg_mbid": "r3", "artist_mbid": "late"},
                    {"rg_mbid": "r4", "artist_mbid": "late"},
                    {"rg_mbid": "r1", "artist_mbid": "singer"}]})
    write_source(root, extract_mb_releases, {"releases": [
        {"release_mbid": "x1", "rg_mbid": "r1", "status": "Official", "track_count": 1},
        {"release_mbid": "x2", "rg_mbid": "r2", "status": "Bootleg", "track_count": 1},
        {"release_mbid": "x3", "rg_mbid": "r3", "status": "Official", "track_count": 1},
        {"release_mbid": "x4", "rg_mbid": "r4", "status": "Official", "track_count": 1}]})
    return root


def test_snapshot_gives_type_and_debut_with_the_era_rules(snapshot):
    facts = snapshot_facts(snapshot, ["big", "singer", "late", "missing"], TODAY)
    # big: formed 1988, official album 1987 (the 1985 one is bootleg only).
    # late: the live album does not count, the 1999 single does.
    assert facts == {"big": Facts("Group", 1987), "singer": Facts("Person", 1987),
                     "late": Facts("Group", 1999)}


def make_catalog(path, albums=None):
    """The tables the report reads. ``albums`` is a row count; ``None`` leaves the table out."""
    db = sqlite3.connect(path)
    db.executescript("""
      CREATE TABLE artists(mbid TEXT, name TEXT, rg_count INTEGER, local_priority INTEGER,
                           profile_json TEXT);
      CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
      INSERT INTO meta VALUES ('catalog_version', '2026-12-03');
    """)
    db.executemany("INSERT INTO artists VALUES (?, ?, ?, ?, ?)", ROWS)
    if albums is not None:
        db.execute("CREATE TABLE albums(rg_mbid TEXT PRIMARY KEY)")
        db.executemany("INSERT INTO albums VALUES (?)", [(f"rg{n}",) for n in range(albums)])
    db.commit()
    db.close()
    return path


def report_of(tmp_path, snapshot, definitions=(GRUNGE, GHOST), albums=None):
    path = make_catalog(tmp_path / "catalog.sqlite", albums)
    return report(path, snapshot, definitions, scenes_path="scenes.toml", today=TODAY)


@pytest.mark.parametrize("albums,warned", [(None, True), (0, True), (1, False)])
def test_the_old_catalog_notice_depends_on_the_catalog_having_albums(tmp_path, snapshot, albums,
                                                                     warned):
    text = report_of(tmp_path, snapshot, albums=albums)
    assert ("**Aviso:** este catálogo no tiene álbumes" in text) is warned
    assert ("> " in text) is warned


def test_rejected_definitions_are_kept_unreviewed_not_deleted(tmp_path, snapshot):
    approval = report_of(tmp_path, snapshot).split("## Cómo aprobar")[1].split("## Cómo leer")[0]
    text = " ".join(approval.split())
    assert "para descartarla, déjala con `reviewed = false`" in text
    assert "borra la entrada" not in text.replace("no borres la entrada", "")


def test_a_dictionary_that_matches_nobody_still_gives_a_report(tmp_path, snapshot):
    assert snapshot_facts(snapshot, [], TODAY) == {}
    text = report_of(tmp_path, snapshot, definitions=(GHOST,))
    assert "| atlantis | 0 | 0 | 0 | 0 |" in text


def test_candidates_reach_duckdb_without_executemany(snapshot, monkeypatch):
    """AGENTS.md forbids it for loading into DuckDB."""
    connect = scene_report.duckdb.connect

    class NoExecutemany:
        def __init__(self):
            self.db = connect()

        def executemany(self, *args, **kwargs):
            raise AssertionError("executemany used")

        def __getattr__(self, name):
            return getattr(self.db, name)

    monkeypatch.setattr(scene_report.duckdb, "connect", NoExecutemany)
    assert snapshot_facts(snapshot, ["big", "big"], TODAY) == {"big": Facts("Group", 1987)}


def test_report_reads_the_catalog_read_only(tmp_path, snapshot):
    path = make_catalog(tmp_path / "catalog.sqlite")
    before = path.read_bytes()
    text = report(path, snapshot, (GRUNGE, GHOST), scenes_path="scenes.toml", today=TODAY)
    assert path.read_bytes() == before
    assert "versión `2026-12-03`" in text and "reviewed = true" in text
    summary = text.split("## Resumen")[1].split("## Definiciones")[0]
    assert summary.index("seattle grunge") < summary.index("atlantis")
    assert "| Big | 50 | Seattle | 1987 | 1980s, 1990s | grunge | rock, pop, metal |  |" in text
    assert "Singer" not in text.split("## Definiciones")[1]
    assert "Late |" not in text


def test_report_is_written_whole_into_a_new_directory(tmp_path):
    target = tmp_path / "reports" / "scenes.md"
    write_atomic(target, "# report\n")
    assert target.read_text(encoding="utf-8") == "# report\n"
    assert [path.name for path in target.parent.iterdir()] == ["scenes.md"]
