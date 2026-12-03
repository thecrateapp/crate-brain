from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from src.eval.run_eval import (draft_rows, evaluate, facet_coverage, label_coverage, percentile,
                               score_gold)
from src.service.app import create_app
from tests.service.test_api import MBID, REC, publish, uid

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


@pytest.fixture(scope="module")
def published(tmp_path_factory):
    root = tmp_path_factory.mktemp("eval")
    publish(root / "first", root / "catalog")
    return root / "catalog" / "catalog.sqlite"


def report(path, tmp_path, recordings, sample=100):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        client = TestClient(create_app(path, tmp_path / "misses.jsonl"))
        return evaluate(db, client, [MBID], [], sample, recordings)
    finally:
        db.close()


def test_label_coverage(published):
    db = sqlite3.connect(published)
    try:
        coverage = label_coverage(db)
    finally:
        db.close()
    assert coverage == {"artists": {"total": 11, "with_labels": 1},
                        "albums": {"total": 5, "with_labels": 1}}


def test_albums_and_tracks_are_timed(published, tmp_path):
    latency = report(published, tmp_path, [REC])["latency_ms"]
    assert {kind: latency[kind]["count"] for kind in
            ("album_id", "album_title", "artist_albums", "track")} == {
        "album_id": 5, "album_title": 5, "artist_albums": 5, "track": 3}
    assert all(latency[kind]["p95"] > 0 for kind in
               ("album_id", "album_title", "artist_albums", "track"))
    # Every sampled lookup is one the catalog can answer.
    assert not (tmp_path / "misses.jsonl").exists()


def test_sample_limits_the_album_and_track_lookups(published, tmp_path):
    latency = report(published, tmp_path, [], sample=2)["latency_ms"]
    assert (latency["album_id"]["count"], latency["track"]["count"]) == (2, 2)


def test_local_recording_resolution(published, tmp_path):
    result = report(published, tmp_path, [REC, uid(999)])
    assert result["local_recording_resolution"] == {"total": 2, "resolved": 1}
    assert result["label_coverage"]["albums"]["with_labels"] == 1


def test_catalog_without_releases_is_evaluated(tmp_path):
    publish(tmp_path / "first", tmp_path / "catalog")
    path = tmp_path / "catalog" / "catalog.sqlite"
    db = sqlite3.connect(path)
    db.executescript("DROP TABLE albums; DROP TABLE tracks;"
                     "DELETE FROM meta WHERE key IN ('albums', 'tracks');")
    db.close()
    result = report(path, tmp_path, [REC])
    assert result["label_coverage"]["albums"] == {"total": 0, "with_labels": 0}
    assert result["latency_ms"]["album_id"] == {"count": 0, "p50": None, "p95": None}
    assert result["local_recording_resolution"] == {"total": 1, "resolved": 0}
