"""Finds the record labels a tag names.

A label's key is its name without generic endings. Naming a label takes care, because
thousands of them are also everyday words: a tag names one with a marker such as
``records``, with a phrase that is the whole tag, or with a single word from a short list.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import AbstractSet, Callable, Iterable

# Endings that are not part of a label's key.
SUFFIXES = ("records", "record", "recordings", "music", "discos")
# Words that say a tag is talking about a label. ``music`` is too common in tags to be one.
MARKERS = ("records", "record", "recordings", "discos", "label")
# Placeholders for "no label": never reported.
EXCLUDED = ("white label", "no label", "not on label", "self released", "independent",
            "independent artist", "unknown", "official", "records", "music", "artist", "dj",
            "mp3 com")
# Single-word labels a tag may name on its own; any other needs a marker.
BARE = ("4ad", "dischord", "epitaph", "factory", "island", "motown", "sonua", "virgin", "warp")
# Longer label keys that are also everyday tags (2026-12-04 MusicBrainz tag audit).
ORDINARY = (
    "20th century", "21st century", "a and r", "a cappella", "b boy", "black magic",
    "disc jockey", "guitar player", "long island", "massive attack", "new york hardcore",
    "pink floyd", "sesame street", "sound design", "working class",
)
# Labels whose name takes the genre inside it.
CLAIMING = ("sub pop",)

Key = tuple[str, ...]


def _marked(words: Key) -> bool:
    return not set(MARKERS).isdisjoint(words)


@dataclass(frozen=True)
class LabelMatch:
    """Labels named by the ``size`` tokens that begin at ``start``."""

    start: int
    size: int
    names: tuple[str, ...]
    takes_genre: bool

    @property
    def span(self) -> range:
        return range(self.start, self.start + self.size)


@dataclass
class _Form:
    keys: list[Key]
    # False for a form that names its label only when it is the whole tag.
    anywhere: bool = False


class LabelIndex:
    def __init__(self, labels: Iterable[tuple[str, int]], tokenize: Callable[[str], Key],
                 reserved: AbstractSet[Key] = frozenset()) -> None:
        """``labels`` are ``(name, artists)``; ``reserved`` are words with another meaning."""
        excluded, bare, ordinary, self._claiming = (
            {tokenize(term) for term in terms}
            for terms in (EXCLUDED, BARE, ORDINARY, CLAIMING))
        self._names: dict[Key, dict[str, int]] = {}
        spellings: dict[Key, set[Key]] = {}
        for name, artists in labels:
            full = key = tokenize(name)
            while len(key) > 1 and key[-1] in SUFFIXES:
                key = key[:-1]
            if not key or key in excluded:
                continue
            self._names.setdefault(key, {})[name] = artists
            spellings.setdefault(key, set()).add(full)

        self._forms: dict[Key, _Form] = {}
        for key, fulls in spellings.items():
            claims = key in self._claiming
            single = len(key) == 1
            common = not single and (key in reserved or key in ordinary)
            # A name of several words that holds a marker says by itself that it is a label.
            if claims or (not single and _marked(key)):
                self._add(key, key, anywhere=True)
            elif key in bare if single else not common:
                self._add(key, key, anywhere=False)
            for full in fulls - {key}:
                if claims or _marked(full):
                    self._add(full, key, anywhere=True)
                elif not single and not common:
                    self._add(full, key, anywhere=False)
            for words in {key, *fulls}:
                for marker in MARKERS:
                    self._add((*words, marker), key, anywhere=True)
        self._longest = max(map(len, self._forms), default=0)

    def _add(self, words: Key, key: Key, anywhere: bool) -> None:
        form = self._forms.get(words)
        if form is None:
            form = self._forms[words] = _Form([])
        if key not in form.keys:
            form.keys.append(key)
        form.anywhere = form.anywhere or anywhere

    def match(self, tokens: Key) -> list[LabelMatch]:
        """Labels named in ``tokens``, longest first and without overlap, in tag order."""
        occupied: set[int] = set()
        found: list[LabelMatch] = []
        for size in range(min(len(tokens), self._longest), 0, -1):
            for start in range(len(tokens) - size + 1):
                form = self._forms.get(tokens[start:start + size])
                span = range(start, start + size)
                if (form is None or occupied.intersection(span)
                        or not (form.anywhere or size == len(tokens))):
                    continue
                occupied.update(span)
                found.append(LabelMatch(start, size, self._spelled(form.keys),
                                        not self._claiming.isdisjoint(form.keys)))
        return sorted(found, key=lambda match: match.start)

    def _spelled(self, keys: list[Key]) -> tuple[str, ...]:
        """Every spelling under ``keys``, the one of most artists first."""
        spellings = {name: artists for key in keys for name, artists in self._names[key].items()}
        return tuple(sorted(spellings, key=lambda name: (-spellings[name], name)))
