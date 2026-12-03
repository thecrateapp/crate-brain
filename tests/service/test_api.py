from __future__ import annotations

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from src.catalog.build import build
from src.dataset.schema import ArtistProfile
from src.merge import build_canonical
from src.service.app import create_app
from tests.merge.conftest import build_root


def uid(number: int) -> str:
    return f"{number:08d}-0000-4000-8000-abcdefabcdef"


(MBID, NIRVANA_SMALL, GHOST_A, GHOST_B, ALIASED, STONES, PUNCT, FRANK, OTHER_ZAPPA, PINK_BAND,
 PINK_SINGER) = (uid(n) for n in range(1, 12))


def catalog_tables():
    artists = [(MBID, "Nirvana", 120), (NIRVANA_SMALL, "Nirvana", 12), (GHOST_A, "Ghost", 50),
               (GHOST_B, "Ghost", 20), (ALIASED, "Official Name", 1),
               (STONES, "The Rolling Stones", 3), (PUNCT, "!!!", 2),
               (FRANK, "Frank Zappa", 60), (OTHER_ZAPPA, "Zappa", 1),
               (PINK_BAND, "Pink", 20), (PINK_SINGER, "P!nk", 40)]
    groups, credits = [], []
    for mbid, _, count in artists:
        for number in range(count):
            rg = f"{mbid}-{number}"
            groups.append({"rg_mbid": rg, "primary_type": "Album", "secondary_types": [],
                           "first_release_date": "1991"})
            credits.append({"rg_mbid": rg, "artist_mbid": mbid})
    return {
        "mb_artist": {
            "artists": [{"mbid": mbid, "name": name, "country": "US", "ended": False}
                        for mbid, name, _ in artists],
            "aliases": [{"mbid": ALIASED, "alias": "Nickname"},
                        {"mbid": FRANK, "alias": "Zappa"}, {"mbid": PINK_SINGER, "alias": "Pink"}],
            "tags": [{"mbid": MBID, "tag": "grunge", "votes": 9, "is_genre": True},
                     {"mbid": MBID, "tag": "rock and roll", "votes": 1, "is_genre": True}],
        },
        "mb_release_group": {"release_groups": groups, "credits": credits},
        "discogs_master": {"styles": [{"master_id": 1, "value": "Rock & Roll", "kind": "style"}]},
    }


def publish(root, out):
    build_root(root, catalog_tables())
    build_canonical.run(root, date(2026, 12, 3))
    build(root / "canonical", out, 1, [])


@pytest.fixture
def out(tmp_path):
    publish(tmp_path / "first", tmp_path / "catalog")
    return tmp_path / "catalog"


@pytest.fixture
def miss_log(tmp_path):
    return tmp_path / "service" / "misses.jsonl"


@pytest.fixture
def client(out, miss_log):
    return TestClient(create_app(out / "catalog.sqlite", miss_log))


@pytest.fixture
def client_with_unwritable_log(out, tmp_path):
    """The log's directory is taken by a regular file, so nothing can be appended."""
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    app = create_app(out / "catalog.sqlite", blocker / "misses.jsonl")
    return TestClient(app, raise_server_exceptions=False)


def search(client, query):
    return client.get("/v1/artists", params={"q": query}).json()


def test_found_by_id_case_insensitive(client):
    body = client.get(f"/v1/artists/{MBID.upper()}").json()
    assert body["status"] == "found" and body["meta"]["id"] == MBID
    assert body["meta"]["catalog_version"] == "first"
    assert body["meta"]["facets"]["genres"]["sources"] == ["musicbrainz_artist"]


def test_profile_matches_contract(client):
    ArtistProfile.model_validate(client.get(f"/v1/artists/{MBID}").json()["profile"])


def test_dominant_homonym_is_found(client):
    body = search(client, "Nirvana")
    assert body["status"] == "found" and body["meta"]["id"] == MBID
    assert [a["id"] for a in body["alternatives"]] == [NIRVANA_SMALL]


