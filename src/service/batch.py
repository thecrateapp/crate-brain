"""Batch lookups by identifier, checking the names a client holds for them.

A client such as Crate may carry a wrong MusicBrainz ID, so every found result
says whether the client's name or title agrees with the catalog. A whole request
is answered from one catalog version, with one query per table rather than one per
item.
"""
from __future__ import annotations

import sqlite3
from typing import Iterable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.common.names import normalize_name
from src.service.db import _has_table, _key, _marks, _rows
from src.service.resolve import (ALBUM_COLUMNS, COLUMNS, _albums, _artists, _version,
                                 find_track, get_track, not_found)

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
    # The release the caller holds, to say which edition their copy is.
    release_mbid: str | None = Field(default=None, max_length=MAX_ID)


class TrackItem(_Strict):
    """A track by recording (or entity) ``id``, or by its artist's MBID and exact ``title``."""

    id: str | None = Field(default=None, max_length=MAX_ID)
    artist: str | None = Field(default=None, max_length=MAX_ID)
    title: str | None = Field(default=None, max_length=MAX_TEXT)

    @model_validator(mode="after")
    def _identified(self) -> TrackItem:
        if not self.id and not (self.artist and self.title):
            raise ValueError("an item needs an id, or both an artist and a title")
        return self


class TrackBatch(_Strict):
    items: list[TrackItem] = Field(min_length=1, max_length=MAX_ITEMS)


class ArtistBatch(_Strict):
    items: list[ArtistItem] = Field(min_length=1, max_length=MAX_ITEMS)


class AlbumBatch(_Strict):
    items: list[AlbumItem] = Field(min_length=1, max_length=MAX_ITEMS)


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
    entries = dict(zip(rows, _artists(db, list(rows.values()), version)))
    results = []
    for item in items:
        key = _key(item.id)
        row = rows.get(key)
        match = None if row is None else (normalize_name(item.name), row["mbid"]) in names
        results.append(_result(item.id, entries.get(key), name_match=match))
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
    # One entry per found item rather than per album: two items may hold different copies.
    found = [(index, rows[key], item.release_mbid) for index, item in enumerate(items)
             if (key := _key(item.id)) in rows]
    entries = dict(zip((index for index, _, _ in found),
                       _albums(db, [row for _, row, _ in found], version,
                               [release for _, _, release in found])))
    results = []
    for index, item in enumerate(items):
        row = rows.get(_key(item.id))
        title_match = artist_match = None
        if row is not None:
            title_match = normalize_name(item.title) == row["title_norm"]
            artist_match = (normalize_name(item.artist), row["artist_mbid"]) in names
        results.append(_result(item.id, entries.get(index), title_match=title_match,
                               artist_match=artist_match))
    return {"catalog_version": version, "results": results}


def tracks(db: sqlite3.Connection, items: list[TrackItem]) -> dict:
    """Each item by id when it has one, else by artist and exact title.

    An item found by id also says whether the title and artist the client holds agree
    with the catalog's; one found by name agrees by construction, so says nothing.
    """
    results = []
    for item in items:
        by_id = bool(item.id)
        entry = (get_track(db, item.id) if by_id else find_track(db, item.artist, item.title)
                 ) or not_found()
        title_match = artist_match = None
        if by_id and entry["status"] == "found":
            profile = entry["profile"]
            if item.title is not None:
                title_match = normalize_name(item.title) == normalize_name(profile["track"])
            if item.artist is not None:
                artist_match = _key(item.artist) == profile["artist_mbid"]
        results.append({"id": item.id or None, **entry, "title_match": title_match,
                        "artist_match": artist_match})
    return {"catalog_version": _version(db), "results": results}
