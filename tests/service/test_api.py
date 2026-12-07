from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from src.catalog.build import build
from src.dataset.schema import AlbumProfile, ArtistProfile, TrackProfile
from src.merge import build_canonical
from src.service import resolve as lookups
from src.service.app import create_app, parser
from src.service.metrics import ServiceMetrics
from tests.merge.conftest import build_root


def uid(number: int) -> str:
    return f"{number:08d}-0000-4000-8000-abcdefabcdef"


(MBID, NIRVANA_SMALL, GHOST_A, GHOST_B, ALIASED, STONES, PUNCT, FRANK, OTHER_ZAPPA, PINK_BAND,
 PINK_SINGER) = (uid(n) for n in range(1, 12))
# Albums of MBID, oldest first; the single shares its title and only has a year.
BLEACH, RG, SINGLE, UNDATED = (uid(n) for n in range(101, 105))
OTHER_BLEACH, RELEASE, REC = uid(105), uid(150), uid(201)
FINGERPRINT = "AQADtMmSSlmS"
FP_TRACK = f"fp:sha256:{hashlib.sha256(FINGERPRINT.encode()).hexdigest()}"
ALBUMS = ((UNDATED, MBID, "Incesticide", "Album", None),
          (SINGLE, MBID, "Nevermind", "Single", "1991"),
          (RG, MBID, "Nevermind", "Album", "1991-09-24"),
          (BLEACH, MBID, "Bléach", "Album", "1989-06-15"),
          (OTHER_BLEACH, STONES, "Bleach", "Album", "1970"))


def library_tables():
    """Three library tracks of MBID: by recording, by fingerprint and by local ID."""
    def track(local_id, title, **fields):
        return {"local_id": local_id, "artist_local_id": 1, "title": title,
                "artist": "Nirvana", **fields}

    return {
        "artists": [{"local_id": 1, "name": "Nirvana", "mbid": MBID}],
        "tracks": [track(1, "Lithium", recording_mbid=REC, release_mbid=RELEASE,
                         genre="grunge", bpm=123.0, mood_json='{"sad": 0.9}'),
                   track(2, "Polly", audio_fingerprint=FINGERPRINT),
                   track(3, "Breed")],
    }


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
    # The only groups with a title, hence the only ones that become albums.
    for rg, artist, title, kind, day in ALBUMS:
        groups.append({"rg_mbid": rg, "title": title, "primary_type": kind,
                       "secondary_types": [], "first_release_date": day})
        credits.append({"rg_mbid": rg, "artist_mbid": artist})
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
        "mb_release": {
            "releases": [{"release_mbid": RELEASE, "rg_mbid": RG, "status": "Official",
                          "date": "1991-09-24", "country": "US", "track_count": 12}],
            "labels": [{"release_mbid": RELEASE, "label_name": "DGC"}],
        },
        "discogs_master": {"styles": [{"master_id": 1, "value": "Rock & Roll", "kind": "style"}]},
        "local_library": library_tables(),
    }


def publish(root, out):
    build_root(root, catalog_tables())
    build_canonical.run(root, date(2026, 12, 3), labels=())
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


def capped_client(out, miss_log, cap):
    metrics = ServiceMetrics(out / "catalog.sqlite", miss_log)
    app = create_app(out / "catalog.sqlite", miss_log, metrics, miss_log_max_bytes=cap)
    return TestClient(app), metrics


def test_miss_log_rotates_once_beyond_the_cap(out, miss_log):
    client, _ = capped_client(out, miss_log, 400)
    miss_log.parent.mkdir(parents=True)
    older = miss_log.with_name("misses.jsonl.1")
    older.write_text("OLDEST COPY\n")
    for number in range(12):
        assert client.get("/v1/artists", params={"q": f"Nobody {number}"}).status_code == 404
    assert older.exists() and "OLDEST COPY" not in older.read_text()
    assert miss_log.stat().st_size <= 400 + 200  # at most one entry past the cap
    kept = older.read_text().splitlines() + miss_log.read_text().splitlines()
    assert json.loads(kept[-1])["q"] == "Nobody 11"
    assert not miss_log.with_name("misses.jsonl.2").exists()


def test_miss_log_below_the_cap_is_not_rotated(out, miss_log):
    client, _ = capped_client(out, miss_log, 1_000_000)
    for number in range(5):
        client.get("/v1/artists", params={"q": f"Nobody {number}"})
    assert len(miss_log.read_text().splitlines()) == 5
    assert not miss_log.with_name("misses.jsonl.1").exists()


