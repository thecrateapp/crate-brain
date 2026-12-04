from __future__ import annotations

from dataclasses import replace
from datetime import date

import pycountry
import pytest

from src.dataset.schema import GenreTagAnalysis
from src.merge.demonyms import DEMONYMS, PLACES
from src.merge.facets import country_name
from src.merge.genre_normalizer import analyze_tag, unique_genres
from src.merge.scenes import Place, SceneDefinition
from src.merge.taxonomy import Taxonomy, normalize_text


def names(analysis):
    return [genre.name for genre in analysis.genres]


def test_hybrid_tag():
    analysis = Taxonomy().analyze("80s hardcore")
    assert analysis.eras == ["1980s"] and names(analysis) == ["hardcore punk"]


def test_hardcore_follows_context():
    assert names(Taxonomy().analyze("hardcore", ["techno"])) == ["hardcore techno"]


def test_bare_hardcore_stays_contextual_even_if_curated():
    taxonomy = Taxonomy(["Hardcore"])
    assert names(taxonomy.analyze("hardcore", ["techno"])) == ["hardcore techno"]
    assert names(taxonomy.analyze("hardcore", ["punk"])) == ["hardcore punk"]


def test_no_substring_match():
    assert "hip hop" not in names(Taxonomy().analyze("trap"))


def test_extra_genre_longest_match_wins():
    assert names(Taxonomy(["tech house"]).analyze("Tech House")) == ["tech house"]


def test_trait_is_not_added_as_genre():
    assert Taxonomy(["instrumental"]).analyze("instrumental").genres == []


def test_scene_mood_and_trait_facets():
    analysis = Taxonomy().analyze("dark lo-fi madchester")
    assert (analysis.scenes, analysis.moods, analysis.sonic_traits) == (
        ["madchester"], ["dark"], ["lo-fi"])


@pytest.mark.parametrize("junk", ["0", "0 37117 04321 1", "favourites", "!!!"])
def test_junk_is_unmapped(junk):
    assert Taxonomy().analyze(junk).status == "unmapped"


@pytest.mark.parametrize("tag,genres,countries", [
    ("spanish rap", ["hip hop"], ["Spain"]),
    ("rap español", ["hip hop"], ["Spain"]),
    ("british punk", ["punk"], ["United Kingdom"]),
    ("Música Española", [], ["Spain"]),
    ("bandas suecas", [], ["Sweden"]),
    ("russian rap", ["hip hop"], ["Russian Federation"]),
    ("french algerian rap", ["hip hop"], ["France", "Algeria"]),
    ("french french rap", ["hip hop"], ["France"]),
])
def test_demonym_names_the_country_of_origin(tag, genres, countries):
    analysis = Taxonomy(["punk"]).analyze(tag)
    assert (names(analysis), analysis.origin_countries) == (genres, countries)


@pytest.mark.parametrize("tag,country", [("french house", "France"),
                                         ("british blues", "United Kingdom")])
def test_a_genre_keeps_its_demonym_and_reports_the_country(tag, country):
    analysis = Taxonomy([tag]).analyze(tag)
    assert (names(analysis), analysis.origin_countries) == ([tag], [country])


@pytest.mark.parametrize("tag,country", [
    ("north korean pop", "North Korea"), ("south african house", "South Africa"),
    ("french canadian folk", "Canada"), ("northern irish punk", "United Kingdom"),
    ("american indian chant", "United States"),
])
def test_the_longest_demonym_wins(tag, country):
    assert Taxonomy().analyze(tag).origin_countries == [country]


@pytest.mark.parametrize("tag,country", [
    ("punk vasco", "Spain"), ("catalan rumba", "Spain"), ("andalusian rock", "Spain"),
    ("rock andaluz", "Spain"), ("música gallega", "Spain"), ("euskal rock", "Spain"),
    ("sicilian folk", "Italy"), ("texan blues", "United States"),
    ("breton folk", "France"), ("cape breton fiddling", "Canada"),
])
def test_a_regional_adjective_names_its_country(tag, country):
    assert Taxonomy().analyze(tag).origin_countries == [country]


@pytest.mark.parametrize("tag,country", [
    ("uk drill", "United Kingdom"), ("U.K. garage", "United Kingdom"),
    ("usa hardcore", "United States"), ("rap EE.UU.", "United States"),
    ("rock made in usa", "United States"), ("punk in euskadi", "Spain"),
    ("rumba en cataluña", "Spain"),
])
def test_a_place_name_or_abbreviation_is_never_a_language(tag, country):
    assert Taxonomy().analyze(tag).origin_countries == [country]


@pytest.mark.parametrize("tag,eras", [
    ("rap español años 90", ["1990s"]), ("rap español de los 90", ["1990s"]),
    ("punk de los ochenta", ["1980s"]), ("pop en los 2000", ["2000s"]),
    ("años '70", ["1970s"]), ("éxitos años 2010", ["2010s"]),
    ("90s rock de los 90", ["1990s"]),
])
def test_a_decade_written_in_spanish_is_an_era(tag, eras):
    assert Taxonomy().analyze(tag).eras == eras


@pytest.mark.parametrize("tag", ["los 40 principales", "años 95", "top 90", "de los 5"])
def test_a_number_that_is_not_a_spanish_decade_gives_no_era(tag):
    assert Taxonomy().analyze(tag).eras == []


