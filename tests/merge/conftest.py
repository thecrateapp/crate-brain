"""Tiny source snapshots covering the identity rules."""
from __future__ import annotations

import pytest

from src.etl import (extract_discogs_artists, extract_discogs_masters, extract_local_library,
                     extract_mb_artists, extract_mb_release_groups, extract_wikidata)
from src.etl.snapshot import SnapshotWriter

SOURCES = {module.SOURCE: module.SCHEMAS for module in (
    extract_mb_artists, extract_mb_release_groups, extract_discogs_artists,
    extract_discogs_masters, extract_local_library)}
SOURCES[extract_wikidata.ARTIST_SOURCE] = extract_wikidata.ARTIST_SCHEMAS
SOURCES[extract_wikidata.TERM_SOURCE] = extract_wikidata.TERM_SCHEMAS


def _wd_claim(qid, prop, target, ordinal=0, preferred=False):
    return {"qid": qid, "property": prop, "target": target, "ordinal": ordinal,
            "preferred": preferred}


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
        "wikidata_term": {"terms": [
            {"qid": "Q10", "label": "rock music"}, {"qid": "Q11", "label": "Blues"},
            {"qid": "Q20", "label": "United Kingdom", "iso": "GB"}]},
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


def build_root(root, tables):
    for source, content in tables.items():
        write_source(root, source, content)
    return root


@pytest.fixture
def snapshot_root(tmp_path):
    return build_root(tmp_path / "snap", sample_tables())


@pytest.fixture
def root_without_discogs(tmp_path):
    tables = {k: v for k, v in sample_tables().items() if not k.startswith("discogs")}
    return build_root(tmp_path / "nodiscogs", tables)
