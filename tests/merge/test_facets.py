from __future__ import annotations

from datetime import date

import pytest

from src.dataset.schema import ArtistProfile, Era
from src.merge.evidence import ArtistEvidence, LocalAudio, ReleaseGroup, WikidataClaim
from src.merge.facets import (build_profile, country_name, era_of, origin_of,
                              principal_decades, score_genres)
from src.merge.taxonomy import Taxonomy

TODAY = date(2026, 12, 3)


def evidence(**overrides) -> ArtistEvidence:
    base = dict(
        mbid="m", name="Artist", artist_type=None, disambiguation=None, country_code=None,
        area_name=None, area_iso=None, begin_area_name=None, begin_area_iso=None, begin_date=None,
        end_date=None, ended=False, aliases=(), mb_tags={}, rg_tags={}, discogs_styles={}, discogs_genres={},
        release_groups=(), audio=None, local_priority=False, from_local_only=False)
    return ArtistEvidence(**{**base, **overrides})


def album(year, *secondary, official=None):
    return ReleaseGroup("Album", tuple(secondary), year, official)


def audio(**overrides):
    base = dict(tempo_profile=None, mood_scores={}, rhythm_feel=(), sonic_traits=(), sonic_peers=())
    return LocalAudio(**{**base, **overrides})


def build(**overrides):
    return build_profile(evidence(**overrides), Taxonomy(), TODAY)


@pytest.mark.parametrize("code,name", [
    ("GB", "United Kingdom"), ("KR", "South Korea"), ("XW", None), ("XE", None), ("ZZ", None),
    (None, None)])
def test_country(code, name):
    assert country_name(code) == name


def test_area_iso_is_used_without_country_code():
    assert country_name(None, "ES") == "Spain"


@pytest.mark.parametrize("code,name", [
    ("SU", "USSR, Union of Soviet Socialist Republics"), ("XK", "Kosovo"), ("XW", None)])
def test_historic_and_special_codes(code, name):
    assert country_name(code) == name


@pytest.mark.parametrize("code,name", [
    ("XC", "Czechoslovakia"), ("XG", "East Germany"), ("CS", "Serbia and Montenegro"),
    ("YU", "Yugoslavia, (Socialist) Federal Republic of")])
def test_codes_musicbrainz_uses_for_former_countries(code, name):
    assert country_name(code) == name


@pytest.mark.parametrize("code,name", [("SK", "Slovakia"), ("GE", "Georgia"), ("AI", "Anguilla")])
def test_reassigned_codes_keep_their_current_country(code, name):
    assert country_name(code) == name


def test_area_with_iso_code_is_not_a_city():
    assert origin_of(evidence(country_code="RU", begin_area_name="Russia",
                              begin_area_iso="RU")).city is None


@pytest.mark.parametrize("area", ["England", "united kingdom"])
def test_country_is_not_a_city(area):
    assert origin_of(evidence(country_code="GB", begin_area_name=area)).city is None


def test_city_kept():
    assert origin_of(evidence(country_code="GB", begin_area_name="London")).city == "London"


def test_person_birth_is_not_career():
    ev = evidence(artist_type="Person", begin_date="1937-08-08", release_groups=(album("1968"),))
    assert era_of(ev, TODAY).active_decades == ["1960s"]


def test_posthumous_releases_are_ignored():
    ev = evidence(artist_type="Person", begin_date="1770", end_date="1827", ended=True,
                  release_groups=(album("1995"), album("2004")))
    assert era_of(ev, TODAY) == Era(active_decades=[], peak_era=None)


def test_compilations_and_future_years_are_ignored():
    ev = evidence(release_groups=(album("1990", "Compilation"), album("2090")))
    assert era_of(ev, TODAY).active_decades == []


def test_group_includes_formation_decade():
    ev = evidence(artist_type="Group", begin_date="1969", release_groups=(album("1971"),))
    assert era_of(ev, TODAY).active_decades == ["1960s", "1970s"]


def test_peak_needs_three_albums():
    two = evidence(release_groups=(album("1971"), album("1972")))
    three = evidence(release_groups=(album("1971"), album("1972"), album("1973")))
    assert (era_of(two, TODAY).peak_era, era_of(three, TODAY).peak_era) == (None, "1970s")


