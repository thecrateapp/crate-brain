"""Signals and external identifiers in ``meta``: present with evidence, absent without it."""
from __future__ import annotations

import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from src.catalog.build import build
from src.merge import build_canonical
from src.service.app import create_app
from tests.merge.conftest import build_root
from tests.service import test_recordings_api as recordings
from tests.service.test_api import BLEACH, FP_TRACK, MBID, REC, RG, STONES, uid
from tests.service.test_recordings_api import SMELLS

SECOND_RELEASE = uid(151)
APPEARANCES = {"appearances": {"value": 1, "source": "musicbrainz_release"}}


def tables():
    data = recordings.tables()
    data["mb_release"]["releases"].append(
        {"release_mbid": SECOND_RELEASE, "rg_mbid": RG, "status": "Official", "date": "1992",
         "country": "GB", "track_count": 12})
    data["mb_release_group"]["links"] = [{"rg_mbid": RG, "discogs_master_id": 10}]
    data["discogs_release"] = {"releases": [
        {"release_id": 1, "master_id": 10, "unofficial": False},
        {"release_id": 2, "master_id": 10, "unofficial": False},
        {"release_id": 3, "master_id": 10, "unofficial": True}]}
    for artist in data["mb_artist"]["artists"]:
        if artist["mbid"] == MBID:
            artist.update(rating_value=4.5, rating_votes=12)
    data["mb_artist"]["links"] = [
        {"mbid": MBID, "kind": "allmusic", "external_id": "mn0000"},
        {"mbid": MBID, "kind": "lastfm", "external_id": "nirvana"},
        {"mbid": MBID, "kind": "lastfm", "external_id": "Nirvana+US"}]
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


def meta(client, path):
    response = client.get(path)
    assert response.status_code == 200, response.text
    return response.json()["meta"]


def test_an_album_carries_its_signals_with_their_sources(client):
    assert meta(client, f"/v1/albums/{RG}")["signals"] == {
        "editions": {"value": 2, "source": "musicbrainz_release"},
        "countries": {"value": 2, "source": "musicbrainz_release"},
        "discogs_versions": {"value": 2, "source": "discogs"},
        # MusicBrainz and Discogs are two independent families: enough for an estimate,
        # which, the only album ranked, sits at the middle.
        "prominence": {"value": 50, "source": "estimated",
                       "basis": ["countries", "discogs_versions", "editions"],
                       "coverage": 0.38}}


def test_an_artist_carries_its_rating_and_external_ids(client):
    found = meta(client, f"/v1/artists/{MBID}")
    assert found["external_ids"] == {"allmusic": "mn0000", "lastfm": ["Nirvana+US", "nirvana"]}
    # Only the signal it has: a rating, with its votes, and nothing else.
    assert found["signals"] == {"rating": {"value": 4.5, "votes": 12, "source": "musicbrainz"}}


def test_meta_signals_absent_when_the_entity_has_none(client):
    # No release of its own, no Discogs master; an artist with no external id.
    assert "signals" not in meta(client, f"/v1/albums/{BLEACH}")
    assert "external_ids" not in meta(client, f"/v1/artists/{STONES}")
    assert "signals" not in meta(client, f"/v1/tracks/{FP_TRACK}")


def test_appearances_ride_on_the_recording_row(client):
    assert meta(client, f"/v1/tracks/{SMELLS}")["signals"] == APPEARANCES
    # A library track that is also a recording gets it too.
    assert meta(client, f"/v1/tracks/{REC}")["signals"] == APPEARANCES


def test_lists_and_batches_carry_them_too(client):
    page = client.get(f"/v1/artists/{MBID}/albums").json()["albums"]
    by_id = {album["meta"]["id"]: album["meta"] for album in page}
    assert by_id[RG]["signals"]["editions"]["value"] == 2
    assert "signals" not in by_id[BLEACH]
    body = client.post("/v1/albums/batch", json={"items": [
        {"id": RG, "title": "Nevermind", "artist": "Nirvana"}]}).json()
    assert body["results"][0]["meta"]["signals"]["discogs_versions"]["value"] == 2
    body = client.post("/v1/artists/batch", json={"items": [
        {"id": MBID, "name": "Nirvana"}]}).json()
    assert "allmusic" in body["results"][0]["meta"]["external_ids"]
    body = client.post("/v1/tracks/batch", json={"items": [{"id": SMELLS}]}).json()
    assert body["results"][0]["meta"]["signals"] == APPEARANCES


def test_catalog_without_the_signals_tables_answers_as_before(out, tmp_path):
    path = out / "catalog.sqlite"
    db = sqlite3.connect(path)
    db.execute("DROP TABLE signals")
    db.execute("DROP TABLE external_ids")
    db.commit()
    db.close()
    client = TestClient(create_app(path, tmp_path / "misses.jsonl"))
    for route in (f"/v1/albums/{RG}", f"/v1/artists/{MBID}", f"/v1/tracks/{REC}"):
        found = meta(client, route)
        assert "external_ids" not in found
        # Appearances do not need the table: they are a column of the recording.
        assert ("signals" in found) == route.endswith(REC)


def test_the_loaded_tables_hold_keys_not_text(out):
    db = sqlite3.connect(out / "catalog.sqlite")
    assert sorted(db.execute("SELECT kind, typeof(mbid) FROM signals").fetchall()) == [
        ("album", "blob"), ("artist", "blob")]
    assert db.execute("SELECT typeof(mbid) FROM external_ids").fetchall() == [("blob",)]
    db.close()
