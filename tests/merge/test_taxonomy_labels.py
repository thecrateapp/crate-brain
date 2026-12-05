from __future__ import annotations

from dataclasses import replace

import pytest

from src.dataset.schema import GenreTagAnalysis
from src.merge.featured_labels import FeaturedLabel
from src.merge.taxonomy import Taxonomy


def entry(facet, *aliases, tag_match="anywhere", takes_genre=False):
    return FeaturedLabel(facet=facet, mbids=(facet,), discogs_ids=(), aliases=aliases,
                         tag_match=tag_match, takes_genre=takes_genre, reviewed=True)


LABELS = (
    entry("sub pop", "sub pop records", takes_genre=True), entry("oihuka"), entry("motown"),
    entry("metal blade", "metal blade records"),
    entry("sun", "sun records", tag_match="marked"),
    entry("2 tone records", "two tone records", tag_match="marked"),
    entry("bcore", "bcore disc", tag_match="marked"),
    entry("factory", tag_match="marked"), entry("epitaph", tag_match="marked"),
    replace(entry("rephlex"), reviewed=False),
)


@pytest.fixture(scope="module")
def taxonomy():
    return Taxonomy(["punk", "grunge"], labels=LABELS)


def read(taxonomy, tag):
    analysis = taxonomy.analyze(tag)
    return [genre.name for genre in analysis.genres], analysis.labels[:1]


@pytest.mark.parametrize("tag,genres,labels", [
    ("punk oihuka", ["punk"], ["oihuka"]),
    ("sub pop grunge", ["grunge"], ["sub pop"]),
    ("sub pop", [], ["sub pop"]),
    ("metal blade records", ["heavy metal"], ["metal blade"]),
    # A label may not take a word out of a genre's name.
    ("heavy metal blade records", ["heavy metal"], []),
])
def test_genres_and_labels(taxonomy, tag, genres, labels):
    assert read(taxonomy, tag) == (genres, labels)


@pytest.mark.parametrize("tag,label", [
    ("sun", "sun"), ("sun records", "sun"), ("sun records rockabilly", "sun"),
    ("factory", "factory"), ("factory records", "factory"), ("epitaph", "epitaph"),
    ("2 tone records", "2 tone records"), ("ska two tone records", "2 tone records"),
    ("bcore", "bcore"), ("bcore disc", "bcore"), ("bcore records", "bcore"),
])
def test_a_marked_label_is_named(taxonomy, tag, label):
    assert taxonomy.analyze(tag).labels[:1] == [label]


@pytest.mark.parametrize("tag", [
    "sun is shining", "blue sun", "blue sun records", "factory floor", "epitaph metal",
    "2 tone", "two tone", "punk bcore", "punk bcore disc", "dark sun records",
    # Not featured, or not reviewed yet.
    "rephlex", "bad boy records", "black label society", "field recordings",
])
def test_a_tag_that_names_no_featured_label(taxonomy, tag):
    assert taxonomy.analyze(tag).labels == []


def test_motown_is_both_a_scene_and_a_label(taxonomy):
    analysis = taxonomy.analyze("motown")
    assert (analysis.genres, analysis.scenes, analysis.labels) == ([], ["motown"], ["motown"])


def test_every_spelling_of_a_label_is_reported(taxonomy):
    assert taxonomy.analyze("sub pop").labels == ["sub pop", "sub pop records"]


def test_two_labels_come_in_tag_order_and_a_repeated_one_once(taxonomy):
    assert taxonomy.analyze("oihuka motown").labels == ["oihuka", "motown"]
    assert taxonomy.analyze("motown oihuka").labels == ["motown", "oihuka"]
    assert taxonomy.analyze("oihuka records oihuka").labels == ["oihuka"]


def test_words_outside_the_label_still_count(taxonomy):
    analysis = taxonomy.analyze("sun records dark")
    assert (analysis.labels[:1], analysis.moods) == (["sun"], ["dark"])


def test_a_label_alone_is_a_partial_analysis(taxonomy):
    assert taxonomy.analyze("oihuka").status == "partial"


def test_without_labels_nothing_is_claimed():
    analysis = Taxonomy().analyze("sub pop grunge")
    assert ([genre.name for genre in analysis.genres], analysis.labels) == (["pop", "grunge"], [])


def test_an_analysis_stored_without_labels_still_validates():
    stored = Taxonomy().analyze("grunge").model_dump()
    del stored["labels"]
    assert GenreTagAnalysis.model_validate(stored).labels == []