def albums_of(**years):
    """``albums_of(_1990=8)``: eight studio albums released in 1990."""
    return tuple(album(year.lstrip("_")) for year, count in years.items() for _ in range(count))


@pytest.mark.parametrize("groups,decades", [
    (albums_of(_1990=8, _2000=2), ["1990s", "2000s"]),
    (albums_of(_1990=18, _2000=2), ["1990s"]),
    (albums_of(_1990=17, _2000=3), ["1990s", "2000s"]),
    (albums_of(_1960=1, _1970=1, _1980=1, _1990=1, _2000=1, _2010=1),
     ["1960s", "1970s", "1980s", "1990s"]),
    (albums_of(_1960=2, _1970=2, _1980=2, _1990=3, _2000=3),
     ["1960s", "1970s", "1990s", "2000s"]),
    ((ReleaseGroup("Single", (), "1990", True),), []),
    ((album("1990", "Live"),), []),
    ((ReleaseGroup("EP", (), "1980", None),), ["1980s"]),
    ((), []),
])
def test_principal_decades(groups, decades):
    assert principal_decades(evidence(release_groups=groups), TODAY) == decades


def test_principal_decades_ignore_unofficial_and_posthumous_releases():
    groups = (*albums_of(_1990=4), album("1985", official=False), album("2005"))
    ev = evidence(release_groups=groups, ended=True, end_date="1999")
    assert principal_decades(ev, TODAY) == ["1990s"]


def test_weighted_scores():
    sources = {"mb_artist": {"rock": 3, "pop": 1}, "discogs": {"rock": 1}}
    assert score_genres(sources, Taxonomy()) == [
        ("rock", pytest.approx((1.0 * 0.75 + 0.8 * 1.0) / 1.8)),
        ("pop", pytest.approx(0.25 / 1.8))]


def test_genres_apply_threshold_and_report_sources():
    profile, facets = build(mb_tags={"rock": 3, "pop": 1}, discogs_styles={"Rock": 1})
    assert profile.genres == ["rock"]
    assert facets["genres"] == {"sources": ["musicbrainz_artist", "discogs"], "confidence": "high"}


def test_flat_votes_keep_top_genre_as_low():
    tags = ["ambient", "blues", "disco", "dub", "emo", "funk", "house", "jazz", "soul", "techno"]
    profile, facets = build(mb_tags={tag: 1 for tag in tags})
    assert profile.genres == ["ambient"] and facets["genres"]["confidence"] == "low"


def test_max_five_genres():
    tags = ["ambient", "blues", "disco", "dub", "emo", "funk"]
    profile, _ = build(mb_tags={tag: 1 for tag in tags})
    assert len(profile.genres) == 5


def test_discogs_genres_only_without_styles():
    assert build(discogs_genres={"Rock": 2})[0].genres == ["rock"]
    assert build(discogs_styles={"Dub": 1}, discogs_genres={"Rock": 9})[0].genres == ["dub"]


def test_local_mood_threshold():
    profile, facets = build(audio=audio(mood_scores={"sad": 0.7, "happy": 0.49, "acoustic": 0.9}),
                            mb_tags={"relaxed": 2})
    assert profile.mood == ["melancholic"] and facets["mood"]["confidence"] == "high"


def test_tag_mood_when_audio_has_none():
    profile, facets = build(audio=audio(mood_scores={"sad": 0.1}), mb_tags={"relaxed": 2})
    assert profile.mood == ["relaxed"] and facets["mood"]["confidence"] == "low"


def test_stray_votes_do_not_make_a_mood_or_trait():
    profile, facets = build(mb_tags={"rock": 100}, rg_tags={"acoustic": 2, "relaxed": 2})
    assert profile.sonic_traits == [] and profile.mood == []
    assert "sonic_traits" not in facets and "mood" not in facets


def test_only_vote_for_an_artist_still_counts():
    assert build(mb_tags={"acoustic": 1})[0].sonic_traits == ["acoustic"]


def test_tag_traits_are_capped():
    tags = ["acoustic", "distorted", "instrumental", "lo-fi", "minimalist", "orchestral"]
    assert len(build(mb_tags={tag: 1 for tag in tags})[0].sonic_traits) == 5


