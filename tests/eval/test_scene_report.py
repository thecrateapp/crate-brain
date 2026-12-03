from __future__ import annotations

import json
import sqlite3
from datetime import date

from src.eval.scene_report import report, scan, warnings, write_atomic
from src.merge.scenes import Place, SceneDefinition

GRUNGE = SceneDefinition(name="seattle grunge", aliases=("seattle sound",),
                         places=(Place("United States", "Seattle"),), genres=("grunge", "sludge"),
                         first_year=1986, last_year=1997, reviewed=False)
GHOST = SceneDefinition(name="atlantis", aliases=(), places=(Place("Atlantis", "Poseidonia"),),
                        genres=("grunge",), first_year=1990, last_year=None, reviewed=True)


def profile(country, city, genres, decades):
    return json.dumps({"origin": {"country": country, "city": city}, "genres": genres,
                       "era": {"active_decades": decades}})


ROWS = [
    ("Big", 50, 0, profile("United States", "Seattle", ["grunge"], ["1980s", "1990s"])),
    ("Small", 2, 1, profile("United States", "Seattle", ["grunge", "seattle sound"], ["1990s"])),
    ("Late", 9, 0, profile("United States", "Seattle", ["grunge"], ["2010s"])),
    ("Elsewhere", 9, 0, profile("United Kingdom", "Seattle", ["grunge"], ["1990s"])),
    ("Nowhere", 9, 0, profile(None, None, ["grunge"], ["1990s"])),
]


def test_unreviewed_definitions_are_counted_with_library_and_examples():
    tally = scan(ROWS, (GRUNGE,)).tallies["seattle grunge"]
    assert (tally.artists, tally.library) == (2, 1)
    assert [example.name for example in tally.examples] == ["Big", "Small"]


def test_warnings_name_unknown_places_genres_and_genre_names():
    found = scan(ROWS, (GRUNGE, GHOST))
    assert warnings(GHOST, found) == ["el país «Atlantis» no aparece en el catálogo"]
    notes = warnings(GRUNGE, found)
    assert any("«sludge» no aparece" in note for note in notes)
    assert any("«seattle sound» es hoy un género (1 artistas)" in note for note in notes)


def test_report_reads_the_catalog_read_only(tmp_path):
    path = tmp_path / "catalog.sqlite"
    db = sqlite3.connect(path)
    db.executescript("""
      CREATE TABLE artists(mbid TEXT, name TEXT, rg_count INTEGER, local_priority INTEGER,
                           profile_json TEXT);
      CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
      INSERT INTO meta VALUES ('catalog_version', '2026-12-03');
    """)
    db.executemany("INSERT INTO artists VALUES ('m', ?, ?, ?, ?)", ROWS)
    db.commit()
    db.close()
    text = report(path, (GRUNGE, GHOST), scenes_path="scenes.toml", today=date(2026, 12, 3))
    assert "versión `2026-12-03`" in text and "reviewed = true" in text
    summary = text.split("## Resumen")[1].split("## Definiciones")[0]
    assert summary.index("seattle grunge") < summary.index("atlantis")
    assert "| Big | 50 | Seattle | 1980s, 1990s | grunge |  |" in text


def test_report_is_written_whole_into_a_new_directory(tmp_path):
    target = tmp_path / "reports" / "scenes.md"
    write_atomic(target, "# report\n")
    assert target.read_text(encoding="utf-8") == "# report\n"
    assert [path.name for path in target.parent.iterdir()] == ["scenes.md"]
