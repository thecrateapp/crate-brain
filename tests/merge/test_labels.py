from __future__ import annotations

import pytest

from src.merge.featured_labels import FeaturedLabel
from src.merge.labels import MARKERS, LabelIndex
from src.merge.taxonomy import _tokens


def entry(facet, *aliases, tag_match="anywhere", takes_genre=False):
    return FeaturedLabel(facet=facet, mbids=(facet,), discogs_ids=(), aliases=aliases,
                         tag_match=tag_match, takes_genre=takes_genre, reviewed=True)


INDEX = LabelIndex((
    entry("oihuka"), entry("sub pop", "sub pop records", takes_genre=True),
    entry("Sub Pop City", "sub pop city"),
    entry("sun", "sun records", tag_match="marked"),
    entry("drag city", tag_match="marked"),
    entry("2 tone records", "two tone records", tag_match="marked"),
    entry("discos suicidas"), entry("a&m"), entry("!!!"),
), _tokens)


def found(tag, index=INDEX):
    return [match.names[0] for match in index.match(_tokens(tag))]


@pytest.mark.parametrize("marker", MARKERS)
def test_every_marker_may_follow_a_label(marker):
    assert found(f"punk oihuka {marker}") == ["oihuka"]


@pytest.mark.parametrize("tag,names", [
    ("oihuka", ["oihuka"]),
    ("early oihuka stuff", ["oihuka"]),
    ("punk discos suicidas", ["discos suicidas"]),
    ("A and M Records", ["a&m"]),
    # The longest form wins, and the result follows the tag.
    ("sub pop city and oihuka", ["Sub Pop City", "oihuka"]),
    # A marked name of several words needs its marker, but may be anywhere.
    ("drag city", ["drag city"]),
    ("old drag city records", ["drag city"]),
    ("old two tone records", ["2 tone records"]),
    # A marked name of one word only where it opens the tag.
    ("sun records rockabilly", ["sun"]),
    ("sun label", ["sun"]),
])
def test_a_tag_names_a_label(tag, names):
    assert found(tag) == names


@pytest.mark.parametrize("tag", [
    "old drag city", "sunshine records", "blue sun records", "blue sun", "two tone", "records",
    "oi", "",
])
def test_a_tag_that_names_no_label(tag):
    assert found(tag) == []


def test_names_are_the_spellings_of_the_entry_once_and_the_facet_first():
    oihuka, sub_pop = INDEX.match(_tokens("oihuka sub pop"))
    assert oihuka.names == ("oihuka",)
    assert sub_pop.names == ("sub pop", "sub pop records")
    city, = INDEX.match(_tokens("sub pop city"))
    assert city.names == ("Sub Pop City", "sub pop city")


def test_a_match_says_where_it_is_and_whether_it_takes_the_genre():
    match, = INDEX.match(_tokens("old sub pop records"))
    assert (list(match.span), match.takes_genre) == ([1, 2, 3], True)


def test_a_spelling_shared_by_two_entries_names_both():
    index = LabelIndex((entry("kill rock"), entry("kill", "kill rock records")), _tokens)
    match, = index.match(_tokens("kill rock records"))
    assert match.names == ("kill rock", "kill", "kill rock records")


def test_without_labels_nothing_is_found():
    assert LabelIndex((), _tokens).match(_tokens("sub pop records")) == []
