"""Tiny source snapshots covering the identity rules."""
from __future__ import annotations

import pytest

from src.etl import (extract_listenbrainz, extract_discogs_artists, extract_discogs_masters, extract_discogs_releases,
                     extract_local_library, extract_mb_artists, extract_mb_labels,
                     extract_mb_events, extract_mb_release_groups, extract_mb_releases,
                     extract_mb_works, extract_wikidata)
from src.etl.snapshot import SnapshotWriter
from src.merge.evidence import SPECIAL_MBIDS

SOURCES = {module.SOURCE: module.SCHEMAS for module in (
    extract_mb_artists, extract_mb_release_groups, extract_mb_releases, extract_mb_labels,
    extract_discogs_artists, extract_discogs_masters, extract_discogs_releases,
    extract_local_library, extract_mb_works, extract_mb_events)}
RELEASE_SOURCES = (extract_mb_releases.SOURCE, extract_mb_labels.SOURCE,
                   extract_discogs_releases.SOURCE)
NO_LABEL_MBID = "157afde4-4bf5-4039-8ad2-5a15acc85176"
SOURCES[extract_wikidata.ARTIST_SOURCE] = extract_wikidata.ARTIST_SCHEMAS
SOURCES[extract_wikidata.TERM_SOURCE] = extract_wikidata.TERM_SCHEMAS
SOURCES[extract_listenbrainz.ARTIST_SOURCE] = extract_listenbrainz.ARTIST_SCHEMAS
SOURCES[extract_listenbrainz.RECORDING_SOURCE] = extract_listenbrainz.RECORDING_SCHEMAS


def _wd_claim(qid, prop, target, ordinal=0, preferred=False):
    return {"qid": qid, "property": prop, "target": target, "ordinal": ordinal,
            "preferred": preferred}


def _release(release_mbid, rg_mbid, status):
    return {"release_mbid": release_mbid, "rg_mbid": rg_mbid, "status": status, "track_count": 1}


def _mb_label(release_mbid, label_mbid, name):
    return {"release_mbid": release_mbid, "label_mbid": label_mbid, "label_name": name}


def _discogs_label(release_id, label_id, name):
    return {"release_id": release_id, "discogs_label_id": label_id, "name": name}


def write_source(root, source, tables):
    schemas = SOURCES[source]
    writer = SnapshotWriter(root, source, None, schemas)
    writer.add(1, {name: [{field: row.get(field) for field in schema.names}
                          for row in tables.get(name, [])]
                   for name, schema in schemas.items()})
    writer.finish(1)


