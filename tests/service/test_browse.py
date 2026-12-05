"""Browsing featured labels and scenes."""
from __future__ import annotations

import json
import shutil
import sqlite3
from dataclasses import replace
from datetime import date

import pytest
from fastapi.testclient import TestClient

from src.catalog.build import build
from src.dataset.schema import AlbumProfile
from src.merge import build_canonical
from src.merge.featured_labels import FeaturedLabel
from src.service import browse
from src.service.app import create_app
from tests.merge.conftest import build_root
from tests.service.test_api import BLEACH, FRANK, MBID, OTHER_BLEACH, RG, STONES, uid
from tests.service.test_facet_values_api import DGC, GRUNGE, TABLES, featured_tables

FIRST, SECOND = uid(106), uid(107)
LABEL = replace(DGC, aliases=("david geffen company",), discogs_ids=(77,))
OTHER = FeaturedLabel(facet="sub pop", mbids=("L-SUB",), discogs_ids=(), aliases=(),
                      tag_match="anywhere", takes_genre=True, reviewed=True)


def browse_tables():
    """Frank Zappa has two original discs on DGC and the Stones a reissue there."""
    tables = featured_tables()
    tables["mb_artist"]["tags"].append(
        {"mbid": STONES, "tag": "madchester", "votes": 3, "is_genre": False})
    groups, releases = tables["mb_release_group"], tables["mb_release"]
    for rg, title, day in ((FIRST, "First", "1994"), (SECOND, "Second", "1996")):
        groups["release_groups"].append({"rg_mbid": rg, "title": title, "primary_type": "Album",
                                         "secondary_types": [], "first_release_date": day})
        groups["credits"].append({"rg_mbid": rg, "artist_mbid": FRANK})
    for number, rg, day in ((161, FIRST, "1994"), (162, SECOND, "1996"),
                            (163, OTHER_BLEACH, "1995")):
        releases["releases"].append({"release_mbid": uid(number), "rg_mbid": rg,
                                     "status": "Official", "date": day, "country": "US",
                                     "track_count": 10})
        releases["labels"].append(
            {"release_mbid": uid(number), "label_name": "DGC", "label_mbid": "L-DGC"})
    # The earlier edition that makes the Stones' one on DGC a reissue.
    releases["releases"].append({"release_mbid": uid(164), "rg_mbid": OTHER_BLEACH,
                                 "status": "Official", "date": "1970", "country": "GB",
                                 "track_count": 10})
    return tables


@pytest.fixture(scope="module")
def catalog(tmp_path_factory):
    root = tmp_path_factory.mktemp("browse")
    build_root(root / "first", browse_tables())
    build_canonical.run(root / "first", date(2026, 12, 3), labels=(LABEL, OTHER),
                        scenes=(GRUNGE,))
    return build(root / "first" / "canonical", root / "catalog", 1, [])


@pytest.fixture
def miss_log(tmp_path):
    return tmp_path / "misses.jsonl"


@pytest.fixture
def client(catalog, miss_log):
    return TestClient(create_app(catalog, miss_log))


def get(client, path, **params):
    response = client.get(path, params=params or None)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["catalog_version"] == "first"
    return body


def ids(body):
    return [album["meta"]["id"] for album in body["albums"]]


DGC_SUMMARY = {"slug": "dgc", "name": "dgc", "aliases": ["david geffen company"],
               "albums": {"original": 3, "reissue": 1, "undated": 0}, "artists": 2}


def test_labels_are_listed_with_their_counts(client):
    labels = get(client, "/v1/labels")["labels"]
    assert [label["slug"] for label in labels] == ["dgc", "sub-pop"]
    assert labels[0] == DGC_SUMMARY


@pytest.mark.parametrize("q,slugs", [
    ("DG", ["dgc"]), ("Geffen", ["dgc"]), ("sub", ["sub-pop"]), ("zzz", [])])
def test_labels_are_filtered_by_name_or_alias(client, q, slugs):
    assert [label["slug"] for label in get(client, "/v1/labels", q=q)["labels"]] == slugs


