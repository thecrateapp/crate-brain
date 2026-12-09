"""A MusicBrainz recording is served as a track, the library's own row winning on overlap."""
from __future__ import annotations

import json
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient
from prometheus_client import generate_latest

from src.catalog.build import build
from src.dataset.schema import TrackProfile
from src.merge import build_canonical
from src.service.app import create_app
from src.service.metrics import ServiceMetrics
from tests.merge.conftest import build_root
from tests.merge.test_recordings import _track
from tests.service.test_api import FP_TRACK, MBID, REC, RELEASE, RG, catalog_tables, uid

SMELLS, COME_AS, ABOUT_A, ABOUT_B = uid(301), uid(302), uid(303), uid(304)


def tables():
    data = catalog_tables()
    data["mb_release"]["tracks"] = [
        # Two recordings of one title: the studio take and a live one.
        _track(RELEASE, ABOUT_A, "About a Girl", artist=MBID, position=5, length=168_000),
        _track(RELEASE, ABOUT_B, "About a Girl", artist=MBID, position=6, length=170_000),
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
    assert body["recordings"] == 5
    # Library tracks keep their own count.
    assert body["tracks"] == 3


def find(client, title, artist=MBID):
    return client.get("/v1/tracks", params={"artist": artist, "q": title})


def test_one_exact_title_is_found(client):
    response = find(client, "  smells like TEEN spirit ")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "found" and body["meta"]["id"] == SMELLS
    TrackProfile.model_validate(body["profile"])


def test_two_recordings_with_one_title_are_ambiguous(client):
    body = find(client, "About a Girl").json()
    assert body["status"] == "ambiguous" and body["profile"] is None
    assert {alternative["id"] for alternative in body["alternatives"]} == {ABOUT_A, ABOUT_B}
    assert all(set(alternative) == {"id", "title", "album", "first_date"}
               for alternative in body["alternatives"])
    assert body["alternatives"][0]["album"] == "Nevermind"
    assert body["alternatives"][0]["first_date"] == "1991-09-24"


def test_an_approximate_title_is_never_found(client):
    assert find(client, "Smells Like Teen").status_code == 404
    assert find(client, "Smells Like Teen Spirit", artist=uid(999)).status_code == 404


def test_a_catalog_without_recordings_finds_no_track_by_title(out, tmp_path):
    path = out / "catalog.sqlite"
    db = sqlite3.connect(path)
    db.execute("DROP TABLE recordings")
    db.commit()
    db.close()
    client = TestClient(create_app(path, tmp_path / "misses.jsonl"))
    assert find(client, "Smells Like Teen Spirit").status_code == 404


def post(client, items):
    response = client.post("/v1/tracks/batch", json={"items": items})
    assert response.status_code == 200, response.text
    return response.json()


def test_batch_answers_in_order_with_misses(client, tmp_path):
    body = post(client, [
        {"id": uid(999)}, {"id": SMELLS.upper(), "title": "smells like teen spirit",
                           "artist": MBID},
        {"artist": MBID, "title": "Come as You Are"}, {"artist": MBID, "title": "About a Girl"},
        {"artist": MBID, "title": "Nothing"}, {"id": REC, "title": "Not Lithium"}])
    results = body["results"]
    assert body["catalog_version"] == "snapshot"
    assert [(r["id"], r["status"]) for r in results] == [
        (uid(999), "not_found"), (SMELLS.upper(), "found"), (None, "found"),
        (None, "ambiguous"), (None, "not_found"), (REC, "found")]
    assert results[1]["title_match"] is True and results[1]["artist_match"] is True
    assert results[2]["meta"]["id"] == COME_AS
    assert len(results[3]["alternatives"]) == 2 and results[3]["profile"] is None
    assert results[4]["profile"] is None
    assert results[5]["title_match"] is False and results[5]["artist_match"] is None
    # What the catalog lacks is logged, whether it was asked by id or by name.
    entries = [json.loads(line)
               for line in (tmp_path / "misses.jsonl").read_text().splitlines()]
    assert [(e["kind"], e["q"]) for e in entries] == [
        ("batch_track", uid(999)), ("batch_track", f"{MBID} / Nothing")]


@pytest.mark.parametrize("item", [
    {}, {"title": "Lithium"}, {"artist": MBID}, {"id": SMELLS, "extra": 1},
    {"id": "a" * 201}, {"artist": MBID, "title": "x" * 2001}])
def test_batch_rejects_an_item_with_neither_id_nor_artist_and_title(client, item):
    assert client.post("/v1/tracks/batch", json={"items": [item]}).status_code == 422


@pytest.mark.parametrize("count", [0, 201])
def test_batch_item_count_limits(client, count):
    assert client.post("/v1/tracks/batch",
                       json={"items": [{"id": SMELLS}] * count}).status_code == 422


def test_new_routes_are_labelled_by_template(out, tmp_path):
    metrics = ServiceMetrics(out / "catalog.sqlite", tmp_path / "misses.jsonl")
    client = TestClient(create_app(out / "catalog.sqlite", tmp_path / "misses.jsonl", metrics))
    find(client, "Smells Like Teen Spirit")
    client.post("/v1/tracks/batch", json={"items": [{"id": SMELLS}, {"id": uid(999)}]})
    sample = metrics.registry.get_sample_value
    assert sample("crate_brain_http_requests_total", {
        "route": "/v1/tracks", "method": "GET", "status_class": "2xx"}) == 1
    assert sample("crate_brain_http_requests_total", {
        "route": "/v1/tracks/batch", "method": "POST", "status_class": "2xx"}) == 1
    assert sample("crate_brain_lookups_total", {"kind": "track_title", "outcome": "found"}) == 1
    assert sample("crate_brain_lookups_total", {"kind": "batch_track", "outcome": "found"}) == 1
    assert sample("crate_brain_lookups_total", {"kind": "batch_track",
                                                "outcome": "not_found"}) == 1
    assert sample("crate_brain_batch_items_sum", {"kind": "track"}) == 2
    assert SMELLS not in generate_latest(metrics.registry).decode()