def sample_tables() -> dict[str, dict[str, list[dict]]]:
    return {
        "mb_artist": {
            "artists": [{"mbid": mbid, "name": f"Artist {mbid}", "ended": False} for mbid in "ABCD"],
            "aliases": [{"mbid": "A", "alias": "Alias A"}],
            "tags": [{"mbid": "A", "tag": "rock", "votes": 3, "is_genre": True},
                     {"mbid": "A", "tag": "noise", "votes": 0, "is_genre": False}],
            "links": [{"mbid": "A", "kind": "discogs", "external_id": "1"},
                      {"mbid": "B", "kind": "discogs", "external_id": "2"},
                      {"mbid": "C", "kind": "discogs", "external_id": "2"}],
        },
        "mb_release_group": {
            "release_groups": [
                {"rg_mbid": "rg1", "primary_type": "Album", "secondary_types": [],
                 "first_release_date": "1971"},
                {"rg_mbid": "rg2", "primary_type": "Single", "secondary_types": ["Live"],
                 "first_release_date": None}],
            "credits": [{"rg_mbid": "rg1", "artist_mbid": "A"},
                        {"rg_mbid": "rg2", "artist_mbid": "A"},
                        {"rg_mbid": "rg2", "artist_mbid": "B"}],
            "tags": [{"rg_mbid": "rg1", "tag": "rock", "votes": 5, "is_genre": True},
                     {"rg_mbid": "rg2", "tag": "rock", "votes": 2, "is_genre": True},
                     {"rg_mbid": "rg2", "tag": "pop", "votes": -1, "is_genre": True}],
        },
        "discogs_artist": {"artists": [
            {"discogs_id": 1, "name": "One"}, {"discogs_id": 2, "name": "Two"},
            {"discogs_id": 3, "name": "Three", "mbid_url": "D"},
            {"discogs_id": 4, "name": "Four", "mbid_url": "A"}]},
        "discogs_master": {
            "master_artists": [{"master_id": m, "discogs_id": d}
                               for m, d in ((10, 1), (11, 1), (12, 2), (13, 3), (14, 4))],
            "styles": [{"master_id": 10, "value": "Blues Rock", "kind": "style"},
                       {"master_id": 11, "value": "Blues Rock", "kind": "style"},
                       {"master_id": 12, "value": "Europop", "kind": "style"},
                       {"master_id": 13, "value": "Dub", "kind": "style"},
                       {"master_id": 13, "value": "Reggae", "kind": "genre"},
                       {"master_id": 14, "value": "Noise", "kind": "style"}],
        },
        "wikidata_artist": {
            # Q1 matches A one to one; B has two items and Q4 names two artists.
            "artists": [{"qid": qid, "mbid": mbid} for qid, mbid in
                        (("Q1", "a"), ("Q2", "b"), ("Q3", "b"), ("Q4", "c"), ("Q4", "d"))],
            "claims": [_wd_claim("Q1", "P136", "Q10", 0), _wd_claim("Q1", "P136", "Q11", 1, True),
                       _wd_claim("Q1", "P495", "Q20"), _wd_claim("Q2", "P136", "Q10"),
                       _wd_claim("Q3", "P136", "Q11"), _wd_claim("Q4", "P136", "Q10")],
        },
        "mb_release": {
            "releases": [_release("r1", "rg1", "Official"), _release("r2", "rg2", "Bootleg")],
            "labels": [_mb_label("r1", "L-UA", "United Artists")],
        },
        "mb_label": {"labels": [{"mbid": "L-UA", "name": "United Artists"}],
                     "links": [{"mbid": "L-UA", "discogs_label_id": 100}]},
        "discogs_release": {
            "releases": [{"release_id": 1000, "master_id": 10}],
            "artists": [{"release_id": 1000, "discogs_id": 1}],
            "labels": [_discogs_label(1000, 100, "United Artists")],
            "styles": [{"release_id": 1000, "value": "Soul", "kind": "style"}],
        },
        "wikidata_term": {"terms": [
            {"qid": "Q10", "label": "rock music"}, {"qid": "Q11", "label": "Blues"},
            {"qid": "Q20", "label": "United Kingdom", "iso": "GB"}]},
        "mb_work": {"works": []},
        "mb_event": {"event_performers": []},
        "lb_artist": {"listens": []},
        "lb_recording": {"listens": []},
        "local_library": {
            "artists": [{"local_id": 1, "name": "Local A", "mbid": "A"},
                        {"local_id": 2, "name": "Local Only", "mbid": "LOCAL", "country": "ES",
                         "area": "Spain"}],
            "audio": [
                {"local_id": 1, "mbid": "A", "track_count": 2, "mood_scores_json": "{}",
                 "rhythm_feel": [], "sonic_traits": [], "sonic_peers": [], "mbid_collision": False},
                {"local_id": 2, "mbid": "LOCAL", "track_count": 5, "tempo_profile": "Mid",
                 "mood_scores_json": '{"sad": 0.8}', "rhythm_feel": ["Steady tempo"],
                 "sonic_traits": [], "sonic_peers": ["Local A"], "mbid_collision": False}],
        },
    }


