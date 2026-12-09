"""Signals and external identifiers of the catalog, read for ``meta``.

Both live in tables a catalog built before them does not have, and an entity without
evidence has no row: every function answers "nothing" then, and ``meta`` simply has no
``signals`` or ``external_ids`` key (never an empty object, never a zero).
"""
from __future__ import annotations

import json
import sqlite3
from typing import Literal, Sequence

from src.common.mbid import mbid_key, mbid_text
from src.service.db import _has_table, _key, _marks, _rows

Kind = Literal["artist", "album", "recording"]
RELEASE_SOURCE = "musicbrainz_release"


def _keys(keys: Sequence[str]) -> list[bytes | str]:
    return sorted({mbid_key(_key(key)) for key in keys}, key=repr)


def signals_many(db: sqlite3.Connection, kind: Kind, keys: Sequence[str]) -> dict[str, dict]:
    """The signals of each of ``keys`` that has any, by identifier."""
    if not keys or not _has_table(db, "signals"):
        return {}
    wanted = _keys(keys)
    return {mbid_text(row["mbid"]): json.loads(row["signals_json"]) for row in _rows(
        db, f"SELECT mbid, signals_json FROM signals WHERE kind=? AND mbid IN ({_marks(wanted)})",
        [kind, *wanted])}


def external_ids_many(db: sqlite3.Connection, keys: Sequence[str]) -> dict[str, dict]:
    """The external identifiers of each of ``keys`` that has any, by MBID."""
    if not keys or not _has_table(db, "external_ids"):
        return {}
    wanted = _keys(keys)
    return {mbid_text(row["mbid"]): json.loads(row["ids_json"]) for row in _rows(
        db, f"SELECT mbid, ids_json FROM external_ids WHERE mbid IN ({_marks(wanted)})", wanted)}


def signals_for(db: sqlite3.Connection, kind: Kind, key: str) -> dict[str, dict] | None:
    """The signals of one entity, or ``None`` when it has none."""
    return signals_many(db, kind, [key]).get(mbid_text(mbid_key(_key(key))))


def external_ids_for(db: sqlite3.Connection, mbid: str) -> dict | None:
    return external_ids_many(db, [mbid]).get(mbid_text(mbid_key(_key(mbid))))


def recording_signals(db: sqlite3.Connection, recording_mbid: str,
                      appearances: int | None = None) -> dict[str, dict] | None:
    """A recording's signals: the table's, and ``appearances`` from its own row."""
    found = dict(signals_for(db, "recording", recording_mbid) or {})
    if appearances:
        found["appearances"] = {"value": appearances, "source": RELEASE_SOURCE}
    return found or None


def attach(meta: dict, signals: dict | None = None, external_ids: dict | None = None) -> None:
    """Put what exists in ``meta``; nothing is added for what does not."""
    if signals:
        meta["signals"] = signals
    if external_ids:
        meta["external_ids"] = external_ids
