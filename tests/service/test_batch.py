"""Batch lookups: order, name and title checks, limits and misses."""
from __future__ import annotations

import json
import sqlite3

import pytest

from src.dataset.schema import AlbumProfile, ArtistProfile
from src.service import batch
from tests.service.test_api import (ALIASED, MBID, RG, STONES, client, client_with_unwritable_log,
                                    miss_log, out, uid)

UNKNOWN = uid(999)


def post(client, path, items):
    response = client.post(path, json={"items": items})
    assert response.status_code == 200, response.text
    return response.json()


def artist(identifier, name):
    return {"id": identifier, "name": name}


def album(identifier, title, by):
    return {"id": identifier, "title": title, "artist": by}


def test_results_keep_request_order_and_flag_names(client):
    body = post(client, "/v1/artists/batch",
                [artist(UNKNOWN, "x"), artist(MBID.upper(), "nirvana"),
                 artist(ALIASED, "Nickname")])
    assert body["catalog_version"] == "first"
    assert [(r["id"], r["status"], r["name_match"]) for r in body["results"]] == [
        (UNKNOWN, "not_found", None), (MBID.upper(), "found", True), (ALIASED, "found", True)]


def test_found_artist_carries_its_profile_and_provenance(client):
    found = post(client, "/v1/artists/batch", [artist(MBID, "Nirvana")])["results"][0]
    ArtistProfile.model_validate(found["profile"])
    assert found["meta"]["id"] == MBID and found["meta"]["facets"]["genres"]["sources"]


def test_wrong_name_for_a_known_id_is_flagged(client):
    results = post(client, "/v1/artists/batch",
                   [artist(MBID, "Someone Else"), artist(STONES, "Nirvana")])["results"]
    assert [r["name_match"] for r in results] == [False, False]
    assert all(r["status"] == "found" for r in results)


def test_unknown_items_have_no_profile_and_are_logged(client, miss_log):
    found = post(client, "/v1/artists/batch", [artist(UNKNOWN, "Nobody")])["results"][0]
    assert (found["profile"], found["meta"]) == (None, None)
    post(client, "/v1/albums/batch", [album(UNKNOWN, "Nothing", "Nobody")])
    entries = [json.loads(line) for line in miss_log.read_text().splitlines()]
    assert [(e["kind"], e["q"]) for e in entries] == [
        ("batch_artist", UNKNOWN), ("batch_album", UNKNOWN)]


def test_unwritable_miss_log_still_answers(client_with_unwritable_log):
    body = post(client_with_unwritable_log, "/v1/artists/batch", [artist(UNKNOWN, "Nobody")])
    assert body["results"][0]["status"] == "not_found"


def test_album_flags_title_and_artist(client):
    results = post(client, "/v1/albums/batch",
                   [album(RG, "NEVERMIND", "Other"), album(RG, "Bleach", "Nirvana")])["results"]
    assert [(r["title_match"], r["artist_match"]) for r in results] == [
        (True, False), (False, True)]
    AlbumProfile.model_validate(results[0]["profile"])
    assert results[0]["meta"]["first_date"] == "1991-09-24"


def test_unknown_album_has_no_flags(client):
    found = post(client, "/v1/albums/batch", [album(UNKNOWN, "t", "a")])["results"][0]
    assert (found["status"], found["title_match"], found["artist_match"]) == (
        "not_found", None, None)


def test_catalog_without_albums_finds_none(client, out):
    db = sqlite3.connect(out / "catalog.sqlite")
    db.execute("DROP TABLE albums")
    db.commit()
    db.close()
    found = post(client, "/v1/albums/batch", [album(RG, "Nevermind", "Nirvana")])["results"][0]
    assert found["status"] == "not_found"


def test_a_full_batch_is_accepted(client):
    items = [artist(uid(2000 + n), f"name {n}") for n in range(batch.MAX_ITEMS - 1)]
    results = post(client, "/v1/artists/batch", [artist(MBID, "Nirvana"), *items])["results"]
    assert len(results) == batch.MAX_ITEMS and results[0]["name_match"] is True


@pytest.mark.parametrize("path,item", [
    ("/v1/artists/batch", {"id": "a", "name": "b"}),
    ("/v1/albums/batch", {"id": "a", "title": "b", "artist": "c"})])
@pytest.mark.parametrize("count", [0, 201])
def test_item_count_limits(client, path, item, count):
    assert client.post(path, json={"items": [item] * count}).status_code == 422


@pytest.mark.parametrize("item", [{"id": "a"}, {"id": "a", "name": "b", "extra": 1},
                                  {"id": "a" * 201, "name": "b"}])
def test_malformed_items_are_rejected(client, item):
    assert client.post("/v1/artists/batch", json={"items": [item]}).status_code == 422
