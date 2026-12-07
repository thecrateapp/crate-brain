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
from src.common.mbid import mbid_key, mbid_text
from src.common.names import normalize_name
from src.dataset.schema import TrackProfile
from src.service import facets
from src.service.db import _has_table, _key, _marks, _rows
from src.service.signals import attach, external_ids_many, recording_signals, signals_many

DOMINANCE = 10
MAX_ALTERNATIVES = 10
FTS_CANDIDATES = 50
COLUMNS = ("a.mbid, a.name, a.disambiguation, a.country, a.begin_date, a.end_date, "
           "a.rg_count, a.local_priority, a.profile_json, a.facets_json")
ALBUM_COLUMNS = "rg_mbid, first_date, official, profile_json, facets_json"
TRACK_COLUMNS = "entity_id, profile_json, facets_json"
RECORDING_COLUMNS = ("recording_mbid, artist_mbid, title, release_mbid, rg_mbid, track_number, "
                     "disc_number, length_ms, genres_json, appearances")
# The sources a recording's facets name: the release it was found on and its tags.
RELEASE_SOURCE = "musicbrainz_release"
GENRE_SOURCE = "musicbrainz_release_group"
NO_AUDIO = {key: None for key in ("bpm", "key", "scale", "energy", "danceability", "valence",
                                  "acousticness", "instrumentalness", "loudness",
                                  "dynamic_range")} | {"moods": []}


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
    mbids = [row["mbid"] for row in rows]
    found, ids = signals_many(db, "artist", mbids), external_ids_many(db, mbids)
    for row, entry in zip(rows, entries):
        attach(entry["meta"], found.get(row["mbid"]), ids.get(row["mbid"]))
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
    found = signals_many(db, "album", [row["rg_mbid"] for row in rows])
    for row, entry in zip(rows, entries):
        attach(entry["meta"], found.get(row["rg_mbid"]))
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


def _recording_profile(db: sqlite3.Connection, row: sqlite3.Row) -> dict:
    """The validated :class:`TrackProfile` of a recording, which no library has analysed."""
    artist_mbid, rg_mbid = mbid_text(row["artist_mbid"]), mbid_text(row["rg_mbid"])
    artist = _rows(db, "SELECT name FROM artists WHERE mbid=?", [artist_mbid])
    album = (_rows(db, "SELECT profile_json FROM albums WHERE rg_mbid=?", [rg_mbid])
             if rg_mbid else [])
    length, recording = row["length_ms"], mbid_text(row["recording_mbid"])
    profile = TrackProfile.model_validate({
        "entity_id": recording, "track": row["title"], "recording_mbid": recording,
        "release_mbid": mbid_text(row["release_mbid"]), "release_group_mbid": rg_mbid,
        "album": json.loads(album[0]["profile_json"])["album"] if album else None,
        "artist": artist[0]["name"] if artist else "", "artist_mbid": artist_mbid,
        "track_number": row["track_number"], "disc_number": row["disc_number"],
        "duration_seconds": length / 1000 if length is not None else None,
        "genres": json.loads(row["genres_json"] or "[]"), "raw_genres": [],
        "audio": NO_AUDIO, "confidence": "high" if artist_mbid else "medium"})
    return profile.model_dump(mode="json")


def _recording_facets(profile: dict) -> dict:
    """Source and confidence of each non-empty facet a recording row supports."""
    found = {}
    if profile["release_group_mbid"]:
        found["release_group_mbid"] = {"sources": [RELEASE_SOURCE], "confidence": "high"}
    if profile["genres"]:
        found["genres"] = {"sources": [GENRE_SOURCE], "confidence": "medium"}
    return found


def _recording_entry(db: sqlite3.Connection, row: sqlite3.Row) -> dict:
    profile = _recording_profile(db, row)
    meta = {"id": profile["entity_id"], "catalog_version": _version(db),
            "facets": _recording_facets(profile)}
    attach(meta, recording_signals(db, profile["entity_id"], row["appearances"]))
    if facets.available(db):
        meta["facet_values"] = facets.for_track(db, {"profile_json": json.dumps(profile)})
    return _envelope("found", profile, meta)


def _recording(db: sqlite3.Connection, key: str) -> dict | None:
    """A MusicBrainz recording served as a track; ``None`` in a catalog without them."""
    if not _has_table(db, "recordings"):
        return None
    rows = _rows(db, f"SELECT {RECORDING_COLUMNS} FROM recordings WHERE recording_mbid=? LIMIT 1",
                 [mbid_key(_key(key))])
    return _recording_entry(db, rows[0]) if rows else None


def _recording_alternatives(db: sqlite3.Connection, rows: Sequence[sqlite3.Row]) -> list[dict]:
    groups = sorted({mbid_text(row["rg_mbid"]) for row in rows if row["rg_mbid"] is not None})
    albums = {row["rg_mbid"]: row for row in _rows(
        db, f"SELECT rg_mbid, first_date, profile_json FROM albums "
            f"WHERE rg_mbid IN ({_marks(groups)})", groups)} if groups else {}
    found = []
    for row in rows:
        album = albums.get(mbid_text(row["rg_mbid"]))
        found.append({"id": mbid_text(row["recording_mbid"]), "title": row["title"],
                      "album": json.loads(album["profile_json"])["album"] if album else None,
                      "first_date": album["first_date"] if album else None})
    return found


def find_track(db: sqlite3.Connection, artist_id: str, title: str) -> dict:
    """The artist's recording with exactly this normalised title; candidates if several.

    The most widely released come first, so the candidates read from the likeliest down.
    """
    if not _has_table(db, "recordings"):
        return not_found()
    rows = _rows(db, f"""
      SELECT {RECORDING_COLUMNS} FROM recordings WHERE artist_mbid=? AND title_norm=?
      ORDER BY appearances DESC, recording_mbid LIMIT ?
    """, [mbid_key(_key(artist_id)), normalize_name(title), MAX_ALTERNATIVES])
    if not rows:
        return not_found()
    if len(rows) == 1:
        return _recording_entry(db, rows[0])
    return _envelope("ambiguous", alternatives=_recording_alternatives(db, rows))


def _library_signals(db: sqlite3.Connection, profile: dict) -> dict | None:
    """The signals of a library track that is also a MusicBrainz recording."""
    recording = profile.get("recording_mbid")
    if not recording:
        return None
    appearances = None
    if _has_table(db, "recordings"):
        rows = _rows(db, "SELECT appearances FROM recordings WHERE recording_mbid=?",
                     [mbid_key(_key(recording))])
        appearances = rows[0]["appearances"] if rows else None
    return recording_signals(db, recording, appearances)


def get_track(db: sqlite3.Connection, key: str) -> dict | None:
    """A library track by its entity ID, else by its recording MBID, else a recording.

    The library row wins when both exist: only it carries an audio analysis.
    """
    if _has_table(db, "tracks"):
        for column in ("entity_id", "recording_mbid"):
            rows = _rows(db, f"SELECT {TRACK_COLUMNS} FROM tracks WHERE {column}=? LIMIT 1",
                         [_key(key)])
            if rows:
                entry = _entry(rows[0], rows[0]["entity_id"], _version(db))
                attach(entry["meta"], _library_signals(db, entry["profile"]))
                if facets.available(db):
                    entry["meta"]["facet_values"] = facets.for_track(db, rows[0])
                return _envelope("found", **entry)
    return _recording(db, key)
