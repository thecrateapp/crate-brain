"""``meta.facet_values`` on artist, album and track lookups."""
from __future__ import annotations

import shutil
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from src.catalog.build import build
from src.dataset.schema import AlbumProfile, ArtistProfile, TrackProfile
from src.merge import build_canonical
from src.merge.featured_labels import FeaturedLabel
from src.merge.scenes import Place, SceneDefinition
from src.service import batch
from src.service import resolve as lookups
from src.service.app import create_app
from tests.merge.conftest import build_root
from tests.service.test_api import BLEACH, MBID, REC, RELEASE, RG, catalog_tables, uid

LATER, BLEACH_COPY = uid(151), uid(152)
DGC = FeaturedLabel(facet="dgc", mbids=("L-DGC",), discogs_ids=(), aliases=(),
                    tag_match="marked", takes_genre=False, reviewed=True)
GRUNGE = SceneDefinition(name="seattle grunge", aliases=(), places=(Place("United States"),),
                         genres=("grunge",), first_year=1986, last_year=1990, reviewed=True)
TABLES = ("featured_labels", "album_labels", "release_years", "scenes", "scene_artists")


def featured_tables():
    tables = catalog_tables()
    tables["mb_artist"]["tags"].append(
        {"mbid": MBID, "tag": "seattle grunge", "votes": 5, "is_genre": False})
    releases = tables["mb_release"]
    releases["labels"][0]["label_mbid"] = "L-DGC"
    releases["releases"] += [
        {"release_mbid": LATER, "rg_mbid": RG, "status": "Official", "date": "2011-09-27",
         "country": "US", "track_count": 12},
        {"release_mbid": BLEACH_COPY, "rg_mbid": BLEACH, "status": "Official",
         "date": "1989-06-15", "country": "US", "track_count": 11}]
    tables["local_library"]["tracks"][0]["title"] = "Lithium (Live)"
    return tables


@pytest.fixture(scope="module")
def catalog(tmp_path_factory):
    root = tmp_path_factory.mktemp("featured")
    build_root(root / "first", featured_tables())
    build_canonical.run(root / "first", date(2026, 12, 3), labels=(DGC,), scenes=(GRUNGE,))
    return build(root / "first" / "canonical", root / "catalog", 1, [])


def served(path, tmp_path):
    return TestClient(create_app(path, tmp_path / "misses.jsonl"))


@pytest.fixture
def client(catalog, tmp_path):
    return served(catalog, tmp_path)


def get(client, path, **params):
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def post(client, path, items):
    response = client.post(path, json={"items": items})
    assert response.status_code == 200, response.text
    return response.json()["results"]


def pairs(meta):
    return [(value["dimension"], value["slug"]) for value in meta["facet_values"]]


def value(meta, dimension, slug):
    found, = [v for v in meta["facet_values"]
              if (v["dimension"], v["slug"]) == (dimension, slug)]
    return found


def copy_of(identifier, release):
    return {"id": identifier, "title": "Nevermind", "artist": "Nirvana",
            "release_mbid": release}


def editions(meta):
    return [slug for dimension, slug in pairs(meta) if slug.endswith("edition")]


def test_artist_facet_values(client):
    meta = get(client, f"/v1/artists/{MBID}")["meta"]
    # One studio album in each decade.
    assert pairs(meta) == [("origin", "united-states"), ("era", "1980s"), ("era", "1990s"),
                           ("scene", "seattle-grunge"), ("label", "dgc")]
    dgc = value(meta, "label", "dgc")
    assert (dgc["role"], dgc["name"], dgc["label_mbid"]) == ("original", "dgc", "L-DGC")
    assert dgc["sources"] and dgc["confidence"] in ("low", "medium", "high")
    # Absent values are left out rather than sent as null.
    assert set(value(meta, "era", "1990s")) == {
        "dimension", "slug", "name", "confidence", "sources"}
    assert get(client, "/v1/artists", q="Nirvana")["meta"]["facet_values"] == meta["facet_values"]


def test_album_facet_values(client):
    nevermind = get(client, f"/v1/albums/{RG}")["meta"]
    assert pairs(nevermind) == [("origin", "united-states"), ("era", "1990s"), ("label", "dgc"),
                                ("version", "studio")]
    dgc = value(nevermind, "label", "dgc")
    assert (dgc["role"], dgc["label_mbid"]) == ("original", "L-DGC")
    bleach = get(client, "/v1/albums", artist=MBID, q="Bléach")["meta"]
    assert pairs(bleach) == [("origin", "united-states"), ("era", "1980s"),
                             ("scene", "seattle-grunge"), ("version", "studio")]


def test_a_batch_copy_says_its_edition(client):
    results = post(client, "/v1/albums/batch",
                   [copy_of(RG, RELEASE), copy_of(RG, f" {LATER.upper()} "),
                    {"id": RG, "title": "Nevermind", "artist": "Nirvana"}])
    assert [editions(r["meta"]) for r in results] == [["original-edition"], ["later-edition"], []]
    edition = value(results[1]["meta"], "version", "later-edition")
    assert (edition["name"], edition["confidence"]) == ("later edition", "medium")


