from __future__ import annotations

import pytest

from src.merge.genre_normalizer import analyze_tag, unique_genres
from src.merge.taxonomy import Taxonomy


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


@pytest.mark.parametrize("junk", ["0", "0 37117 04321 1", "british", "!!!"])
def test_junk_is_unmapped(junk):
    assert Taxonomy().analyze(junk).status == "unmapped"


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
