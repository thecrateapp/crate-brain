from __future__ import annotations

import pytest

from src.dataset.schema import GenreTagAnalysis
from src.merge.taxonomy import Taxonomy

LABELS = (
    ("Sub Pop Records", 361), ("Sub Pop", 20), ("Classic Metal", 60), ("Motown", 530),
    ("Dark Entries", 120), ("French Kiss Records", 40), ("Capriccio", 930),
    ("American Recordings", 166), ("Hardcore Records", 30), ("Ninja Tune", 273),
    ("Hop Records", 40), ("Rock Records", 50),
)


@pytest.fixture(scope="module")
def taxonomy():
    return Taxonomy(["capriccio", "punk"], labels=LABELS)


def read(taxonomy, tag):
    analysis = taxonomy.analyze(tag)
    return [genre.name for genre in analysis.genres], analysis.labels


@pytest.mark.parametrize("tag,genres,labels", [
    ("sub pop grunge", ["grunge"], ["Sub Pop Records", "Sub Pop"]),
    ("sub pop", [], ["Sub Pop Records", "Sub Pop"]),
    ("classic metal", ["heavy metal"], ["Classic Metal"]),
    ("capriccio", ["capriccio"], []),
    ("capriccio records", ["capriccio"], ["Capriccio"]),
    ("hardcore records", [], ["Hardcore Records"]),
    ("hardcore", ["hardcore punk"], []),
    ("ninja tune records ninja tune records", [], ["Ninja Tune"]),
    # A label may not take a word out of a genre's name.
    ("hip hop records", ["hip hop"], []),
    ("hard rock records", ["hard rock"], []),
    ("rock records", ["rock"], ["Rock Records"]),
])
def test_genres_and_labels(taxonomy, tag, genres, labels):
    assert read(taxonomy, tag) == (genres, labels)


def test_motown_is_both_a_scene_and_a_label(taxonomy):
    analysis = taxonomy.analyze("motown")
    assert (analysis.scenes, analysis.labels) == (["motown"], ["Motown"])


def test_a_label_without_a_genre_keeps_its_words(taxonomy):
    dark = taxonomy.analyze("dark entries")
    french = taxonomy.analyze("french kiss")
    recordings = taxonomy.analyze("american recordings")
    assert (dark.moods, french.origin_countries, recordings.origin_countries) == ([], [], [])


def test_words_outside_the_label_still_count(taxonomy):
    analysis = taxonomy.analyze("dark french kiss records french punk")
    assert (analysis.moods, analysis.origin_countries, analysis.labels) == (
        ["dark"], ["France"], ["French Kiss Records"])


def test_a_bare_label_is_a_partial_analysis(taxonomy):
    assert taxonomy.analyze("ninja tune").status == "partial"


def test_without_labels_nothing_changes():
    analysis = Taxonomy().analyze("sub pop grunge")
    assert ([genre.name for genre in analysis.genres], analysis.labels) == (["pop", "grunge"], [])


def test_an_analysis_stored_without_labels_still_validates():
    stored = Taxonomy().analyze("grunge").model_dump()
    del stored["labels"]
    assert GenreTagAnalysis.model_validate(stored).labels == []
