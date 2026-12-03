"""Artist resolution over the read-only catalog.

Exact matches pool primary names and aliases, so that "Bowie" can reach the
artist who carries it as an alias; only without any exact match is full-text
search used, and its results are only ever suggestions. Among several exact
matches one wins outright only when it has ten times the release groups of the
next.
"""
from __future__ import annotations

import json
import sqlite3

from src.common.names import normalize_name

DOMINANCE = 10
MAX_ALTERNATIVES = 10
FTS_CANDIDATES = 50
COLUMNS = ("a.mbid, a.name, a.disambiguation, a.country, a.begin_date, a.end_date, "
           "a.rg_count, a.local_priority, a.profile_json, a.facets_json")


def _rows(db: sqlite3.Connection, sql: str, parameters: list) -> list[sqlite3.Row]:
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor.execute(sql, parameters).fetchall()


def _alternative(row: sqlite3.Row) -> dict:
    return {"id": row["mbid"], "name": row["name"], "country": row["country"],
            "begin": row["begin_date"], "end": row["end_date"],
            "disambiguation": row["disambiguation"]}


def _envelope(status: str, db: sqlite3.Connection | None = None, row: sqlite3.Row | None = None,
              others: list[sqlite3.Row] | None = None) -> dict:
    meta = profile = None
    if row is not None:
        version = db.execute("SELECT value FROM meta WHERE key='catalog_version'").fetchone()[0]
        profile = json.loads(row["profile_json"])
        meta = {"id": row["mbid"], "catalog_version": version,
                "local_priority": bool(row["local_priority"]),
                "facets": json.loads(row["facets_json"])}
    return {"status": status, "profile": profile, "meta": meta,
            "alternatives": [_alternative(r) for r in (others or [])[:MAX_ALTERNATIVES]]}


def not_found() -> dict:
    return _envelope("not_found")


def get_by_id(db: sqlite3.Connection, mbid: str) -> dict | None:
    rows = _rows(db, f"SELECT {COLUMNS} FROM artists a WHERE a.mbid=?", [mbid.strip().lower()])
    return _envelope("found", db, rows[0]) if rows else None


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
            return _envelope("found", db, first, others)
        return _envelope("ambiguous", others=matches)
    suggestions = _search(db, name)
    return _envelope("ambiguous", others=suggestions) if suggestions else not_found()
