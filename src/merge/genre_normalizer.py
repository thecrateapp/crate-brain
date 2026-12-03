"""Deterministic, explainable normalization of noisy music tags.

The vocabulary and matching live in ``src.merge.taxonomy``; this module keeps
the function interface over the default, built-in vocabulary.
"""
from __future__ import annotations

from functools import lru_cache

from src.dataset.schema import GenreTagAnalysis
from src.merge.taxonomy import (DECADES, GENRES, MOODS, PARENTS, SCENES, TRAITS,  # noqa: F401
                                Taxonomy, normalize_text)


@lru_cache(maxsize=1)
def default_taxonomy() -> Taxonomy:
    return Taxonomy()


def analyze_tag(raw_tag: str, context_tags: list[str] | tuple[str, ...] = ()) -> GenreTagAnalysis:
    return default_taxonomy().analyze(raw_tag, context_tags)


def unique_genres(tags: list[str]) -> list[str]:
    """Return canonical genre labels in first-seen order."""
    output = []
    for tag in tags:
        context = [other for other in tags if other != tag]
        for match in analyze_tag(str(tag), context_tags=context).genres:
            if match.confidence >= 0.7 and match.name not in output:
                output.append(match.name)
    return output