def test_a_spanish_decade_dates_a_bare_hardcore():
    undated, dated = (Taxonomy().analyze(tag).genres[0] for tag in ("hardcore", "hardcore de los 80"))
    assert (undated.confidence, dated.confidence) == (0.74, 0.86)


HARBOUR = SceneDefinition(
    name="harbour sound", aliases=("harbour beat",), genres=("punk",),
    places=(Place("Spain", "Bilbao"), Place("France"), Place("Spain", "Irun")),
    first_year=1979, last_year=1991, reviewed=True)


def test_a_reviewed_scene_gives_its_countries_and_decades():
    analysis = Taxonomy(scenes=[HARBOUR]).analyze("harbour beat")
    assert (analysis.scenes, analysis.origin_countries, analysis.eras) == (
        ["harbour sound"], ["Spain", "France"], ["1970s", "1980s", "1990s"])


def test_a_decade_in_the_tag_wins_over_the_scene_years():
    analysis = Taxonomy(scenes=[HARBOUR]).analyze("00s harbour sound")
    assert (analysis.eras, analysis.origin_countries) == (["2000s"], ["Spain", "France"])


def test_a_scene_without_an_end_reaches_the_current_decade():
    scene = replace(HARBOUR, first_year=2001, last_year=None)
    eras = Taxonomy(scenes=[scene]).analyze("harbour sound").eras
    assert (eras[0], eras[-1]) == ("2000s", f"{date.today().year // 10 * 10}s")


@pytest.mark.parametrize("tag,scenes", [("harbour sound", [replace(HARBOUR, reviewed=False)]),
                                        ("detroit techno", [])])
def test_only_a_reviewed_scene_gives_origin_and_era(tag, scenes):
    analysis = Taxonomy(scenes=scenes).analyze(tag)
    assert (analysis.origin_countries, analysis.eras) == ([], [])


def test_rock_radical_vasco_names_spain_and_its_years():
    analysis = Taxonomy().analyze("rock radical vasco")
    assert (analysis.origin_countries, analysis.eras) == (["Spain"], ["1980s", "1990s"])


@pytest.mark.parametrize("tag", [
    "rap en español", "rap in spanish", "spanish vocals", "french lyrics",
    "english language rap", "idioma español", "rock en catalán", "sung in basque",
    "has german audiobooks", "german audiobook reader", "has german audio plays",
])
def test_a_demonym_naming_a_language_gives_no_country(tag):
    assert Taxonomy().analyze(tag).origin_countries == []


@pytest.mark.parametrize("tag", [
    "latin rap", "african blues", "latin american folk", "south american rock",
    "west indian music", "scandinavian metal", "americana", "trap", "flamenco", "us rock",
    "andalusian classical", "jungle dutch",
])
def test_regions_and_look_alikes_name_no_country(tag):
    assert Taxonomy().analyze(tag).origin_countries == []


def test_a_bare_demonym_is_a_partial_analysis():
    analysis = Taxonomy().analyze("british")
    assert (analysis.status, analysis.origin_countries) == ("partial", ["United Kingdom"])


def test_countries_are_spelled_as_the_catalog_publishes_them():
    published = {country_name(country.alpha_2) for country in pycountry.countries}
    assert set(DEMONYMS) | set(PLACES) <= published


def test_no_term_belongs_to_two_countries():
    terms = [normalize_text(term) for table in (DEMONYMS, PLACES)
             for terms in table.values() for term in terms]
    assert sorted(terms) == sorted(set(terms))


def test_an_analysis_stored_without_countries_still_validates():
    stored = Taxonomy().analyze("grunge").model_dump()
    del stored["origin_countries"]
    assert GenreTagAnalysis.model_validate(stored).origin_countries == []


def test_discogs_top_level_genres():
    taxonomy = Taxonomy()
    assert taxonomy.discogs_genre("Funk / Soul") == ["funk", "soul"]
    assert taxonomy.discogs_genre("Folk, World, & Country") == []


@pytest.mark.parametrize("tag", ["heavy metal", "psychedelic rock", "dark ambient"])
def test_words_consumed_by_a_genre_are_not_moods_or_traits(tag):
    analysis = Taxonomy().analyze(tag)
    assert analysis.genres and analysis.moods == [] and analysis.sonic_traits == []


@pytest.mark.parametrize("style", ["Vocal", "Ballad", "Modern", "Comedy", "Interview", "Non-Music"])
def test_non_musical_styles_are_not_genres(style):
    assert Taxonomy([style]).analyze(style).genres == []


def test_spelling_variants_share_one_genre():
    taxonomy = Taxonomy(["rock and roll", "Rock & Roll", "J-Pop", "contemporary r&b"])
    assert names(taxonomy.analyze("Rock & Roll")) == names(taxonomy.analyze("rock n roll")) == [
        "rock and roll"]
    assert names(taxonomy.analyze("j pop")) == ["j-pop"]
    assert names(taxonomy.analyze("Contemporary R and B")) == ["contemporary r&b"]


def test_module_functions_keep_working():
    assert names(analyze_tag("synthpop")) == ["synth pop"]
    assert unique_genres(["Screamo, Emo"]) == ["screamo", "emo"]
