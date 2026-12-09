"""Facet coverage of a catalogue, and the drops that stop a publication.

Coverage counts, per table and facet, the entities publishing a non-empty value.
The builder stores it in ``meta``; catalogues published before that are measured
from their tables.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Callable, Sequence

from src.common.mbid import mbid_text
from src.merge.facets import EARLIEST_RECORDING, _year

META_KEY = "coverage"
MAX_DROP = 0.02
# Smaller facets swing too much for a share to mean anything.
FLOOR = 1_000


def _present(values: dict[str, object]) -> set[str]:
    return {facet for facet, value in values.items() if value}


def artist_facets(row: dict, profile: dict) -> set[str]:
    return _present({
        "origin.country": profile["origin"]["country"], "origin.city": profile["origin"]["city"],
        "era": profile["era"]["active_decades"], "era.peak": profile["era"]["peak_era"],
        "genres": profile["genres"], "scene": profile["scene"], "mood": profile["mood"],
        "labels": profile["labels"], "language": profile["language"],
        "rhythm": profile["rhythm"]["tempo_profile"] or profile["rhythm"]["feel"],
        "sonic_traits": profile["sonic_traits"], "sonic_peers": profile["sonic_peers"]})


def album_facets(row: dict, profile: dict) -> set[str]:
    editions = profile["editions"]
    year = _year(row["first_date"])
    return _present({
        "genres": profile["genres"],
        # The decade is read from the first date, which is not part of the profile.
        "decade": year is not None and year >= EARLIEST_RECORDING,
        "editions": editions,
        "discogs_master_id": any(edition["discogs_master_id"] for edition in editions),
        # The album's labels are those of its first edition.
        "labels": editions and editions[0]["labels"],
        "track_count": profile["track_count"] is not None})


def track_facets(row: dict, profile: dict) -> set[str]:
    audio = dict(profile["audio"])
    moods = audio.pop("moods")
    return _present({
        "genres": profile["genres"], "audio.moods": moods,
        "audio": any(value is not None for value in audio.values()),
        "artist_mbid": profile["artist_mbid"],
        "release_group_mbid": profile["release_group_mbid"]})


# Per table, the columns its rule reads and the rule.
TABLES: dict[str, tuple[tuple[str, ...], Callable[[dict, dict], set[str]]]] = {
    "artists": (("profile_json",), artist_facets),
    "albums": (("first_date", "profile_json"), album_facets),
    "tracks": (("profile_json",), track_facets),
}


def recording_counts(db: sqlite3.Connection) -> dict[str, int]:
    """How many recordings a catalogue holds, with an album and with a duration.

    Empty without a ``recordings`` table or without rows in it, so a catalogue that has
    none carries no recording coverage for the next build to be compared against.
    """
    present = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "recordings" not in present:
        return {}
    total, with_duration = db.execute("SELECT count(*), count(length_ms) FROM recordings").fetchone()
    if not total:
        return {}
    with_album = 0
    if "albums" in present:
        # The recordings store their group as 16 bytes; albums keep it as text.
        db.create_function("mbid_text", 1, mbid_text, deterministic=True)
        with_album = db.execute("""SELECT count(*) FROM recordings r
                                   JOIN albums a ON a.rg_mbid = mbid_text(r.rg_mbid)""").fetchone()[0]
    return {"recordings": total, "recordings_with_album": with_album,
            "recordings_with_duration": with_duration}


def measure(db: sqlite3.Connection) -> dict[str, int]:
    """Count the tables of a catalogue, one row at a time."""
    present = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    counts: Counter[str] = Counter()
    for table, (columns, published) in TABLES.items():
        if table not in present:
            continue
        for values in db.execute(f"SELECT {', '.join(columns)} FROM {table}"):
            row = dict(zip(columns, values))
            counts.update(f"{table}.{facet}"
                          for facet in published(row, json.loads(row["profile_json"])))
    return {**counts, **recording_counts(db)}


def of(catalog: Path) -> dict[str, int]:
    """The stored coverage of a published catalogue, else measured from it."""
    db = sqlite3.connect(Path(catalog).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        stored = db.execute("SELECT value FROM meta WHERE key=?", [META_KEY]).fetchone()
        return json.loads(stored[0]) if stored else measure(db)
    finally:
        db.close()


def regressions(old: dict[str, int], new: dict[str, int], *, max_drop: float = MAX_DROP,
                floor: int = FLOOR, allow: Sequence[str] = ()) -> list[str]:
    """Facets of ``floor`` entities or more that lost more than ``max_drop`` of them."""
    return sorted(facet for facet, before in old.items()
                  if before >= floor and facet not in allow
                  and before - new.get(facet, 0) > before * max_drop)
