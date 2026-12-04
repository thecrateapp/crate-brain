from __future__ import annotations

import pytest

from src.merge.labels import BARE, EXCLUDED, ORDINARY, LabelIndex
from src.merge.taxonomy import _tokens

LABELS = (
    ("Sub Pop", 20), ("Sub Pop Records", 361), ("Island", 1102), ("Island Records", 633),
    ("Island House Recordings", 25), ("Ninja Tune", 273), ("Dischord Records", 116),
    ("Indie Recordings", 300), ("Perfect", 191), ("American Recordings", 166),
    ("Happy Music", 256), ("Acoustic Music Records", 293), ("Universal Music", 900),
    ("Pink Floyd Records", 30), ("White Label", 56), ("No Label Records", 71), ("Soñua", 9),
    ("A&M Records", 900), ("Discos Suicidas", 44), ("---", 40),
)
INDEX = LabelIndex(LABELS, _tokens,
                   {("pop",), ("american",), ("happy",), ("acoustic",), ("house",)})


def found(tag):
    return [name for match in INDEX.match(_tokens(tag)) for name in match.names]


@pytest.mark.parametrize("tag,names", [
    ("sub pop", ["Sub Pop Records", "Sub Pop"]),
    ("Sub Pop Records", ["Sub Pop Records", "Sub Pop"]),
    ("early sub pop stuff", ["Sub Pop Records", "Sub Pop"]),
    ("island", ["Island", "Island Records"]),
    ("island records", ["Island", "Island Records"]),
    ("island label", ["Island", "Island Records"]),
    ("ninja tune", ["Ninja Tune"]),
    ("old ninja tune records", ["Ninja Tune"]),
    ("island house recordings", ["Island House Recordings"]),
    ("indie records", ["Indie Recordings"]),
    ("perfect records", ["Perfect"]),
    ("american recordings", ["American Recordings"]),
    ("happy records", ["Happy Music"]),
    ("acoustic music records", ["Acoustic Music Records"]),
    ("universal records", ["Universal Music"]),
    ("pink floyd records", ["Pink Floyd Records"]),
    ("soñua", ["Soñua"]), ("SONUA", ["Soñua"]),
    ("a&m", ["A&M Records"]), ("A and M Records", ["A&M Records"]),
    ("dischord records and sub pop", ["Dischord Records", "Sub Pop Records", "Sub Pop"]),
    ("universal music records", ["Universal Music"]),
    ("old universal music label", ["Universal Music"]),
    ("happy music records", ["Happy Music"]),
    ("punk discos suicidas", ["Discos Suicidas"]),
])
def test_a_tag_names_a_label(tag, names):
    assert found(tag) == names


@pytest.mark.parametrize("tag", [
    "island vibes", "tropical island", "perfect", "indie", "american", "happy", "happy music",
    "acoustic music", "universal music", "early ninja tune stuff", "pink floyd",
    "white label", "no label records", "records", "",
])
def test_a_word_that_does_not_name_a_label(tag):
    assert found(tag) == []


def test_a_label_called_like_a_marker_is_not_found_inside_a_tag():
    assert LabelIndex([("Label", 30)], _tokens).match(_tokens("punk label")) == []


def test_only_a_reviewed_label_takes_the_genre():
    assert [match.takes_genre for match in INDEX.match(_tokens("sub pop ninja tune records"))] == [
        True, False]


def test_a_match_says_where_it_is():
    match, = INDEX.match(_tokens("old ninja tune records"))
    assert list(match.span) == [1, 2, 3]


@pytest.mark.parametrize("terms", [BARE, ORDINARY, EXCLUDED])
def test_the_lists_are_written_as_keys(terms):
    assert [" ".join(_tokens(term)) for term in terms] == list(terms)
    assert len(set(terms)) == len(terms)
