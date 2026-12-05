"""``meta.facet_values`` of the lookups, derived from the catalog when asked.

A request is answered with at most one query per table, whatever the number of
items. Catalogs published before the featured labels have none of the tables these
values need, and their answers carry no ``facet_values``.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Iterable, Sequence

from src.dataset.schema import FacetValue
from src.merge.facet_values import (ArtistFacts, LabelRelation, album_values, artist_values,
                                    track_values)
from src.service.db import _has_table, _key, _marks, _rows


def available(db: sqlite3.Connection) -> bool:
    return _has_table(db, "album_labels")


def _dump(values: Iterable[FacetValue]) -> list[dict]:
    return [value.model_dump(mode="json", exclude_none=True) for value in values]


def _select(db: sqlite3.Connection, sql: str, keys: Iterable[str | None]) -> list[sqlite3.Row]:
    """Run ``sql``, whose ``{}`` takes the marks of the distinct keys; nothing without keys."""
    wanted = sorted({key for key in keys if key})
    return _rows(db, sql.format(_marks(wanted)), wanted) if wanted else []


def _relations(db: sqlite3.Connection, column: str, keys: Iterable[str | None],
               condition: str = "") -> dict[str, list[LabelRelation]]:
    """Label relations grouped by ``column`` of ``album_labels``, in a stable order."""
    found: dict[str, list[LabelRelation]] = {}
    for row in _select(db, f"""
      SELECT a.{column} AS owner, a.slug, f.name, a.role, a.confidence, a.sources_json,
             a.label_mbid
      FROM album_labels a JOIN featured_labels f ON f.slug = a.slug
      WHERE a.{column} IN ({{}}) {condition} ORDER BY a.slug, a.rg_mbid
    """, keys):
        found.setdefault(row["owner"], []).append(LabelRelation(
            slug=row["slug"], name=row["name"], role=row["role"], confidence=row["confidence"],
            sources=tuple(json.loads(row["sources_json"])), label_mbid=row["label_mbid"]))
    return found


def _artists(db: sqlite3.Connection, mbids: Iterable[str | None],
             originals: dict[str, list[LabelRelation]] | None = None) -> dict[str, ArtistFacts]:
    return {row["mbid"]: ArtistFacts(
        profile=json.loads(row["profile_json"]), facets=json.loads(row["facets_json"]),
        principal_decades=tuple(json.loads(row["principal_decades"] or "[]")),
        originals=tuple((originals or {}).get(row["mbid"], ())))
        for row in _select(db, "SELECT mbid, profile_json, facets_json, principal_decades "
                               "FROM artists WHERE mbid IN ({})", mbids)}


def _scene_years(db: sqlite3.Connection) -> dict[str, tuple[int, int | None]]:
    """The scenes that reach albums: those with years, which only reviewed ones have."""
    return {row["slug"]: (row["first_year"], row["last_year"]) for row in _rows(
        db, "SELECT slug, first_year, last_year FROM scenes WHERE first_year IS NOT NULL", [])}


def _copies(db: sqlite3.Connection, releases: Iterable[str | None]) -> dict[str, sqlite3.Row]:
    return {row["release_mbid"]: row for row in _select(
        db, "SELECT release_mbid, rg_mbid, year, first_year FROM release_years "
            "WHERE release_mbid IN ({})", releases)}


def for_artists(db: sqlite3.Connection, rows: Sequence[sqlite3.Row]) -> dict[str, list[dict]]:
    """The values of each artist row, by MBID."""
    mbids = [row["mbid"] for row in rows]
    originals = _relations(db, "artist_mbid", mbids, "AND a.role = 'original'")
    return {mbid: _dump(artist_values(artist))
            for mbid, artist in _artists(db, mbids, originals).items()}


def _album(row: sqlite3.Row, profile: dict, artists: dict[str, ArtistFacts],
           relations: dict[str, list[LabelRelation]], years: dict[str, tuple[int, int | None]],
           copy: sqlite3.Row | None = None) -> list[FacetValue]:
    # A copy of another release group says nothing about this album.
    own = copy is not None and copy["rg_mbid"] == row["rg_mbid"]
    return album_values(
        profile, json.loads(row["facets_json"]), row["first_date"],
        relations.get(row["rg_mbid"], ()), artists.get(profile.get("artist_mbid")), years,
        (copy["year"], copy["first_year"]) if own else None)


def for_albums(db: sqlite3.Connection,
               requests: Sequence[tuple[sqlite3.Row, str | None]]) -> list[list[dict]]:
    """The values of each ``(album row, release MBID of the caller's copy)``, in order."""
    if not requests:
        return []
    profiles = [json.loads(row["profile_json"]) for row, _ in requests]
    releases = [_key(release) if release else None for _, release in requests]
    artists = _artists(db, (profile.get("artist_mbid") for profile in profiles))
    relations = _relations(db, "rg_mbid", (row["rg_mbid"] for row, _ in requests))
    copies = _copies(db, releases)
    years = _scene_years(db)
    return [_dump(_album(row, profile, artists, relations, years, copies.get(release)))
            for (row, _), profile, release in zip(requests, profiles, releases)]


def for_track(db: sqlite3.Connection, row: sqlite3.Row) -> list[dict]:
    """The values of a track row: its artist's origin, its album's values and its title's."""
    profile = json.loads(row["profile_json"])
    found = _select(db, "SELECT rg_mbid, first_date, profile_json, facets_json FROM albums "
                        "WHERE rg_mbid IN ({})", [profile.get("release_group_mbid")])
    album_profile = json.loads(found[0]["profile_json"]) if found else {}
    artists = _artists(db, (profile.get("artist_mbid"), album_profile.get("artist_mbid")))
    album = None
    if found:
        relations = _relations(db, "rg_mbid", [found[0]["rg_mbid"]])
        album = _album(found[0], album_profile, artists, relations, _scene_years(db))
    return _dump(track_values(profile["track"], album, artists.get(profile.get("artist_mbid"))))