def test_a_label_says_its_identifiers(client):
    assert get(client, "/v1/labels/DGC")["label"] == {
        **DGC_SUMMARY, "mbids": ["L-DGC"], "discogs_ids": [77]}


def test_label_albums_are_original_ones_by_default(client):
    body = get(client, "/v1/labels/dgc/albums")
    assert ids(body) == [RG, FIRST, SECOND]
    assert (body["total"], body["limit"], body["offset"]) == (3, 100, 0)
    for album in body["albums"]:
        AlbumProfile.model_validate(album["profile"])
        assert any(v["dimension"] == "label" and v["slug"] == "dgc"
                   for v in album["meta"]["facet_values"])


def test_label_albums_of_several_roles(client):
    body = get(client, "/v1/labels/dgc/albums", role=["original", "reissue"])
    assert ids(body) == [OTHER_BLEACH, RG, FIRST, SECOND]
    assert ids(get(client, "/v1/labels/dgc/albums", role="reissue")) == [OTHER_BLEACH]


@pytest.mark.parametrize("params", [
    {"role": "bogus"}, {"limit": 0}, {"limit": 501}, {"offset": -1}, {"offset": 10_000_001}])
def test_bad_page_parameters_are_422(client, params):
    assert client.get("/v1/labels/dgc/albums", params=params).status_code == 422


def test_label_albums_are_paged(client):
    body = get(client, "/v1/labels/dgc/albums", limit=2, offset=2)
    assert (ids(body), body["total"]) == ([SECOND], 3)


def test_label_artists_go_by_original_discs(client):
    body = get(client, "/v1/labels/dgc/artists")
    # The Stones only have a reissue there.
    assert body["artists"] == [
        {"id": FRANK, "name": "Frank Zappa", "country": "United States", "albums": 2,
         "confidence": "high"},
        {"id": MBID, "name": "Nirvana", "country": "United States", "albums": 1,
         "confidence": "high"}]
    assert (body["total"], body["limit"], body["offset"]) == (2, 100, 0)
    assert [a["id"] for a in get(client, "/v1/labels/dgc/artists", limit=1, offset=1)["artists"]
            ] == [MBID]


@pytest.fixture
def graded(catalog, tmp_path, miss_log):
    """Frank Zappa's discs on DGC are medium and low, Nirvana's only low."""
    path = tmp_path / "graded.sqlite"
    shutil.copy(catalog.resolve(), path)
    db = sqlite3.connect(path)
    for rg, confidence in ((FIRST, "medium"), (SECOND, "low"), (RG, "low")):
        db.execute("UPDATE album_labels SET confidence=? WHERE rg_mbid=? AND slug='dgc'",
                   [confidence, rg])
    db.commit()
    db.close()
    return TestClient(create_app(path, miss_log))


def rated(body):
    return [(a["id"], a["albums"], a["confidence"]) for a in body["artists"]]


def test_a_label_artist_has_the_confidence_of_its_best_original_disc(graded):
    body = get(graded, "/v1/labels/dgc/artists")
    assert rated(body) == [(FRANK, 2, "medium"), (MBID, 1, "low")]
    assert body["total"] == 2


@pytest.mark.parametrize("minimum,artists,albums", [
    ("low", [(FRANK, 2, "medium"), (MBID, 1, "low")], [RG, FIRST, SECOND]),
    ("medium", [(FRANK, 1, "medium")], [FIRST]),
    ("high", [], [])])
def test_label_pages_can_ask_for_a_minimum_confidence(graded, minimum, artists, albums):
    found = get(graded, "/v1/labels/dgc/artists", min_confidence=minimum)
    assert (rated(found), found["total"]) == (artists, len(artists))
    listed = get(graded, "/v1/labels/dgc/albums", min_confidence=minimum)
    assert (ids(listed), listed["total"]) == (albums, len(albums))


def test_the_total_of_a_filtered_page_counts_beyond_it(graded):
    body = get(graded, "/v1/labels/dgc/artists", min_confidence="medium", offset=1)
    assert (body["artists"], body["total"]) == ([], 1)


