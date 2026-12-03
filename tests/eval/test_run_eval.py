from __future__ import annotations

import sqlite3

from src.eval.run_eval import draft_rows, facet_coverage, percentile, score_gold

PROFILES = {"a": {"origin": {"country": "Spain"}, "genres": ["rock", "pop"]}}


def row(mbid="a", country="Spain", genres=("rock",), verified=True):
    return {"mbid": mbid, "name": mbid, "stratum": "popular",
            "expected": {"country": country, "genres": list(genres)}, "verified": verified}


def test_unverified_rows_do_not_score():
    report = score_gold([row(verified=False)], PROFILES)
    assert report["verified"] == 0 and report["country_accuracy"] is None
    assert report["genre_precision"] is None and report["genre_coverage"] is None


def test_genre_precision():
    report = score_gold([row()], PROFILES)
    assert report["genre_precision"] == 0.5 and report["country_accuracy"] == 1.0


def test_artist_missing_from_catalog_counts_against():
    report = score_gold([row(), row(mbid="gone")], PROFILES)
    assert report["country_accuracy"] == 0.5 and report["genre_coverage"] == 0.5


def test_p95():
    assert percentile(list(range(1, 101)), 95) == 95
    assert percentile([7.0], 50) == 7.0


def catalog():
    db = sqlite3.connect(":memory:")
    db.executescript("""
      CREATE TABLE artists(mbid TEXT, name TEXT, rg_count INTEGER, local_priority INTEGER,
                           has_genres INTEGER, facets_json TEXT);
      CREATE TABLE names(name_norm TEXT, mbid TEXT, kind TEXT);
    """)
    for number in range(40):
        db.execute("INSERT INTO artists VALUES (?,?,?,?,1,?)", [
            f"m{number}", f"N{number // 2}", number, int(number % 10 == 0),
            '{"genres": {}}' if number % 2 else "{}"])
        db.execute("INSERT INTO names VALUES (?,?,'name')", [f"n{number // 2}", f"m{number}"])
    return db


def test_draft_rows_are_unverified_blank_and_distinct():
    rows = draft_rows(catalog(), 10, person_mbids=["m3", "m5", "m7"])
    assert len({r["mbid"] for r in rows}) == len(rows) == 10
    assert all(not r["verified"] and r["expected"] == {"country": None, "genres": []} for r in rows)
    assert {r["stratum"] for r in rows} == {"popular", "long_tail", "homonym", "person", "local"}


def test_facet_coverage():
    assert facet_coverage(catalog()) == {"genres": 20}
