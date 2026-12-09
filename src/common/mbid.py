"""MusicBrainz identifiers as the 16-byte keys the recordings table stores.

A UUID takes 36 characters as text and 16 as bytes; over 36.8M recordings with four
identifiers each, that is the difference between a 12 GB table and a 7 GB one. Anything
that is not a canonical UUID (fixtures, a ``local:`` identifier) stays text, which SQLite
keeps apart from blobs, so a lookup must always go through :func:`mbid_key`.
"""
from __future__ import annotations

import re
import uuid

_CANONICAL = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def mbid_key(value: str | None) -> bytes | str | None:
    """The 16-byte key of a canonical UUID; any other value unchanged."""
    if value is not None and _CANONICAL.fullmatch(value):
        return uuid.UUID(value).bytes
    return value


def mbid_text(key: bytes | str | None) -> str | None:
    """The identifier a key stands for, in its canonical lower-case text form."""
    if isinstance(key, (bytes, bytearray, memoryview)):
        return str(uuid.UUID(bytes=bytes(key)))
    return key