@pytest.mark.parametrize("route", ["albums", "artists"])
def test_an_unknown_confidence_is_422(client, route):
    response = client.get(f"/v1/labels/dgc/{route}", params={"min_confidence": "sure"})
    assert response.status_code == 422


def test_scenes_are_listed_and_filtered(client):
    scenes = get(client, "/v1/scenes")["scenes"]
    assert [scene["slug"] for scene in scenes] == ["madchester", "seattle-grunge"]
    assert scenes[1] == {"slug": "seattle-grunge", "name": "seattle grunge", "first_year": 1986,
                         "last_year": 1990, "artists": 1}
    assert [s["slug"] for s in get(client, "/v1/scenes", q="Grunge")["scenes"]] == [
        "seattle-grunge"]
    assert get(client, "/v1/scenes/seattle-grunge")["scene"] == scenes[1]


def test_a_scene_with_years_lists_the_albums_of_those_years(client):
    body = get(client, "/v1/scenes/seattle-grunge/albums")
    assert (ids(body), body["total"]) == ([BLEACH], 1)
    assert get(client, "/v1/scenes/seattle-grunge/artists")["artists"] == [
        {"id": MBID, "name": "Nirvana", "country": "United States", "albums": 1}]


def test_a_scene_without_definition_has_artists_and_no_albums(client):
    body = get(client, "/v1/scenes/madchester/albums")
    assert (ids(body), body["total"]) == ([], 0)
    artists = get(client, "/v1/scenes/madchester/artists")
    assert artists["total"] == 1
    assert [(a["id"], a["albums"]) for a in artists["artists"]] == [(STONES, 0)]


@pytest.mark.parametrize("path,kind", [
    ("/v1/labels/nope", "label"), ("/v1/labels/nope/albums", "label"),
    ("/v1/labels/nope/artists", "label"), ("/v1/scenes/nope", "scene"),
    ("/v1/scenes/nope/albums", "scene"), ("/v1/scenes/nope/artists", "scene")])
def test_an_unknown_slug_is_a_logged_miss(client, miss_log, path, kind):
    response = client.get(path)
    assert response.status_code == 404 and response.json()["status"] == "not_found"
    entry = json.loads(miss_log.read_text().splitlines()[-1])
    assert (entry["kind"], entry["q"]) == (kind, "nope")


@pytest.mark.parametrize("call", [
    lambda db: browse.label_albums(db, "dgc", ["original", "reissue"], 100, 0),
    lambda db: browse.label_artists(db, "dgc", 100, 0),
    lambda db: browse.label_albums(db, "dgc", ["original"], 100, 0, "medium"),
    lambda db: browse.label_artists(db, "dgc", 100, 0, "medium"),
    lambda db: browse.scene_albums(db, "seattle-grunge", 100, 0),
    lambda db: browse.scene_artist_page(db, "seattle-grunge", 100, 0),
])
def test_browsing_never_walks_the_big_tables(catalog, call):
    """Albums, artists and their relations hold millions of rows."""
    db = sqlite3.connect(catalog)
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    call(db)
    db.set_trace_callback(None)
    assert statements
    for sql in statements:
        plan = " | ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql))
        # "a" is how the relations and artists of a page are aliased.
        for table in ("albums", "artists", "album_labels", "release_years", "scene_artists", "a"):
            assert f"SCAN {table} " not in f"{plan} ", f"{sql}\n{plan}"
    db.close()


def test_an_older_catalog_has_no_labels_or_scenes(catalog, tmp_path, miss_log):
    path = tmp_path / "older.sqlite"
    shutil.copy(catalog.resolve(), path)
    db = sqlite3.connect(path)
    for table in TABLES:
        db.execute(f"DROP TABLE {table}")
    db.commit()
    db.close()
    older = TestClient(create_app(path, miss_log))
    assert get(older, "/v1/labels")["labels"] == []
    assert get(older, "/v1/scenes")["scenes"] == []
    for route in ("labels/dgc", "labels/dgc/albums", "labels/dgc/artists", "scenes/madchester",
                  "scenes/madchester/albums", "scenes/madchester/artists"):
        assert older.get(f"/v1/{route}").status_code == 404