def test_trait_confidence_reflects_its_weakest_source():
    pure = build(audio=audio(sonic_traits=("Danceable",)))[1]["sonic_traits"]
    mixed = build(audio=audio(sonic_traits=("Danceable",)), mb_tags={"lo-fi": 3})[1]["sonic_traits"]
    assert (pure["confidence"], mixed["confidence"]) == ("high", "medium")


def test_peak_era_carries_its_own_low_confidence():
    _, facets = build(release_groups=(album("1971"), album("1972"), album("1973")))
    assert facets["era"]["confidence"] == "high"
    assert facets["era.peak"] == {"sources": ["musicbrainz_release_group"], "confidence": "low"}


def wikidata(prop, *labels, iso=None, preferred_first=False):
    return {prop: tuple(WikidataClaim(label, iso, preferred_first and n == 0)
                        for n, label in enumerate(labels))}


def test_wikidata_genres_weigh_less_than_musicbrainz():
    sources = {"mb_artist": {"pop": 1}, "wikidata": {"rock music": 1}}
    assert score_genres(sources, Taxonomy()) == [
        ("pop", pytest.approx(1.0 / 1.6)), ("rock", pytest.approx(0.6 / 1.6))]


def test_wikidata_alone_gives_genres():
    profile, facets = build(wikidata=wikidata("P136", "rock music"))
    assert profile.genres == ["rock"] and facets["genres"]["sources"] == ["wikidata"]


def origin_claims(*pairs):
    """P495 claims, in the order Wikidata evidence delivers them."""
    return {"P495": tuple(WikidataClaim(label, iso, False) for label, iso in pairs)}


YUGOSLAVIA, SLOVENIA = ("SFR Yugoslavia", "YU"), ("Slovenia", "SI")


@pytest.mark.parametrize("claims", [(YUGOSLAVIA, SLOVENIA), (SLOVENIA, YUGOSLAVIA)])
def test_current_country_wins_over_a_former_one_in_wikidata(claims):
    assert build(wikidata=origin_claims(*claims))[0].origin.country == "Slovenia"


@pytest.mark.parametrize("former", [("Soviet Union", "SU"), ("Czechoslovakia", "XC")])
def test_kosovo_counts_as_a_current_country_in_wikidata(former):
    assert build(wikidata=origin_claims(former, ("Kosovo", "XK")))[0].origin.country == "Kosovo"


def test_former_country_is_used_when_wikidata_names_no_current_one():
    claims = origin_claims(("Nowhere", None), ("Soviet Union", "SU"), YUGOSLAVIA)
    profile, facets = build(wikidata=claims)
    assert profile.origin.country == "USSR, Union of Soviet Socialist Republics"
    assert facets["origin.country"] == {"sources": ["wikidata"], "confidence": "medium"}


def test_country_falls_back_to_wikidata():
    claims = wikidata("P495", "United Kingdom", iso="GB")
    profile, facets = build(wikidata=claims)
    assert profile.origin.country == "United Kingdom"
    assert facets["origin.country"] == {"sources": ["wikidata"], "confidence": "medium"}
    profile, facets = build(country_code="ES", wikidata=claims)
    assert profile.origin.country == "Spain" and facets["origin.country"]["confidence"] == "high"


def test_language_takes_the_first_claim_and_is_always_doubtful():
    # P1412 is the language a person speaks or writes, not necessarily the one sung.
    one = build(wikidata=wikidata("P1412", "English"))
    two = build(wikidata=wikidata("P1412", "Spanish", "English", preferred_first=True))
    assert (one[0].language, two[0].language) == ("English", "Spanish")
    assert one[1]["language"] == two[1]["language"] == {"sources": ["wikidata"], "confidence": "low"}


def test_wikidata_labels_are_provisional_and_capped():
    profile, facets = build(wikidata=wikidata("P264", "[no label]", "A", "B", "A", "C", "D", "E", "F"))
    assert profile.labels == ["A", "B", "C", "D", "E"]
    assert facets["labels"] == {"sources": ["wikidata"], "confidence": "low"}


def test_wikidata_movement_joins_tag_scenes():
    profile, facets = build(mb_tags={"madchester": 2}, wikidata=wikidata("P135", "Riot Grrrl"))
    assert profile.scene == ["madchester", "riot grrrl"]
    assert facets["scene"]["sources"] == ["musicbrainz_artist", "wikidata"]