def release_tables() -> dict[str, dict[str, list[dict]]]:
    """Labels of A from both sources, a self-releasing artist and a Various Artists compilation.

    A: United Artists on three release groups with an official release in
    MusicBrainz (r1 and r1b share rg1; rgB is bootleg only) and on two Discogs
    masters, linked through mb_label; Spoon once in MusicBrainz without MBID and on
    two Discogs units (a master and a release without master) under "Spoon (2)" and
    "Spoon". SELF only has "[no label]", no label at all and Discogs' Not On Label.
    """
    various = SPECIAL_MBIDS[0]
    tables = sample_tables()
    mb = tables["mb_artist"]
    mb["artists"] += [{"mbid": "SELF", "name": "Self Releaser", "ended": False},
                      {"mbid": various, "name": "Various Artists", "ended": False}]
    mb["links"] += [{"mbid": "SELF", "kind": "discogs", "external_id": "5"},
                    {"mbid": various, "kind": "discogs", "external_id": "194"}]
    groups = tables["mb_release_group"]
    groups["release_groups"] += [
        {"rg_mbid": rg, "primary_type": "Album", "secondary_types": [], "first_release_date": year}
        for rg, year in (("rg3", "1973"), ("rg4", "1974"), ("rgB", "1995"), ("rgS", "2001"),
                         ("rgV", "1980"))]
    groups["credits"] += [{"rg_mbid": rg, "artist_mbid": artist} for rg, artist in (
        ("rg3", "A"), ("rg4", "A"), ("rgB", "A"), ("rgS", "SELF"), ("rgV", various))]
    releases = tables["mb_release"]
    releases["releases"] += [
        _release(release, rg, status) for release, rg, status in (
            ("r1b", "rg1", "Official"), ("r3", "rg3", "Official"), ("r4", "rg4", "Official"),
            ("rB", "rgB", "Bootleg"), ("rS", "rgS", "Official"), ("rS2", "rgS", "Official"),
            ("rV", "rgV", "Official"))]
    releases["labels"] += [
        _mb_label("r1b", "L-UA", "United Artists"), _mb_label("r3", "L-UA", "United Artists"),
        _mb_label("r4", "L-UA", "United Artists"), _mb_label("r4", NO_LABEL_MBID, "[no label]"),
        _mb_label("r4", None, "Spoon"), _mb_label("rB", "L-UA", "United Artists"),
        _mb_label("rS", NO_LABEL_MBID, "[no label]"), _mb_label("rV", None, "Spoon")]
    tables["mb_label"]["labels"].append({"mbid": NO_LABEL_MBID, "name": "[no label]"})
    discogs = tables["discogs_release"]
    discogs["releases"] += [{"release_id": release, "master_id": master} for release, master in (
        (1001, 10), (1002, 11), (1003, None), (1004, 21), (1010, None), (1011, None),
        (1020, 30))]
    discogs["artists"] += [{"release_id": release, "discogs_id": artist} for release, artist in (
        (1001, 1), (1002, 1), (1003, 1), (1004, 1), (1010, 5), (1011, 5), (1020, 194))]
    discogs["labels"] += [
        _discogs_label(1001, 100, "United Artists"),
        _discogs_label(1002, 100, "United Artists Records"),
        _discogs_label(1003, 200, "Spoon (2)"), _discogs_label(1004, 201, "Spoon"),
        _discogs_label(1010, 300, "Not On Label (Self Releaser Self-released)"),
        _discogs_label(1011, 301, "Not On Label"), _discogs_label(1020, 100, "United Artists")]
    discogs["styles"] += [
        {"release_id": 1010, "value": "Lo-Fi", "kind": "style"},
        {"release_id": 1011, "value": "Lo-Fi", "kind": "style"},
        {"release_id": 1010, "value": "Rock", "kind": "genre"},
        {"release_id": 1020, "value": "Pop", "kind": "style"}]
    return tables


def _with_entity_uids(content):
    """Library artists and tracks always carry an entity UID; fill the ones a test omits."""
    return {table: ([{"entity_uid": f"uid-{row['local_id']}", **row} for row in rows]
                    if table in ("artists", "tracks") else rows)
            for table, rows in content.items()}


def build_root(root, tables):
    for source, content in tables.items():
        if source == extract_local_library.SOURCE:
            content = _with_entity_uids(content)
        write_source(root, source, content)
    return root


@pytest.fixture
def snapshot_root(tmp_path):
    return build_root(tmp_path / "snap", sample_tables())


@pytest.fixture
def release_root(tmp_path):
    return build_root(tmp_path / "releases", release_tables())


@pytest.fixture
def root_without_discogs(tmp_path):
    tables = {k: v for k, v in sample_tables().items() if not k.startswith("discogs")}
    return build_root(tmp_path / "nodiscogs", tables)
