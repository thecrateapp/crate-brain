"""Artist resolution and album and track lookups over the read-only catalog.

Exact artist matches pool primary names and aliases, so that "Bowie" can reach
the artist who carries it as an alias; only without any exact match is full-text
search used, and its results are only ever suggestions. Among several exact
matches one wins outright only when it has ten times the release groups of the
next.

An album is found by title only when its artist has a single album with it;
several are only ever candidates. Catalogs published before albums and tracks
existed have neither, so every such lookup finds nothing in them.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Sequence

from src.common.album_order import ALBUM_ORDER
from src.common.names import normalize_name
from src.service import facets
from src.service.db import _has_table, _key, _rows

DOMINANCE = 10
MAX_ALTERNATIVES = 10
FTS_CANDIDATES = 50
COLUMNS = ("a.mbid, a.name, a.disambiguation, a.country, a.begin_date, a.end_date, "
           "a.rg_count, a.local_priority, a.profile_json, a.facets_json")
ALBUM_COLUMNS = "rg_mbid, first_date, official, profile_json, facets_json"
TRACK_COLUMNS = "entity_id, profile_json, facets_json"


def _version(db: sqlite3.Connection) -> str:
    return db.execute("SELECT value FROM meta WHERE key='catalog_version'").fetchone()[0]


def _envelope(status: str, profile: dict | None = None, meta: dict | None = None,
              alternatives: list[dict] | None = None) -> dict:
    return {"status": status, "profile": profile, "meta": meta,
            "alternatives": (alternatives or [])[:MAX_ALTERNATIVES]}


def _entry(row: sqlite3.Row, entity_id: str, version: str, **extra: object) -> dict:
    """The profile of one row and, apart from it, its identity and provenance."""
    return {"profile": json.loads(row["profile_json"]),
            "meta": {"id": entity_id, "catalog_version": version, **extra,
                     "facets": json.loads(row["facets_json"])}}


def not_found() -> dict:
    return _envelope("not_found")


def _alternative(row: sqlite3.Row) -> dict:
    return {"id": row["mbid"], "name": row["name"], "country": row["country"],
            "begin": row["begin_date"], "end": row["end_date"],
            "disambiguation": row["disambiguation"]}


def _artists(db: sqlite3.Connection, rows: Sequence[sqlite3.Row], version: str) -> list[dict]:
    """The entries of some artist rows, in order."""
    entries = [_entry(row, row["mbid"], version, local_priority=bool(row["local_priority"]))
               for row in rows]
    if facets.available(db):
        values = facets.for_artists(db, rows)
        for row, entry in zip(rows, entries):
            entry["meta"]["facet_values"] = values[row["mbid"]]
    return entries


def _artist(status: str, db: sqlite3.Connection, row: sqlite3.Row,
            others: list[sqlite3.Row] | None = None) -> dict:
    entry, = _artists(db, [row], _version(db))
    return _envelope(status, **entry, alternatives=[_alternative(r) for r in others or []])


def get_by_id(db: sqlite3.Connection, mbid: str) -> dict | None:
    rows = _rows(db, f"SELECT {COLUMNS} FROM artists a WHERE a.mbid=?", [_key(mbid)])
    return _artist("found", db, rows[0]) if rows else None


def _exact(db: sqlite3.Connection, name: str) -> list[sqlite3.Row]:
    return _rows(db, f"""
      SELECT {COLUMNS} FROM artists a
      WHERE a.mbid IN (SELECT mbid FROM names WHERE name_norm=?)
      ORDER BY a.rg_count DESC, a.local_priority DESC, a.mbid LIMIT ?
    """, [name, MAX_ALTERNATIVES + 1])


def _search(db: sqlite3.Connection, name: str) -> list[sqlite3.Row]:
    # Every token is quoted, so user input is never read as FTS5 syntax.
    tokens = [t for t in name.split() if any(char.isalnum() for char in t)]
    if not tokens:
        return []
    match = " ".join('"' + token.replace('"', '""') + '"' for token in tokens)
    # names_fts was filled in popularity order, so rowid order is a cheap ranking.
    return _rows(db, f"""
      SELECT {COLUMNS} FROM artists a
      WHERE a.mbid IN (SELECT mbid FROM names_fts WHERE names_fts MATCH ?
                       ORDER BY rowid LIMIT ?)
      ORDER BY a.rg_count DESC, a.local_priority DESC, a.mbid LIMIT ?
    """, [match, FTS_CANDIDATES, MAX_ALTERNATIVES])


def resolve(db: sqlite3.Connection, query: str) -> dict:
    name = normalize_name(query)
    matches = _exact(db, name)
    if matches:
        first, others = matches[0], matches[1:]
        if not others or first["rg_count"] >= DOMINANCE * max(others[0]["rg_count"], 1):
            return _artist("found", db, first, others)
        return _envelope("ambiguous", alternatives=[_alternative(r) for r in matches])
    suggestions = [_alternative(r) for r in _search(db, name)]
    return _envelope("ambiguous", alternatives=suggestions) if suggestions else not_found()


def _official(row: sqlite3.Row) -> bool | None:
    # NULL: the catalog was built without a release source.
    return None if row["official"] is None else bool(row["official"])


def _albums(db: sqlite3.Connection, rows: Sequence[sqlite3.Row], version: str,
            releases: Sequence[str | None] | None = None) -> list[dict]:
    """The entries of some album rows, in order; ``releases`` are the caller's copies."""
    entries = [_entry(row, row["rg_mbid"], version, first_date=row["first_date"],
                      official=_official(row)) for row in rows]
    if facets.available(db):
        values = facets.for_albums(db, list(zip(rows, releases or [None] * len(rows))))
        for entry, found in zip(entries, values):
            entry["meta"]["facet_values"] = found
    return entries


