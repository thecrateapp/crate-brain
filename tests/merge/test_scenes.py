from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from src.merge.evidence import ArtistEvidence, ReleaseGroup, WikidataClaim
from src.merge.facets import build_profile, debut_of
from src.merge.scenes import Place, SceneDefinition, load, matching
from src.merge.taxonomy import Taxonomy

TODAY = date(2026, 12, 3)


def scene(name, places, genres, first_year, last_year=None, aliases=(), reviewed=True):
    return SceneDefinition(name=name, aliases=tuple(aliases), places=tuple(places),
                           genres=tuple(genres), first_year=first_year, last_year=last_year,
                           reviewed=reviewed)


DEFS = (
    scene("gothenburg melodic death metal", [Place("Sweden", "Gothenburg")],
          ["melodic death metal"], 1990, 2000, aliases=["gothenburg metal"]),
    scene("madchester", [Place("United Kingdom", "Manchester")], ["indie rock"], 1986, 1992),
    scene("seattle grunge", [Place("United States", "Seattle")], ["grunge"], 1986, 1997),
    scene("krautrock scene", [Place("Germany")], ["krautrock"], 1968, 1979),
    scene("berlin techno", [Place("Germany", "Berlin")], ["techno"], 1989),
    scene("los angeles punk", [Place("United States", "Los Angeles")], ["punk rock"], 1977, 1985),
    scene("group sounds", [Place("Japan")], ["group sounds"], 1966, 1969, aliases=["dark"]),
)
UNREVIEWED = tuple(replace(definition, reviewed=False) for definition in DEFS)
TAXONOMY = Taxonomy(("melodic death metal", "krautrock", "group sounds"), scenes=DEFS)


def evidence(**overrides) -> ArtistEvidence:
    base = dict(
        mbid="m", name="Artist", artist_type=None, disambiguation=None, country_code=None,
        area_name=None, area_iso=None, begin_area_name=None, begin_area_iso=None, begin_date=None,
        end_date=None, ended=False, aliases=(), mb_tags={}, rg_tags={}, discogs_styles={},
        discogs_genres={}, release_groups=(), audio=None, local_priority=False,
        from_local_only=False)
    return ArtistEvidence(**{**base, **overrides})


def build(*, city=None, tags=(), first_album=None, taxonomy=TAXONOMY, **overrides):
    groups = (ReleaseGroup("Album", (), first_album, None),) if first_album else ()
    ev = evidence(begin_area_name=city, mb_tags={tag: 1 for tag in tags},
                  release_groups=groups, **overrides)
    return build_profile(ev, taxonomy, TODAY)


def test_group_in_place_genre_and_years_gets_scene():
    profile, facets = build(artist_type="Group", city="Gothenburg", country_code="SE",
                            tags=("melodic death metal",), first_album="1995")
    assert profile.scene == ["gothenburg melodic death metal"]
    assert facets["scene"] == {"sources": ["scene_rule"], "confidence": "medium"}


def test_same_city_in_another_country_gets_nothing():
    assert matching(DEFS, city="Manchester", country="United States", genres=["indie rock"],
                    decades=["1980s"]) == []


def test_band_active_only_after_the_scene_gets_nothing():
    assert matching(DEFS, city="Seattle", country="United States", genres=["grunge"],
                    decades=["2010s"]) == []


def test_unreviewed_definition_is_ignored():
    assert matching(UNREVIEWED, city="Seattle", country="United States", genres=["grunge"],
                    decades=["1990s"]) == []


@pytest.mark.parametrize("artist_type", ["Person", None, "Orchestra", "Other"])
def test_only_groups_get_scenes_by_rule(artist_type):
    profile, facets = build(artist_type=artist_type, city="Seattle", country_code="US",
                            tags=("grunge",), first_album="1992")
    assert profile.scene == [] and "scene" not in facets


def test_group_formed_after_the_scene_gets_nothing():
    # Active in the 1980s (formed 1989), but the scene ended in 1985.
    profile, _ = build(artist_type="Group", city="Los Angeles", country_code="US",
                       tags=("punk rock",), begin_date="1989", first_album="1991")
    assert profile.scene == []


def test_group_formed_within_the_scene_gets_it():
    profile, _ = build(artist_type="Group", city="Los Angeles", country_code="US",
                       tags=("punk rock",), begin_date="1979", first_album="1991")
    assert profile.scene == ["los angeles punk"]


