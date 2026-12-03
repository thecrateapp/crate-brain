from __future__ import annotations

import pytest

from src.etl.snapshot import SourceError
from src.merge.evidence import (ReleaseGroup, WikidataClaim, genre_vocabulary, iter_evidence,
                                missing_sources)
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
        ReleaseGroup("Album", (), "1971"), ReleaseGroup("Single", ("Live",), None)]
    assert ev["A"].aliases == ("Alias A",)
    assert ev["C"].release_groups == ()


def test_local_only_mbid_is_included(ev):
    local = ev["LOCAL"]
    assert local.from_local_only and local.local_priority
    assert (local.name, local.country_code) == ("Local Only", "ES")
    assert local.audio.mood_scores == {"sad": 0.8} and local.audio.sonic_peers == ("Local A",)


def test_collision_or_few_tracks_get_no_audio(ev):
    assert ev["A"].audio is None and ev["A"].local_priority and not ev["A"].from_local_only


def test_vocabulary_has_curated_tags_and_discogs_styles(snapshot_root):
    vocabulary = genre_vocabulary(snapshot_root)
    assert {"rock", "pop", "Blues Rock", "Dub"} <= set(vocabulary)
    assert "noise" not in vocabulary and "Reggae" not in vocabulary


def test_placeholder_artists_aggregate_nothing(tmp_path):
    tables = sample_tables()
    tables["mb_artist"]["artists"] += [
        {"mbid": "P", "name": "[dialogue]", "disambiguation": "Special Purpose Artist", "ended": False},
        {"mbid": "Q", "name": "[bracketed band]", "disambiguation": "a band", "ended": False}]
    tables["mb_artist"]["tags"] += [
        {"mbid": mbid, "tag": "rock", "votes": 3, "is_genre": True} for mbid in "PQ"]
    tables["mb_release_group"]["credits"] += [{"rg_mbid": "rg1", "artist_mbid": mbid} for mbid in "PQ"]
    root = build_root(tmp_path / "placeholders", tables)
    found = {e.mbid: e for e in iter_evidence(root, tmp_path / "w.duckdb")}
    assert (found["P"].release_groups, found["P"].mb_tags, found["P"].rg_tags) == ((), {}, {})
    assert found["Q"].release_groups and found["Q"].mb_tags == {"rock": 3}


def test_musicbrainz_vocabulary_comes_before_discogs(snapshot_root):
    vocabulary = genre_vocabulary(snapshot_root)
    assert vocabulary.index("rock") < vocabulary.index("Blues Rock")


def test_wikidata_claims_join_one_to_one_preferred_first(ev):
    assert ev["A"].wikidata == {
        "P136": (WikidataClaim("Blues", None, True), WikidataClaim("rock music", None, False)),
        "P495": (WikidataClaim("United Kingdom", "GB", False),)}
    assert ev["B"].wikidata == ev["C"].wikidata == ev["D"].wikidata == {}


def test_missing_artist_source_fails(tmp_path):
    with pytest.raises(SourceError):
        list(iter_evidence(tmp_path, tmp_path / "w.duckdb"))


def test_missing_discogs_is_reported(root_without_discogs, tmp_path):
    assert missing_sources(root_without_discogs) == ["discogs_artist", "discogs_master"]
    evidence = {e.mbid: e for e in iter_evidence(root_without_discogs, tmp_path / "w.duckdb")}
    assert evidence["A"].discogs_styles == {}