def _album(db: sqlite3.Connection, row: sqlite3.Row) -> dict:
    entry, = _albums(db, [row], _version(db))
    return _envelope("found", **entry)


def _album_alternative(row: sqlite3.Row) -> dict:
    profile = json.loads(row["profile_json"])
    return {"id": row["rg_mbid"], "album": profile["album"], "artist": profile["artist"],
            "primary_type": profile["primary_type"],
            "secondary_types": profile["secondary_types"],
            "first_date": row["first_date"], "official": _official(row)}


def get_album(db: sqlite3.Connection, rg_mbid: str) -> dict | None:
    if not _has_table(db, "albums"):
        return None
    rows = _rows(db, f"SELECT {ALBUM_COLUMNS} FROM albums WHERE rg_mbid=?", [_key(rg_mbid)])
    return _album(db, rows[0]) if rows else None


def find_album(db: sqlite3.Connection, artist_id: str, title: str) -> dict:
    """The artist's album with exactly this normalised title; candidates if several."""
    if not _has_table(db, "albums"):
        return not_found()
    rows = _rows(db, f"""
      SELECT {ALBUM_COLUMNS} FROM albums WHERE title_norm=? AND artist_mbid=?
      ORDER BY {ALBUM_ORDER} LIMIT ?
    """, [normalize_name(title), _key(artist_id), MAX_ALTERNATIVES])
    if not rows:
        return not_found()
    if len(rows) == 1:
        return _album(db, rows[0])
    return _envelope("ambiguous", alternatives=[_album_alternative(r) for r in rows])


def artist_albums(db: sqlite3.Connection, artist_id: str, limit: int, offset: int) -> dict | None:
    """One page of a known artist's albums by first date; None for an unknown artist."""
    key = _key(artist_id)
    if db.execute("SELECT 1 FROM artists WHERE mbid=?", [key]).fetchone() is None:
        return None
    version = _version(db)
    total, rows = 0, []
    if _has_table(db, "albums"):
        total = db.execute("SELECT count(*) FROM albums WHERE artist_mbid=?", [key]).fetchone()[0]
        rows = _rows(db, f"""
          SELECT {ALBUM_COLUMNS} FROM albums WHERE artist_mbid=?
          ORDER BY {ALBUM_ORDER} LIMIT ? OFFSET ?
        """, [key, limit, offset])
    return {**_envelope("found", meta={"id": key, "catalog_version": version}),
            "total": total, "limit": limit, "offset": offset,
            "albums": _albums(db, rows, version)}


def get_track(db: sqlite3.Connection, key: str) -> dict | None:
    """A library track by its entity ID, else by its recording MBID."""
    if not _has_table(db, "tracks"):
        return None
    for column in ("entity_id", "recording_mbid"):
        rows = _rows(db, f"SELECT {TRACK_COLUMNS} FROM tracks WHERE {column}=? LIMIT 1",
                     [_key(key)])
        if rows:
            entry = _entry(rows[0], rows[0]["entity_id"], _version(db))
            if facets.available(db):
                entry["meta"]["facet_values"] = facets.for_track(db, rows[0])
            return _envelope("found", **entry)
    return None
