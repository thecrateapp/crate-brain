"""Facet values of artists, albums and tracks, derived from published evidence.

A value takes its sources and confidence from the evidence it comes from; without
evidence there is no value. What an album or a track inherits is derived here, when
it is asked for, never stored as a copy. The service imports this module, so it
needs only the standard library and the contracts.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from src.common.names import facet_slug
from src.dataset.schema import FacetValue

DIMENSIONS = ("origin", "era", "scene", "label", "version")
RANK = {"low": 0, "medium": 1, "high": 2}
EARLIEST_RECORDING = 1860
GROUP_SOURCE = "musicbrainz_release_group"
TITLE_SOURCE = "track_title"
COPY_SOURCES = ["musicbrainz_release", "client_release_id"]
SECONDARY_VERSIONS = ("Live", "Compilation", "Remix", "Demo", "Soundtrack")
PRIMARY_VERSIONS = ("EP", "Single")
EDITIONS = ("original edition", "later edition")
# Words that mark a version when they sit inside brackets in a track title.
TITLE_MARKS = {mark: re.compile(rf"[(\[][^)\]]*\b{pattern}", re.IGNORECASE)
               for mark, pattern in (("live", r"live\b"), ("remix", "remix"), ("demo", r"demo\b"),
                                     ("acoustic", r"acoustic\b"))}
YEAR = re.compile(r"\d{4}")


@dataclass(frozen=True)
class LabelRelation:
    """A release group on a featured label."""

    slug: str
    name: str
    role: str
    confidence: str
    sources: tuple[str, ...]
    label_mbid: str | None


@dataclass(frozen=True)
class ArtistFacts:
    """What the catalog says about an artist."""

    profile: Mapping
    facets: Mapping
    principal_decades: tuple[str, ...]
    # One relation per original disc and label.
    originals: tuple[LabelRelation, ...]


def _value(dimension: str, name: str | None, evidence: Mapping | None) -> list[FacetValue]:
    """The value ``name``, or nothing without a name that has a slug and sourced evidence."""
    slug = facet_slug(name or "")
    if not (slug and evidence and evidence.get("sources")):
        return []
    return [FacetValue(dimension=dimension, slug=slug, name=name,
                       confidence=evidence["confidence"], sources=list(evidence["sources"]))]


def _ordered(values: Iterable[FacetValue]) -> list[FacetValue]:
    """By dimension, one value per dimension and slug: the most confident."""
    best: dict[tuple[str, str], FacetValue] = {}
    for value in values:
        key = (value.dimension, value.slug)
        if key not in best or RANK[value.confidence] > RANK[best[key].confidence]:
            best[key] = value
    return sorted(best.values(), key=lambda value: DIMENSIONS.index(value.dimension))


def _origin(artist: ArtistFacts) -> list[FacetValue]:
    origin = artist.profile.get("origin") or {}
    return [value for part in ("city", "country")
            for value in _value("origin", origin.get(part), artist.facets.get(f"origin.{part}"))]


def _scenes(artist: ArtistFacts) -> list[FacetValue]:
    return [value for name in artist.profile.get("scene") or ()
            for value in _value("scene", name, artist.facets.get("scene"))]


def _label(relation: LabelRelation) -> FacetValue:
    return FacetValue(dimension="label", slug=relation.slug, name=relation.name,
                      confidence=relation.confidence, sources=list(relation.sources),
                      role=relation.role, label_mbid=relation.label_mbid)


def _artist_labels(originals: Sequence[LabelRelation]) -> list[FacetValue]:
    """One value per label of the artist's original discs, the one of most discs first."""
    discs: dict[str, list[LabelRelation]] = {}
    for relation in originals:
        discs.setdefault(relation.slug, []).append(relation)
    values = []
    for _, found in sorted(discs.items(), key=lambda item: (-len(item[1]), item[0])):
        best = max(found, key=lambda r: (RANK[r.confidence], r.label_mbid is not None))
        values.append(FacetValue(
            dimension="label", slug=best.slug, name=best.name, confidence=best.confidence,
            sources=sorted({source for relation in found for source in relation.sources}),
            role="original", label_mbid=best.label_mbid))
    return values


def artist_values(artist: ArtistFacts) -> list[FacetValue]:
    """Origin, principal decades, scenes and the labels of the artist's original discs."""
    decades = [value for decade in artist.principal_decades
               for value in _value("era", decade, artist.facets.get("era"))]
    return _ordered([*_origin(artist), *decades, *_scenes(artist),
                     *_artist_labels(artist.originals)])


def _versions(profile: Mapping) -> list[FacetValue]:
    primary = profile.get("primary_type")
    secondary = profile.get("secondary_types") or ()
    names = [kind.lower() for kind in SECONDARY_VERSIONS if kind in secondary]
    if primary in PRIMARY_VERSIONS:
        names.append(primary.lower())
    confidence = "high"
    if primary == "Album" and not secondary:
        # Studio only by the absence of any other type.
        names, confidence = ["studio"], "medium"
    evidence = {"sources": [GROUP_SOURCE], "confidence": confidence}
    return [value for name in names for value in _value("version", name, evidence)]


def album_values(profile: Mapping, facets: Mapping, first_date: str | None,
                 labels: Sequence[LabelRelation], artist: ArtistFacts | None,
                 scene_years: Mapping[str, tuple[int, int | None]],
                 copy: tuple[int, int] | None = None) -> list[FacetValue]:
    """The album's values; ``copy`` is the year of the caller's copy and the first year.

    The origin and the scenes come from the artist, a scene only to an album first
    released within its years. Labels are the album's own, never the artist's.
    """
    match = YEAR.match(first_date or "")
    year = int(match.group()) if match and int(match.group()) >= EARLIEST_RECORDING else None
    values = _origin(artist) if artist else []
    if year is not None:
        values += _value("era", f"{year // 10 * 10}s", facets.get("decade"))
        for scene in _scenes(artist) if artist else ():
            if scene.slug in scene_years:
                first, last = scene_years[scene.slug]
                if first <= year and (last is None or year <= last):
                    values.append(scene)
    values += [_label(relation) for relation in labels]
    values += _versions(profile)
    if copy is not None:
        copied, first = copy
        values += _value("version", EDITIONS[copied > first],
                         {"sources": COPY_SOURCES, "confidence": "medium"})
    return _ordered(values)


def title_marks(title: str) -> list[FacetValue]:
    """Versions a track title marks between brackets."""
    evidence = {"sources": [TITLE_SOURCE], "confidence": "low"}
    return [value for mark, pattern in TITLE_MARKS.items() if pattern.search(title)
            for value in _value("version", mark, evidence)]


def track_values(title: str, album: Sequence[FacetValue] | None,
                 artist: ArtistFacts | None) -> list[FacetValue]:
    """The artist's origin, what the track takes from its album, and its title's marks.

    The edition of a copy stays with the album.
    """
    editions = {facet_slug(name) for name in EDITIONS}
    inherited = [value for value in album or ()
                 if value.dimension != "origin"
                 and not (value.dimension == "version" and value.slug in editions)]
    origin = _origin(artist) if artist else []
    return _ordered([*origin, *inherited, *title_marks(title)])