def test_wikidata_scene_uses_the_taxonomy_name():
    profile, facets = build(wikidata=wikidata("P135", "Motown sound", "Motown"))
    assert profile.scene == ["motown"]
    assert facets["scene"] == {"sources": ["wikidata"], "confidence": "medium"}


def test_wikidata_movements_that_are_not_scenes_give_nothing():
    claims = wikidata("P135", "baroque music", "romanticism", "atheism")
    profile, facets = build(wikidata=claims)
    assert profile.scene == [] and "scene" not in facets
    profile, facets = build(mb_tags={"madchester": 2}, wikidata=claims)
    assert profile.scene == ["madchester"]
    assert facets["scene"]["sources"] == ["musicbrainz_artist"]


@pytest.mark.parametrize("label,genres", [
    ("abstract art", []), ("abstract music theory", []), ("music", []),
    ("abstract", ["abstract"]), ("Abstract music", ["abstract"]),
    ("alternative rock music", ["alternative rock"]), ("intelligent dance music", ["idm"]),
    ("rock & roll", ["rock and roll"]), ("rock and roll music", ["rock and roll"])])
def test_wikidata_genre_needs_the_whole_label_to_be_a_known_term(label, genres):
    taxonomy = Taxonomy(("abstract", "rock and roll"))
    profile, facets = build_profile(evidence(wikidata=wikidata("P136", label)), taxonomy, TODAY)
    assert profile.genres == genres and ("genres" in facets) == bool(genres)


def test_library_genres_weigh_like_wikidata():
    sources = {"mb_artist": {"pop": 1}, "local_library": {"rock": 1}}
    assert score_genres(sources, Taxonomy())[1] == ("rock", pytest.approx(0.6 / 1.6))


def test_library_genres_alone_give_genres():
    profile, facets = build(local_genres={"Post-Punk": 3})
    assert profile.genres == ["post punk"]
    assert facets["genres"] == {"sources": ["local_library"], "confidence": "medium"}


def test_name_match_marks_what_came_from_the_library_as_doubtful():
    _, facets = build(name_match=True, country_code="GB", local_genres={"emo": 1},
                      mb_tags={"rock": 1}, audio=audio(tempo_profile="Fast"))
    assert facets["rhythm"] == {"sources": ["local_audio", "name_match"], "confidence": "low"}
    assert facets["genres"]["confidence"] == "low" and "name_match" in facets["genres"]["sources"]
    assert facets["origin.country"] == {"sources": ["musicbrainz"], "confidence": "high"}


def test_local_only_country_source():
    _, facets = build(country_code="ES", from_local_only=True)
    assert facets["origin.country"] == {"sources": ["local_library"], "confidence": "medium"}


def test_no_evidence_gives_empty_profile():
    profile, facets = build_profile(evidence(), Taxonomy(), TODAY)
    assert profile.genres == [] and profile.labels == [] and profile.language is None
    assert facets == {}


def non_empty_facet_keys(profile: ArtistProfile) -> set[str]:
    values = {
        "origin.country": profile.origin.country, "origin.city": profile.origin.city,
        "era": profile.era.active_decades, "era.peak": profile.era.peak_era,
        "genres": profile.genres, "scene": profile.scene, "labels": profile.labels,
        "language": profile.language,
        "mood": profile.mood, "rhythm": profile.rhythm.tempo_profile or profile.rhythm.feel,
        "sonic_traits": profile.sonic_traits, "sonic_peers": profile.sonic_peers}
    return {key for key, value in values.items() if value}


def test_every_non_empty_facet_has_source():
    profile, facets = build(
        artist_type="Group", country_code="GB", begin_area_name="Manchester", begin_date="1980",
        mb_tags={"madchester": 3, "rock": 2, "dark": 1, "lo-fi": 1},
        release_groups=(album("1989"),),
        audio=audio(tempo_profile="Fast", mood_scores={"party": 0.9}, rhythm_feel=("Steady tempo",),
                    sonic_traits=("Danceable",), sonic_peers=tuple("abcdefg")))
    assert set(facets) == non_empty_facet_keys(profile) == {
        "origin.country", "origin.city", "era", "genres", "scene", "mood", "rhythm",
        "sonic_traits", "sonic_peers"}
    assert profile.sonic_traits == ["Danceable", "lo-fi"] and len(profile.sonic_peers) == 5
    assert profile.scene == ["madchester"]