def test_close_homonyms_are_ambiguous(client):
    body = search(client, "ghost")
    assert body["status"] == "ambiguous" and body["profile"] is None and body["meta"] is None
    assert [a["id"] for a in body["alternatives"]] == [GHOST_A, GHOST_B]
    assert set(body["alternatives"][0]) == {"id", "name", "country", "begin", "end", "disambiguation"}


def test_alias_used_when_no_exact_name(client):
    assert search(client, "nickname")["meta"]["id"] == ALIASED


def test_partial_match_is_never_found(client):
    body = search(client, "Rolling")
    assert body["status"] == "ambiguous" and body["alternatives"][0]["id"] == STONES


def test_punctuation_name_resolves(client):
    assert search(client, "!!!")["meta"]["id"] == PUNCT


@pytest.mark.parametrize("q", ["AC/DC", 'a"b', "NOT", "*", "(", "x OR", "'; DROP TABLE artists;--",
                               "!!!", "†††", "NEAR(a b)", "name_norm:ghost"])
def test_hostile_queries_never_500(client, q):
    assert client.get("/v1/artists", params={"q": q}).status_code in (200, 404)


def test_miss_is_logged(client, miss_log):
    response = client.get("/v1/artists", params={"q": "Nobody"})
    assert response.status_code == 404 and response.json()["status"] == "not_found"
    entry = json.loads(miss_log.read_text().splitlines()[-1])
    assert (entry["kind"], entry["q"]) == ("name", "Nobody") and entry["ts"]


def test_unknown_id_is_404_and_logged(client, miss_log):
    assert client.get("/v1/artists/not-an-mbid").status_code == 404
    assert json.loads(miss_log.read_text().splitlines()[-1])["kind"] == "id"


def test_unwritable_miss_log_still_answers_404(client_with_unwritable_log):
    assert client_with_unwritable_log.get("/v1/artists", params={"q": "Nobody"}).status_code == 404


def test_unwritable_miss_log_is_reported(client_with_unwritable_log, caplog):
    response = client_with_unwritable_log.get("/v1/artists/not-an-mbid")
    assert response.status_code == 404 and response.json()["status"] == "not_found"
    assert "miss log" in caplog.text


@pytest.mark.parametrize("q", ["", "   ", "x" * 201])
def test_bad_query_is_422(client, q):
    assert client.get("/v1/artists", params={"q": q}).status_code == 422


def test_missing_catalog_is_503(tmp_path):
    app = create_app(tmp_path / "none.sqlite", tmp_path / "m.jsonl")
    assert TestClient(app).get("/v1/health").status_code == 503


def test_new_catalog_is_picked_up_without_restart(client, tmp_path, out):
    assert client.get("/v1/health").json()["catalog_version"] == "first"
    publish(tmp_path / "second", out)
    health = client.get("/v1/health").json()
    assert health["catalog_version"] == "second" and health["artists"] == 11
    assert health["with_genres"] == 1 and "discogs_artist" in health["missing_sources"]


def test_prolific_alias_holder_beats_obscure_namesake(client):
    body = search(client, "Zappa")
    assert body["status"] == "found" and body["meta"]["id"] == FRANK
    assert [a["id"] for a in body["alternatives"]] == [OTHER_ZAPPA]


def test_name_and_alias_holders_of_similar_weight_are_ambiguous(client):
    body = search(client, "Pink")
    assert body["status"] == "ambiguous"
    assert [a["id"] for a in body["alternatives"]] == [PINK_SINGER, PINK_BAND]


def test_tag_spelling_variants_use_the_musicbrainz_name(client):
    body = client.get("/v1/tags/normalize", params={"q": "rock n roll"}).json()
    assert [g["name"] for g in body["genres"]] == ["rock and roll"]


def test_tag_normalize(client):
    body = client.get("/v1/tags/normalize", params={"q": "80s grunge"}).json()
    assert body["eras"] == ["1980s"] and [g["name"] for g in body["genres"]] == ["grunge"]