def test_debut_after_the_last_year_gets_nothing():
    assert matching(DEFS, city="Seattle", country="United States", genres=["grunge"],
                    decades=["1990s"], debut=1998) == []
    assert matching(DEFS, city="Seattle", country="United States", genres=["grunge"],
                    decades=["1990s"], debut=1997) == ["seattle grunge"]


def test_debut_does_not_limit_an_open_scene():
    assert matching(DEFS, city="Berlin", country="Germany", genres=["techno"],
                    decades=["2020s"], debut=2021) == ["berlin techno"]


def test_debut_is_the_earliest_of_formation_and_first_counted_release():
    groups = (ReleaseGroup("Album", (), "1982", True), ReleaseGroup("Album", ("Live",), "1975", True),
              ReleaseGroup("Album", (), "1979", False))
    assert debut_of(evidence(artist_type="Group", begin_date="1984", release_groups=groups),
                    TODAY) == 1982
    assert debut_of(evidence(artist_type="Group", begin_date="1980-05", release_groups=groups),
                    TODAY) == 1980
    # A person's begin date is a birth date.
    assert debut_of(evidence(artist_type="Person", begin_date="1950", release_groups=groups),
                    TODAY) == 1982
    assert debut_of(evidence(artist_type="Group"), TODAY) is None


def test_definitions_file_is_consistent():
    names = [d.name for d in load()]
    assert len(names) == len(set(names)) and 100 <= len(names) <= 150
    assert all(d.places and d.genres and (d.last_year is None or d.first_year <= d.last_year)
               for d in load())


def test_rule_needs_a_shared_genre():
    assert matching(DEFS, city="Seattle", country="United States", genres=["pop"],
                    decades=["1990s"]) == []


def test_place_without_city_takes_the_whole_country():
    assert matching(DEFS, city=None, country="Germany", genres=["krautrock"],
                    decades=["1970s"]) == ["krautrock scene"]


def test_scene_without_last_year_stays_open():
    assert matching(DEFS, city="Berlin", country="Germany", genres=["techno"],
                    decades=["2020s"]) == ["berlin techno"]


def test_decade_overlapping_the_first_year_counts():
    assert matching(DEFS, city="Seattle", country="United States", genres=["grunge"],
                    decades=["1980s"]) == ["seattle grunge"]


def test_city_and_genre_compare_without_case():
    assert matching(DEFS, city="seattle", country="united states", genres=["Grunge"],
                    decades=["1990s"]) == ["seattle grunge"]


def test_reviewed_alias_is_a_tag_scene():
    assert TAXONOMY.analyze("Gothenburg metal").scenes == ["gothenburg melodic death metal"]


def test_unreviewed_names_are_not_recognised():
    taxonomy = Taxonomy(scenes=UNREVIEWED)
    assert taxonomy.analyze("gothenburg metal").scenes == []
    assert taxonomy.scene_definitions == ()


def test_built_in_scene_names_are_still_recognised():
    assert Taxonomy(scenes=()).analyze("madchester").scenes == ["madchester"]


def test_reviewed_term_that_is_a_genre_stays_a_genre_and_gives_no_tag_scene():
    taxonomy = Taxonomy(("gothenburg metal",), scenes=DEFS)
    analysis = taxonomy.analyze("gothenburg metal")
    assert [match.name for match in analysis.genres] == ["gothenburg metal"]
    assert analysis.scenes == []
    assert [match.name for match in TAXONOMY.analyze("group sounds").genres] == ["group sounds"]
    assert TAXONOMY.analyze("group sounds").scenes == []


def test_reviewed_term_that_is_a_mood_stays_a_mood():
    analysis = TAXONOMY.analyze("dark")
    assert (analysis.moods, analysis.scenes) == (["dark"], [])


def test_scene_named_like_a_genre_comes_only_from_the_rule():
    tagged, _ = build(artist_type="Group", city="Tokyo", country_code="US",
                      tags=("group sounds",), first_album="1967")
    assert tagged.genres == ["group sounds"] and tagged.scene == []
    claims = {"P135": (WikidataClaim("group sounds", None, False),)}
    movement, _ = build(wikidata=claims)
    assert movement.scene == []
    ruled, facets = build(artist_type="Group", city="Tokyo", country_code="JP",
                          tags=("group sounds",), first_album="1967")
    assert ruled.genres == ["group sounds"] and ruled.scene == ["group sounds"]
    assert facets["scene"] == {"sources": ["scene_rule"], "confidence": "medium"}