def test_rotation_failure_never_changes_the_answer(out, miss_log, caplog):
    client, metrics = capped_client(out, miss_log, 50)
    miss_log.parent.mkdir(parents=True)
    miss_log.write_text("x" * 100)
    # A non-empty directory in its place makes the replacement fail.
    blocker = miss_log.with_name("misses.jsonl.1")
    blocker.mkdir()
    (blocker / "keep").write_text("1")
    response = client.get("/v1/artists", params={"q": "Nobody"})
    assert response.status_code == 404 and response.json()["status"] == "not_found"
    assert "miss log" in caplog.text
    assert metrics.registry.get_sample_value("crate_brain_miss_log_write_errors_total") == 1


def test_miss_log_bytes_gauge_reads_the_file_size(out, miss_log):
    client, metrics = capped_client(out, miss_log, 1_000_000)
    client.get("/v1/artists", params={"q": "Nobody"})
    size = metrics.registry.get_sample_value("crate_brain_miss_log_bytes")
    assert size == miss_log.stat().st_size > 0


def test_a_zero_cap_never_rotates(out, miss_log):
    client, _ = capped_client(out, miss_log, 0)
    for number in range(5):
        client.get("/v1/artists", params={"q": f"Nobody {number}"})
    assert not miss_log.with_name("misses.jsonl.1").exists()
    assert len(miss_log.read_text().splitlines()) == 5


def test_the_cap_defaults_to_64_mib():
    assert parser().parse_args([]).miss_log_max_bytes == 64 * 1024 * 1024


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


def test_tag_normalize_reports_the_country_of_origin(client):
    body = client.get("/v1/tags/normalize", params={"q": "spanish rap"}).json()
    assert body["origin_countries"] == ["Spain"]
    assert [g["name"] for g in body["genres"]] == ["hip hop"]


def last_miss(miss_log):
    return json.loads(miss_log.read_text().splitlines()[-1])


def album_search(client, artist, title):
    return client.get("/v1/albums", params={"artist": artist, "q": title})


def artist_albums(client, artist=MBID, **params):
    return client.get(f"/v1/artists/{artist}/albums", params=params)


def album_ids(body):
    return [album["meta"]["id"] for album in body["albums"]]


def test_album_by_id_matches_contract(client):
    AlbumProfile.model_validate(client.get(f"/v1/albums/{RG}").json()["profile"])


def test_album_meta_has_first_date_and_sourced_facets(client):
    body = client.get(f"/v1/albums/ {RG.upper()} ").json()
    assert set(body) == {"status", "profile", "meta", "alternatives"}
    assert body["status"] == "found" and body["alternatives"] == []
    meta = body["meta"]
    assert (meta["id"], meta["catalog_version"], meta["first_date"], meta["official"]) == (
        RG, "first", "1991-09-24", True)
    assert set(meta["facets"]) == {"decade", "editions", "labels", "track_count"}
    assert meta["facets"]["labels"] == {"sources": ["musicbrainz_release"], "confidence": "medium"}


def test_album_without_release_or_date(client):
    meta = client.get(f"/v1/albums/{UNDATED}").json()["meta"]
    assert (meta["first_date"], meta["official"], meta["facets"]) == (None, False, {})


def test_unknown_album_is_404_and_logged(client, miss_log):
    response = client.get("/v1/albums/not-an-mbid")
    assert response.status_code == 404
    assert response.json() == {"status": "not_found", "profile": None, "meta": None,
                               "alternatives": []}
    assert (last_miss(miss_log)["kind"], last_miss(miss_log)["q"]) == ("album_id", "not-an-mbid")


def test_artist_albums_are_paged(client):
    assert len(client.get(f"/v1/artists/{MBID}/albums", params={"limit": 1}).json()["albums"]) == 1


def test_artist_albums_go_by_first_date(client):
    body = artist_albums(client, MBID.upper()).json()
    # A year alone counts as the end of that year, and undated albums go last.
    assert album_ids(body) == [BLEACH, RG, SINGLE, UNDATED]
    assert (body["status"], body["total"], body["limit"], body["offset"]) == ("found", 4, 100, 0)
    for album in body["albums"]:
        AlbumProfile.model_validate(album["profile"])
        # Only the album with official releases has signals; the others have no key.
        assert set(album["meta"]) == {
            "id", "catalog_version", "first_date", "official", "facets", "facet_values",
            *(["signals"] if album["meta"]["id"] == RG else [])}


