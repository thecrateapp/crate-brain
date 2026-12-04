from __future__ import annotations

import json

import pytest

from src.etl.snapshot import SourceError
from src.merge.evidence import (SPECIAL_MBIDS, ReleaseGroup, WikidataClaim, genre_vocabulary,
                                iter_evidence, missing_sources)
from tests.merge.conftest import build_root, sample_tables


@pytest.fixture
def ev(snapshot_root, tmp_path):
    return {e.mbid: e for e in iter_evidence(snapshot_root, tmp_path / "w.duckdb", batch_size=2)}


def test_every_artist_appears_once(ev):
    assert sorted(ev) == ["A", "B", "C", "D", "LOCAL"]


def test_discogs_styles_join_through_musicbrainz_link(ev):
    assert ev["A"].discogs_styles == {"Blues Rock": 2}


def test_shared_discogs_link_contributes_nothing(ev):
    assert ev["B"].discogs_styles == ev["C"].discogs_styles == {}


def test_reverse_url_used_only_without_forward_link(ev):
    assert ev["D"].discogs_styles == {"Dub": 1}
    assert ev["D"].discogs_genres == {"Reggae": 1}


def test_release_group_votes_are_summed_and_positive(ev):
    assert ev["A"].rg_tags == {"rock": 7}
    assert ev["A"].mb_tags == {"rock": 3}


def test_release_groups_and_aliases(ev):
    assert sorted(ev["A"].release_groups, key=lambda g: g.primary_type) == [
        ReleaseGroup("Album", (), "1971", True), ReleaseGroup("Single", ("Live",), None, False)]
    assert ev["A"].aliases == ("Alias A",)
    assert ev["C"].release_groups == ()


def test_local_only_mbid_is_included(ev):
    local = ev["LOCAL"]
    assert local.from_local_only and local.local_priority
    assert (local.name, local.country_code) == ("Local Only", "ES")
    assert local.audio.mood_scores == {"sad": 0.8} and local.audio.sonic_peers == ("Local A",)


def test_collision_or_few_tracks_get_no_audio(ev):
    assert ev["A"].audio is None and ev["A"].local_priority and not ev["A"].from_local_only


def test_begin_area_iso_reaches_the_evidence(tmp_path):
    tables = sample_tables()
    tables["mb_artist"]["artists"][0].update(begin_area_name="Russia", begin_area_iso="RU")
    root = build_root(tmp_path / "areas", tables)
    found = {e.mbid: e for e in iter_evidence(root, tmp_path / "w.duckdb")}
    assert (found["A"].begin_area_name, found["A"].begin_area_iso) == ("Russia", "RU")
    assert found["B"].begin_area_iso is None and found["LOCAL"].begin_area_iso is None


def test_vocabulary_has_curated_tags_and_discogs_styles(snapshot_root):
    vocabulary = genre_vocabulary(snapshot_root)
    assert {"rock", "pop", "Blues Rock", "Dub"} <= set(vocabulary)
    assert "noise" not in vocabulary and "Reggae" not in vocabulary


def test_placeholder_artists_aggregate_nothing(tmp_path):
    various = SPECIAL_MBIDS[0]
    tables = sample_tables()
    tables["mb_artist"]["artists"] += [
        {"mbid": various, "name": "Various Artists", "ended": False},
        {"mbid": "P", "name": "[dialogue]", "disambiguation": "Special Purpose Artist", "ended": False},
        {"mbid": "Q", "name": "[bracketed band]", "disambiguation": "a band", "ended": False}]
    tables["mb_artist"]["aliases"].append({"mbid": "P", "alias": "Chatter"})
    tables["mb_artist"]["tags"] += [
        {"mbid": mbid, "tag": "rock", "votes": 3, "is_genre": True} for mbid in "PQ"]
    tables["mb_release_group"]["credits"] += [{"rg_mbid": "rg1", "artist_mbid": mbid} for mbid in "PQ"]
    local = tables["local_library"]
    # A row carrying a placeholder MBID, two rows whose names only a placeholder
    # carries (as name and as alias), and an artist with placeholders as neighbours.
    local["artists"] += [{"local_id": 3, "name": "Compilations", "mbid": various},
                         {"local_id": 4, "name": "Dialogue"},
                         {"local_id": 5, "name": "Chatter"},
                         {"local_id": 6, "name": "Listener", "mbid": "L"}]
    peers = ["Various Artists", "Dialogue", "compilations", "[dialogue]", "Local A",
             "[bracketed band]"]
    local["audio"] += [{"local_id": n, "track_count": 5, "tempo_profile": "Fast",
                        "mood_scores_json": "{}", "rhythm_feel": [], "sonic_traits": [],
                        "sonic_peers": peers if n == 6 else [], "mbid_collision": False}
                       for n in (3, 4, 5, 6)]
    local["genres"] = [{"local_id": n, "tag": "emo", "votes": 2} for n in (3, 4, 5)]
    root = build_root(tmp_path / "placeholders", tables)
    found = {e.mbid: e for e in iter_evidence(root, tmp_path / "w.duckdb")}
    assert (found["P"].release_groups, found["P"].mb_tags, found["P"].rg_tags) == ((), {}, {})
    assert found["Q"].release_groups and found["Q"].mb_tags == {"rock": 3}
    assert found["P"].release_labels == ()
    assert found["Q"].release_labels == (("United Artists", 1, 0),)
    for mbid in (various, "P"):
        assert (found[mbid].audio, found[mbid].local_genres, found[mbid].name_match) == (None, {}, False)
    for key in ("local:uid-4", "local:uid-5"):
        assert found[key].audio.tempo_profile == "Fast" and found[key].local_genres == {"emo": 2}
    assert found["L"].audio.sonic_peers == ("Dialogue", "Local A", "[bracketed band]")


