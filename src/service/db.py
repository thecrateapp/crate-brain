"""Small helpers over the read-only SQLite catalog, shared by the lookups."""
from __future__ import annotations

import sqlite3


def _rows(db: sqlite3.Connection, sql: str, parameters: list) -> list[sqlite3.Row]:
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor.execute(sql, parameters).fetchall()


def _key(identifier: str) -> str:
    return identifier.strip().lower()


def _has_table(db: sqlite3.Connection, table: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      [table]).fetchone() is not None


def _marks(values: list) -> str:
    return ",".join("?" * len(values))
