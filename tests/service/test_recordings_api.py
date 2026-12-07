"""A MusicBrainz recording is served as a track, the library's own row winning on overlap."""
from __future__ import annotations

import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from src.catalog.build import build
from src.dataset.schema import TrackProfile
from src.merge import build_canonical
from src.service.app import create_app
from tests.merge.conftest import build_root
from tests.merge.test_recordings import _track
from tests.service.test_api import FP_TRACK, MBID, REC, RELEASE, RG, catalog_tables, uid

SMELLS, COME_AS = uid(301), uid(302)


def tables():
    data = catalog_tables()
    data["mb_release"]["tracks"] = [
        _track(RELEASE, SMELLS, "Smells Like Teen Spirit", artist=MBID, position=1,
               length=301_000, tags=[["grunge", 5, True]]),
        _track(RELEASE, COME_AS, "Come as You Are", artist=MBID, position=3, length=None),
        # The library also holds this one, as "Lithium".
        _track(RELEASE, REC, "Lithium", artist=MBID, position=4, length=257_000)]
    return data


@pytest.fixture
def out(tmp_path):
    root = build_root(tmp_path / "snapshot", tables())
    build_canonical.run(root, date(2026, 12, 7), labels=())
    build(root / "canonical", tmp_path / "catalog", 1, [])
    return tmp_path / "catalog"


@pytest.fixture
def client(out, tmp_path):
    return TestClient(create_app(out / "catalog.sqlite", tmp_path / "misses.jsonl"))


def test_a_recording_mbid_resolves_to_a_valid_track_profile(client):
    body = client.get(f"/v1/tracks/{SMELLS}").json()
    assert body["status"] == "found"
    profile = TrackProfile.model_validate(body["profile"]).model_dump()
    assert (profile["entity_id"], profile["recording_mbid"]) == (SMELLS, SMELLS)
    assert (profile["track"], profile["artist"], profile["artist_mbid"]) == (
        "Smells Like Teen Spirit", "Nirvana", MBID)
    assert (profile["release_mbid"], profile["release_group_mbid"], profile["album"]) == (
        RELEASE, RG, "Nevermind")
    assert (profile["track_number"], profile["disc_number"], profile["duration_seconds"]) == (
        1, 1, 301.0)
    assert profile["genres"] == ["grunge"]
    # No audio analysis exists for a recording the library does not hold.
    assert profile["audio"]["moods"] == []
    assert all(value is None for key, value in profile["audio"].items() if key != "moods")
    assert body["meta"]["id"] == SMELLS
    assert body["meta"]["facets"]["release_group_mbid"]["sources"] == ["musicbrainz_release"]
    assert body["meta"]["facets"]["genres"]["sources"]
    assert isinstance(body["meta"]["facet_values"], list)


def test_an_unknown_duration_is_null_and_untagged_genres_are_empty(client):
    body = client.get(f"/v1/tracks/{COME_AS}").json()
    assert body["profile"]["duration_seconds"] is None
    assert body["profile"]["genres"] == []
    assert "genres" not in body["meta"]["facets"]


def test_a_library_track_is_served_unchanged_when_the_recording_is_also_known(client):
    body = client.get(f"/v1/tracks/{REC}").json()
    assert body["profile"]["audio"]["bpm"] == 123.0
    assert body["profile"]["track"] == "Lithium"


def test_a_library_track_without_mbid_is_unaffected(client):
    body = client.get(f"/v1/tracks/{FP_TRACK}").json()
    assert body["status"] == "found"
    assert body["profile"]["track"] == "Polly"


def test_the_key_is_case_insensitive(client):
    assert client.get(f"/v1/tracks/{SMELLS.upper()}").json()["meta"]["id"] == SMELLS


def test_unknown_recording_is_404(client):
    assert client.get(f"/v1/tracks/{uid(999)}").status_code == 404


def test_catalog_without_the_recordings_table_answers_as_before(out, tmp_path):
    path = out / "catalog.sqlite"
    db = sqlite3.connect(path)
    db.execute("DROP TABLE recordings")
    db.execute("DELETE FROM meta WHERE key='recordings'")
    db.commit()
    db.close()
    client = TestClient(create_app(path, tmp_path / "misses.jsonl"))
    assert client.get(f"/v1/tracks/{SMELLS}").status_code == 404
    assert client.get(f"/v1/tracks/{REC}").json()["status"] == "found"
    assert client.get("/v1/health").json()["recordings"] == 0


def test_health_counts_recordings(client):
    body = client.get("/v1/health").json()
    assert body["recordings"] == 3
    # Library tracks keep their own count.
    assert body["tracks"] == 3
