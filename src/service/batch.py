"""Batch lookups by identifier, checking the names a client holds for them.

A client such as Crate may carry a wrong MusicBrainz ID, so every found result
says whether the client's name or title agrees with the catalog. A whole request
is answered from one catalog version, with one query per table rather than one per
item.
"""
from __future__ import annotations

import sqlite3
from typing import Iterable

from pydantic import BaseModel, ConfigDict, Field

from src.common.names import normalize_name
from src.service.resolve import (ALBUM_COLUMNS, COLUMNS, _album, _entry, _has_table, _key,
                                 _rows, _version)

MAX_ITEMS = 200
MAX_ID = 200
# Beyond the longest release group title of the dumps.
MAX_TEXT = 2_000


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ArtistItem(_Strict):
    id: str = Field(max_length=MAX_ID)
    name: str = Field(max_length=MAX_TEXT)


class AlbumItem(_Strict):
    id: str = Field(max_length=MAX_ID)
    title: str = Field(max_length=MAX_TEXT)
    artist: str = Field(max_length=MAX_TEXT)


class ArtistBatch(_Strict):
    items: list[ArtistItem] = Field(min_length=1, max_length=MAX_ITEMS)


class AlbumBatch(_Strict):
    items: list[AlbumItem] = Field(min_length=1, max_length=MAX_ITEMS)


def _marks(values: list) -> str:
    return ",".join("?" * len(values))


def _known_names(db: sqlite3.Connection, names: Iterable[str]) -> set[tuple[str, str]]:
    """``(normalised name, artist)`` pairs of the catalog for the names asked about.

    Looked up by name because that is what ``names`` is indexed on.
    """
    wanted = sorted({normalize_name(name) for name in names})
    return {(row["name_norm"], row["mbid"]) for row in _rows(
        db, f"SELECT name_norm, mbid FROM names WHERE name_norm IN ({_marks(wanted)})", wanted)}


def _result(identifier: str, entry: dict | None, **matches: bool | None) -> dict:
    return {"id": identifier, "status": "found" if entry else "not_found",
            **(entry or {"profile": None, "meta": None}), **matches}


def artists(db: sqlite3.Connection, items: list[ArtistItem]) -> dict:
    keys = sorted({_key(item.id) for item in items})
    rows = {row["mbid"]: row for row in _rows(
        db, f"SELECT {COLUMNS} FROM artists a WHERE a.mbid IN ({_marks(keys)})", keys)}
    names = _known_names(db, (item.name for item in items))
    version = _version(db)
    results = []
    for item in items:
        row = rows.get(_key(item.id))
        entry = match = None
        if row is not None:
            entry = _entry(row, row["mbid"], version, local_priority=bool(row["local_priority"]))
            match = (normalize_name(item.name), row["mbid"]) in names
        results.append(_result(item.id, entry, name_match=match))
    return {"catalog_version": version, "results": results}


def albums(db: sqlite3.Connection, items: list[AlbumItem]) -> dict:
    rows: dict[str, sqlite3.Row] = {}
    if _has_table(db, "albums"):
        keys = sorted({_key(item.id) for item in items})
        rows = {row["rg_mbid"]: row for row in _rows(
            db, f"SELECT {ALBUM_COLUMNS}, artist_mbid, title_norm FROM albums "
                f"WHERE rg_mbid IN ({_marks(keys)})", keys)}
    names = _known_names(db, (item.artist for item in items))
    version = _version(db)
    results = []
    for item in items:
        row = rows.get(_key(item.id))
        entry = title_match = artist_match = None
        if row is not None:
            entry = _album(row, version)
            title_match = normalize_name(item.title) == row["title_norm"]
            artist_match = (normalize_name(item.artist), row["artist_mbid"]) in names
        results.append(_result(item.id, entry, title_match=title_match,
                               artist_match=artist_match))
    return {"catalog_version": version, "results": results}
