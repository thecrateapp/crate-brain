"""Finds the featured labels a tag names.

Only registered labels are recognised, by their facet and aliases. A label matched
``anywhere`` is named by any of those spellings wherever it appears, alone or followed
by a marker such as ``records``. A ``marked`` label is too common a word for that: it
is named by a tag that is exactly one of its spellings, or by a marked form (a spelling
followed by a marker, or one that already ends in a marker); a marked form that is a
single word without its markers counts only where it opens the tag.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

from src.merge.featured_labels import FeaturedLabel

# Words that say a tag is talking about a label. ``music`` is too common in tags to be one.
MARKERS = ("records", "record", "recordings", "discos", "label")
# Where in a tag a form names its label, from the narrowest.
WHOLE, OPENING, ANYWHERE = range(3)

Key = tuple[str, ...]


@dataclass(frozen=True)
class LabelMatch:
    """Labels named by the ``size`` tokens that begin at ``start``."""

    start: int
    size: int
    names: tuple[str, ...]
    # The name takes the genre inside it.
    takes_genre: bool

    @property
    def span(self) -> range:
        return range(self.start, self.start + self.size)


def _core(words: Key) -> Key:
    """``words`` without the markers they end with."""
    while words and words[-1] in MARKERS:
        words = words[:-1]
    return words


class LabelIndex:
    def __init__(self, labels: Iterable[FeaturedLabel],
                 tokenize: Callable[[str], Key]) -> None:
        self._labels = tuple(labels)
        # For every form, the entries it names and the widest place where it names each.
        self._forms: dict[Key, dict[int, int]] = {}
        for number, label in enumerate(self._labels):
            for spelling in (label.facet, *label.aliases):
                words = tokenize(spelling)
                if not words:
                    continue
                marked = [(*words, marker) for marker in MARKERS]
                if label.tag_match == "anywhere":
                    for form in (words, *marked):
                        self._add(form, number, ANYWHERE)
                    continue
                self._add(words, number, WHOLE)
                if words[-1] in MARKERS:
                    marked.append(words)
                for form in marked:
                    self._add(form, number, ANYWHERE if len(_core(form)) > 1 else OPENING)
        self._longest = max(map(len, self._forms), default=0)

    def _add(self, words: Key, number: int, place: int) -> None:
        found = self._forms.setdefault(words, {})
        found[number] = max(place, found.get(number, place))

    def match(self, tokens: Key) -> list[LabelMatch]:
        """Labels named in ``tokens``, longest first and without overlap, in tag order."""
        occupied: set[int] = set()
        found: list[LabelMatch] = []
        for size in range(min(len(tokens), self._longest), 0, -1):
            for start in range(len(tokens) - size + 1):
                span = range(start, start + size)
                named = [self._labels[number] for number, place
                         in self._forms.get(tokens[start:start + size], {}).items()
                         if place == ANYWHERE or size == len(tokens)
                         or (place == OPENING and start == 0)]
                if not named or occupied.intersection(span):
                    continue
                occupied.update(span)
                names = tuple(dict.fromkeys(
                    spelling for label in named for spelling in (label.facet, *label.aliases)))
                found.append(LabelMatch(start, size, names,
                                        any(label.takes_genre for label in named)))
        return sorted(found, key=lambda match: match.start)