def test_artist_album_pages_follow_each_other(client):
    pages = [artist_albums(client, limit=3, offset=offset).json() for offset in (0, 3, 6)]
    assert [album_ids(page) for page in pages] == [[BLEACH, RG, SINGLE], [UNDATED], []]
    assert [page["total"] for page in pages] == [4, 4, 4]


def test_artist_without_albums_is_not_a_miss(client, miss_log):
    response = artist_albums(client, GHOST_A)
    assert response.status_code == 200
    assert (response.json()["albums"], response.json()["total"]) == ([], 0)
    assert not miss_log.exists()


def test_albums_of_unknown_artist_are_404_and_logged(client, miss_log):
    response = artist_albums(client, uid(999))
    assert response.status_code == 404 and response.json()["status"] == "not_found"
    assert (last_miss(miss_log)["kind"], last_miss(miss_log)["q"]) == ("artist_albums", uid(999))


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 501}, {"offset": -1},
                                    {"offset": 10**30}, {"limit": "x"}])
def test_bad_page_is_422(client, params):
    assert artist_albums(client, **params).status_code == 422


@pytest.mark.parametrize("params", [{"q": "x"}, {"artist": MBID}, {}, {"artist": MBID, "q": " "},
                                    {"artist": " ", "q": "x"}, {"artist": MBID, "q": "x" * 201},
                                    {"artist": "x" * 201, "q": "x"}])
def test_album_search_needs_artist_and_title(client, params):
    assert client.get("/v1/albums", params=params).status_code == 422


def test_album_search_finds_the_artists_only_title(client):
    body = album_search(client, MBID.upper(), "  BLEACH ").json()
    assert body["status"] == "found" and body["meta"]["id"] == BLEACH
    assert body["meta"]["first_date"] == "1989-06-15" and body["alternatives"] == []


def test_albums_sharing_a_title_are_ambiguous(client):
    body = album_search(client, MBID, "nevermind").json()
    assert body["status"] == "ambiguous" and body["profile"] is None and body["meta"] is None
    assert body["alternatives"] == [
        {"id": RG, "album": "Nevermind", "artist": "Nirvana", "primary_type": "Album",
         "secondary_types": [], "first_date": "1991-09-24", "official": True},
        {"id": SINGLE, "album": "Nevermind", "artist": "Nirvana", "primary_type": "Single",
         "secondary_types": [], "first_date": "1991", "official": False}]


@pytest.mark.parametrize("artist,title", [(MBID, "Never"), (GHOST_A, "Nevermind"),
                                          (MBID, "'; DROP TABLE albums;--"), (MBID, "!!!")])
def test_album_search_miss_is_logged_with_its_artist(client, miss_log, artist, title):
    response = album_search(client, artist, title)
    assert response.status_code == 404 and response.json()["status"] == "not_found"
    entry = last_miss(miss_log)
    assert (entry["kind"], entry["artist"], entry["q"]) == ("album_title", artist, title)


def test_track_by_recording_id(client):
    TrackProfile.model_validate(client.get(f"/v1/tracks/{REC}").json()["profile"])


def test_track_meta_has_sourced_facets(client):
    body = client.get(f"/v1/tracks/{REC.upper()}").json()
    assert body["status"] == "found" and body["alternatives"] == []
    assert body["profile"]["release_group_mbid"] == RG
    assert set(body["meta"]) == {"id", "catalog_version", "facets", "facet_values"}
    assert (body["meta"]["id"], body["meta"]["catalog_version"]) == (REC, "first")
    assert set(body["meta"]["facets"]) == {
        "genres", "audio", "audio.moods", "artist_mbid", "release_group_mbid"}
    assert all(facet["sources"] for facet in body["meta"]["facets"].values())


@pytest.mark.parametrize("entity,title", [(FP_TRACK, "Polly"), ("local-track:uid-3", "Breed")])
def test_track_by_entity_id(client, entity, title):
    assert client.get(f"/v1/tracks/{entity}").json()["profile"]["track"] == title


