"""Small helpers for hash-based snapshot diffs without retaining a dump in RAM."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any


def content_hash(value: Any) -> str:
    """Stable SHA-256 for JSON-compatible normalized entity payloads."""
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def existing_hashes(db, table: str, source: str, entity_ids: Iterable[str]) -> dict[str, str]:
    """Fetch only hashes for the current batch (never materialize the full index)."""
    ids = list(dict.fromkeys(entity_ids))
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = db.execute(
        f"SELECT entity_id, content_hash FROM {table} "
        f"WHERE source=? AND entity_id IN ({placeholders})", [source, *ids]
    ).fetchall()
    return {str(entity_id): digest for entity_id, digest in rows}


def upsert_hashes(db, table: str, source: str, records: Iterable[tuple[str, str]]) -> None:
    rows = [(source, entity_id, digest) for entity_id, digest in records]
    if rows:
        db.executemany(
            f"INSERT OR REPLACE INTO {table}(source,entity_id,content_hash,updated_at) "
            "VALUES (?, ?, ?, current_timestamp)", rows
        )