def test_musicbrainz_vocabulary_comes_before_discogs(snapshot_root):
    vocabulary = genre_vocabulary(snapshot_root)
    assert vocabulary.index("rock") < vocabulary.index("Blues Rock")


def test_wikidata_claims_join_one_to_one_preferred_first(ev):
    assert ev["A"].wikidata == {
        "P136": (WikidataClaim("Blues", None, True), WikidataClaim("rock music", None, False)),
        "P495": (WikidataClaim("United Kingdom", "GB", False),)}
    assert ev["B"].wikidata == ev["C"].wikidata == ev["D"].wikidata == {}


def library_tables():
    """Local artists without an MBID: one unique name, one unknown, one shared, one taken."""
    tables = sample_tables()
    tables["mb_artist"]["artists"].append(
        {"mbid": "E", "name": "Artist E", "country": "GB", "ended": False})
    tables["mb_artist"]["aliases"] += [{"mbid": m, "alias": "Shared"} for m in "BC"]
    local = tables["local_library"]
    local["artists"] += [{"local_id": n, "name": name, "country": country} for n, name, country in (
        (3, "artist d", None), (4, "Nobody Knows", "ES"), (5, "Shared", None),
        (6, "Artist A", None), (7, "Artist E", "ES"))]
    local["audio"] += [{"local_id": n, "track_count": 5, "mood_scores_json": "{}",
                        "tempo_profile": "Fast", "rhythm_feel": [], "sonic_traits": [],
                        "sonic_peers": [], "mbid_collision": False} for n in (3, 4)]
    local["genres"] = [{"local_id": 1, "tag": "grunge", "votes": 1},
                       {"local_id": 3, "tag": "emo", "votes": 2},
                       {"local_id": 4, "tag": "screamo", "votes": 1}]
    return tables


@pytest.fixture
def library(tmp_path):
    root = build_root(tmp_path / "library", library_tables())
    return {e.mbid: e for e in iter_evidence(root, tmp_path / "w.duckdb")}


def test_unique_name_attaches_local_data_to_the_musicbrainz_artist(library):
    matched = library["D"]
    assert matched.name_match and matched.local_priority and not matched.from_local_only
    assert matched.audio.tempo_profile == "Fast" and matched.local_genres == {"emo": 2}
    assert "local:uid-3" not in library


def test_unknown_shared_taken_or_conflicting_names_get_their_own_id(library):
    assert {"local:uid-4", "local:uid-5", "local:uid-6", "local:uid-7"} <= set(library)
    own = library["local:uid-4"]
    assert own.from_local_only and own.local_priority and not own.name_match
    assert (own.name, own.country_code, own.local_genres) == ("Nobody Knows", "ES", {"screamo": 1})
    assert own.audio.tempo_profile == "Fast"
    assert not any(library[m].name_match for m in "ABCE")


def test_artists_matched_by_mbid_get_local_genres(library):
    assert library["A"].local_genres == {"grunge": 1} and not library["A"].name_match


def test_local_snapshot_without_a_genres_table_still_reads(tmp_path):
    root = build_root(tmp_path / "old", sample_tables())
    manifest = root / "local_library" / "manifest.json"
    data = json.loads(manifest.read_text())
    del data["parts"]["genres"]
    manifest.write_text(json.dumps(data))
    assert all(e.local_genres == {} for e in iter_evidence(root, tmp_path / "w.duckdb"))


def test_missing_artist_source_fails(tmp_path):
    with pytest.raises(SourceError):
        list(iter_evidence(tmp_path, tmp_path / "w.duckdb"))


def test_missing_discogs_is_reported(root_without_discogs, tmp_path):
    assert missing_sources(root_without_discogs) == [
        "discogs_artist", "discogs_master", "discogs_release"]
    evidence = {e.mbid: e for e in iter_evidence(root_without_discogs, tmp_path / "w.duckdb")}
    assert evidence["A"].discogs_styles == {}