def test_track_is_found_by_a_recording_id_that_is_not_its_entity_id(client, out):
    db = sqlite3.connect(out / "catalog.sqlite")
    db.execute("UPDATE tracks SET recording_mbid='merged-recording' "
               "WHERE entity_id='local-track:uid-3'")
    db.commit()
    db.close()
    body = client.get("/v1/tracks/merged-recording").json()
    assert body["meta"]["id"] == "local-track:uid-3"


def test_unknown_track_is_404_and_logged(client, miss_log):
    response = client.get(f"/v1/tracks/{uid(999)}")
    assert response.status_code == 404 and response.json()["status"] == "not_found"
    assert (last_miss(miss_log)["kind"], last_miss(miss_log)["q"]) == ("track", uid(999))


def test_health_counts_albums_and_tracks(client):
    health = client.get("/v1/health").json()
    assert (health["albums"], health["tracks"]) == (5, 3)


@pytest.fixture
def old_catalog(out):
    """A catalog published before albums and tracks, as one rolled back to would be."""
    db = sqlite3.connect(out / "catalog.sqlite")
    db.executescript("DROP TABLE albums; DROP TABLE tracks;"
                     "DELETE FROM meta WHERE key IN ('albums', 'tracks');")
    db.close()


def test_older_catalog_is_still_served(client, old_catalog):
    health = client.get("/v1/health").json()
    assert (health["albums"], health["tracks"]) == (0, 0)
    assert client.get(f"/v1/artists/{MBID}").status_code == 200
    assert client.get(f"/v1/albums/{RG}").status_code == 404
    assert album_search(client, MBID, "Bleach").status_code == 404
    assert client.get(f"/v1/tracks/{REC}").status_code == 404
    assert artist_albums(client).json()["albums"] == []


def query_plans(path, call):
    """The plan of every lookup ``call`` makes over albums or tracks."""
    db = sqlite3.connect(path)
    try:
        statements: list[str] = []
        db.set_trace_callback(statements.append)
        call(db)
        db.set_trace_callback(None)
        return [" | ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql))
                for sql in statements
                if ("FROM albums" in sql or "FROM tracks" in sql) and "sqlite_master" not in sql]
    finally:
        db.close()


@pytest.mark.parametrize("call,indexes", [
    (lambda db: lookups.get_album(db, RG), ["sqlite_autoindex_albums_1"]),
    (lambda db: lookups.find_album(db, MBID, "Nevermind"), ["albums_title"]),
    (lambda db: lookups.artist_albums(db, MBID, 100, 0), ["albums_artist", "albums_artist"]),
    # A found track also reads its album, for what it inherits.
    (lambda db: lookups.get_track(db, REC),
     ["sqlite_autoindex_tracks_1", "sqlite_autoindex_albums_1"]),
    (lambda db: lookups.get_track(db, "merged-recording"),
     ["sqlite_autoindex_tracks_1", "tracks_recording"]),
])
def test_lookups_use_their_index(out, call, indexes):
    plans = query_plans(out / "catalog.sqlite", call)
    assert len(plans) == len(indexes)
    for plan, index in zip(plans, indexes):
        assert plan.startswith("SEARCH") and index in plan and "SCAN" not in plan, plan


def test_artist_albums_are_read_in_index_order(out):
    """A page must not sort the whole discography first."""
    plans = query_plans(out / "catalog.sqlite", lambda db: lookups.artist_albums(db, MBID, 1, 2))
    assert not any("TEMP B-TREE" in plan for plan in plans), plans


def change_catalog(out, *statements):
    db = sqlite3.connect((out / "catalog.sqlite").resolve())
    with db:
        for statement in statements:
            db.execute(statement)
    db.close()


def test_tag_normalize_reports_the_featured_labels(out, client):
    change_catalog(out, "INSERT INTO featured_labels(slug, name, aliases_json, mbids_json, "
                        "discogs_ids_json, tag_match, takes_genre) VALUES "
                        "('harbour', 'harbour', '[\"harbour sound\"]', '[\"L-H\"]', '[]', "
                        "'anywhere', 0)")
    body = client.get("/v1/tags/normalize", params={"q": "harbour records grunge"}).json()
    assert body["labels"] == ["harbour", "harbour sound"]
    assert [genre["name"] for genre in body["genres"]] == ["grunge"]


def test_tag_normalize_works_on_a_catalog_without_labels(out, client):
    change_catalog(out, "DROP TABLE featured_labels")
    response = client.get("/v1/tags/normalize", params={"q": "harbour records grunge"})
    assert (response.status_code, response.json()["labels"]) == (200, [])