def test_wikidata_movement_named_by_an_alias_is_a_scene():
    claims = {"P135": (WikidataClaim("gothenburg metal", None, False),)}
    profile, facets = build(wikidata=claims)
    assert profile.scene == ["gothenburg melodic death metal"]
    assert facets["scene"] == {"sources": ["wikidata"], "confidence": "medium"}


def test_person_with_a_tag_scene_gets_no_rule_scene():
    profile, facets = build(artist_type="Person", city="Seattle", country_code="US",
                            tags=("grunge", "riot grrrl"), first_album="1992")
    assert profile.scene == ["riot grrrl"]
    assert facets["scene"] == {"sources": ["musicbrainz_artist"], "confidence": "medium"}


def test_group_adds_rule_scenes_after_tag_scenes():
    profile, facets = build(artist_type="Group", city="Seattle", country_code="US",
                            tags=("grunge", "riot grrrl"), first_album="1992")
    assert profile.scene == ["riot grrrl", "seattle grunge"]
    assert facets["scene"] == {"sources": ["musicbrainz_artist", "scene_rule"],
                               "confidence": "medium"}


def test_rule_scene_already_named_by_a_tag_is_not_repeated():
    profile, facets = build(artist_type="Group", city="Seattle", country_code="US",
                            tags=("grunge", "seattle grunge"), first_album="1992")
    assert profile.scene == ["seattle grunge"]
    assert facets["scene"]["sources"] == ["musicbrainz_artist"]


def test_name_match_makes_a_rule_scene_doubtful():
    _, facets = build(artist_type="Group", city="Seattle", country_code="US", tags=("grunge",),
                      first_album="1992", name_match=True)
    assert facets["scene"] == {"sources": ["scene_rule", "name_match"], "confidence": "low"}


def test_at_most_five_scenes_and_tag_scenes_first():
    many = tuple(scene(f"seattle scene {n}", [Place("United States", "Seattle")], ["grunge"], 1990)
                 for n in range(6))
    taxonomy = Taxonomy(scenes=many)
    profile, _ = build(artist_type="Group", city="Seattle", country_code="US",
                       tags=("grunge", "motown", "madchester"), first_album="1992",
                       taxonomy=taxonomy)
    assert profile.scene == ["madchester", "motown", "seattle scene 0", "seattle scene 1",
                             "seattle scene 2"]


def test_shipped_taxonomy_loads_the_definitions_file():
    assert Taxonomy().scene_definitions == tuple(d for d in load() if d.reviewed)


def write(tmp_path, body):
    path = tmp_path / "scenes.toml"
    path.write_text(body, encoding="utf-8")
    return path


ENTRY = """
[[scene]]
name = "{name}"
aliases = {aliases}
places = [{{ country = "Sweden", city = "Gothenburg" }}]
genres = {genres}
first_year = {first}
{extra}
reviewed = false
"""


def entry(name="gothenburg melodic death metal", aliases="[]", genres='["melodic death metal"]',
          first=1990, extra="last_year = 2000"):
    return ENTRY.format(name=name, aliases=aliases, genres=genres, first=first, extra=extra)


def test_load_reads_every_field(tmp_path):
    (definition,) = load(write(tmp_path, entry(aliases='["gothenburg metal"]')))
    assert definition == scene("gothenburg melodic death metal", [Place("Sweden", "Gothenburg")],
                               ["melodic death metal"], 1990, 2000,
                               aliases=["gothenburg metal"], reviewed=False)


def test_load_accepts_a_scene_whose_genre_is_its_own_name(tmp_path):
    (definition,) = load(write(tmp_path, entry(name="group sounds", genres='["group sounds"]')))
    assert definition.genres == ("group sounds",)


@pytest.mark.parametrize("body", [
    entry() + entry(),
    entry(aliases='["Gothenburg  Melodic-Death metal"]'),
    entry(first=2001),
    entry(extra='label = "x"'),
    entry(genres="[]"),
    entry(name=""),
    entry().replace('city = "Gothenburg"', 'town = "Gothenburg"'),
])
def test_load_rejects_inconsistent_definitions(tmp_path, body):
    with pytest.raises(ValueError):
        load(write(tmp_path, body))