@pytest.mark.parametrize("release", [BLEACH_COPY, uid(999), "", "   ", "not an id", None])
def test_a_copy_of_another_album_is_ignored(client, release):
    result, = post(client, "/v1/albums/batch", [copy_of(RG, release)])
    assert result["status"] == "found" and editions(result["meta"]) == []


def test_track_facet_values(client):
    meta = get(client, f"/v1/tracks/{REC}")["meta"]
    assert pairs(meta) == [("origin", "united-states"), ("era", "1990s"), ("label", "dgc"),
                           ("version", "studio"), ("version", "live")]
    assert value(meta, "version", "live")["confidence"] == "low"


def test_a_track_without_an_album_has_its_origin(client):
    meta = get(client, "/v1/tracks/local-track:uid-3")["meta"]
    assert pairs(meta) == [("origin", "united-states")]


def test_albums_of_artist_carry_facet_values(client):
    albums = get(client, f"/v1/artists/{MBID}/albums")["albums"]
    by_id = {album["meta"]["id"]: album["meta"] for album in albums}
    assert ("label", "dgc") in pairs(by_id[RG])
    assert ("scene", "seattle-grunge") in pairs(by_id[BLEACH])
    assert ("label", "dgc") not in pairs(by_id[BLEACH])
    assert all("facet_values" in meta for meta in by_id.values())


def test_artist_batch_carries_facet_values(client):
    found, missing = post(client, "/v1/artists/batch",
                          [{"id": MBID, "name": "Nirvana"}, {"id": uid(999), "name": "x"}])
    assert found["meta"] == get(client, f"/v1/artists/{MBID}")["meta"]
    assert missing["meta"] is None


def test_a_batch_asks_each_table_a_bounded_number_of_times(catalog, tmp_path, monkeypatch):
    statements: list[str] = []
    connect = sqlite3.connect

    def traced(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_trace_callback(statements.append)
        return db

    monkeypatch.setattr(sqlite3, "connect", traced)
    client = served(catalog, tmp_path)
    items = [copy_of(RG, RELEASE), copy_of(BLEACH, BLEACH_COPY), copy_of(RG, LATER)]
    post(client, "/v1/albums/batch", items[:1])
    one = len(statements)
    statements.clear()
    post(client, "/v1/albums/batch", items)
    assert len(statements) == one


@pytest.mark.parametrize("call", [
    lambda db: lookups.get_by_id(db, MBID),
    lambda db: lookups.get_album(db, RG),
    lambda db: lookups.get_track(db, REC),
    lambda db: lookups.artist_albums(db, MBID, 100, 0),
    lambda db: batch.albums(db, [batch.AlbumItem(**copy_of(RG, RELEASE))]),
])
def test_label_relations_and_copies_are_searched_by_key(catalog, call):
    """These tables hold millions of rows: no lookup may walk them or a label's discs."""
    db = sqlite3.connect(catalog)
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    call(db)
    db.set_trace_callback(None)
    plans = {sql: " | ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql))
             for sql in statements
             if ("album_labels a" in sql or "FROM release_years" in sql)}
    db.close()
    assert plans
    for sql, plan in plans.items():
        if "release_years" in sql:
            assert "SEARCH release_years" in plan and "SCAN" not in plan, plan
        else:
            assert ("SEARCH a USING INDEX album_labels_artist" in plan
                    or "SEARCH a USING INDEX sqlite_autoindex_album_labels_1" in plan), plan
            assert "SCAN a" not in plan, plan


def test_profiles_still_match_their_contracts(client):
    ArtistProfile.model_validate(get(client, f"/v1/artists/{MBID}")["profile"])
    AlbumProfile.model_validate(get(client, f"/v1/albums/{RG}")["profile"])
    TrackProfile.model_validate(get(client, f"/v1/tracks/{REC}")["profile"])


@pytest.fixture
def older(catalog, tmp_path):
    """A copy of the catalog as published before the featured labels."""
    path = tmp_path / "older.sqlite"
    shutil.copy(catalog.resolve(), path)
    db = sqlite3.connect(path)
    for table in TABLES:
        db.execute(f"DROP TABLE {table}")
    db.execute("ALTER TABLE artists DROP COLUMN principal_decades")
    db.commit()
    db.close()
    return served(path, tmp_path)


def test_an_older_catalog_serves_without_facet_values(older):
    metas = [get(older, f"/v1/artists/{MBID}")["meta"],
             get(older, f"/v1/albums/{RG}")["meta"],
             get(older, "/v1/albums", artist=MBID, q="Bléach")["meta"],
             get(older, f"/v1/tracks/{REC}")["meta"]]
    metas += [album["meta"] for album in get(older, f"/v1/artists/{MBID}/albums")["albums"]]
    metas += [r["meta"] for r in post(older, "/v1/artists/batch",
                                      [{"id": MBID, "name": "Nirvana"}])]
    metas += [r["meta"] for r in post(older, "/v1/albums/batch", [copy_of(RG, RELEASE)])]
    assert all("facet_values" not in meta for meta in metas)
