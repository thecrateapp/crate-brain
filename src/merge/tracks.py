"""Track profiles: one per recording the local library holds.

The artist comes from the library's own identity rules
(:func:`src.merge.evidence._local_identities`): ``artist_mbid`` is the identity's
MBID, ``None`` for a ``local:<entity_uid>`` or a track without a library artist. A name
match, of the library artist to MusicBrainz or of the track to the library artist
ignoring case and outer spaces, forces low confidence. A placeholder MBID is no
identity: such a track has neither artist key nor ``artist_mbid``.
``release_group_mbid`` comes only from MusicBrainz's release with the track's
``release_mbid``, never from titles. Genres are read with the catalog taxonomy and
moods with the rule for artists' local audio; entity IDs and the confidence rule
are those of the entity profile builder. Each non-empty facet keeps its sources and
confidence.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Iterator

import duckdb

from src.dataset.schema import TrackProfile
from src.etl import extract_local_library
from src.etl.extract_local_library import GENRE_SEPARATORS
from src.etl.snapshot import SourceError, part_paths
from src.merge.albums import RELEASE_SOURCE
from src.merge.build_music_entity_profiles import genre_values, track_confidence, track_profile
from src.merge.evidence import (MEMORY_LIMIT, THREADS, _completed, _local_identities,
                                _placeholders, _register, genre_vocabulary)
from src.merge.facets import SOURCE_NAMES, _entry, audio_moods
from src.merge.genre_normalizer import unique_genres
from src.merge.taxonomy import Taxonomy

LIBRARY_SOURCE = SOURCE_NAMES["local_library"]
AUDIO_SOURCE = "local_audio"

_TRACKS = """
SELECT t.*, i.artist_key, i.match, r.rg_mbid
FROM local_library__tracks t
LEFT JOIN (SELECT * FROM local_identity
           WHERE artist_key NOT IN (SELECT mbid FROM placeholders)) i
  ON i.local_id = t.artist_local_id
LEFT JOIN track_releases r ON r.release_mbid = t.release_mbid
ORDER BY t.local_id
"""


def check_tracks(root: Path) -> None:
    """Fail on a library extracted before it had tracks; a snapshot without one is fine."""
    source = extract_local_library.SOURCE
    if _completed(root, source) and not part_paths(root, source, "tracks"):
        raise SourceError(
            f"{source} under {root} has no tracks table: it was extracted by an older "
            f"extractor; re-extract {source} into a new snapshot directory")


def _aggregate(db: duckdb.DuckDBPyConnection) -> None:
    """Create ``local_identity`` and ``track_releases``, the release groups the library needs."""
    _placeholders(db)
    _local_identities(db)
    db.execute("""
      CREATE TABLE track_releases AS
        SELECT release_mbid, min(rg_mbid) AS rg_mbid FROM mb_release__releases
        WHERE rg_mbid IS NOT NULL
          AND release_mbid IN (SELECT release_mbid FROM local_library__tracks)
        GROUP BY release_mbid""")


def _mood_scores(mood_json: str | None) -> dict[str, float]:
    """The numeric scores of a track's mood analysis; anything else carries no score."""
    value = json.loads(mood_json) if mood_json else None
    if not isinstance(value, dict):
        return {}
    scores = {}
    for mood, score in value.items():
        if isinstance(score, bool):
            continue
        try:
            scores[mood] = float(score)
        except (TypeError, ValueError):
            continue
    return scores


def _facets(profile: TrackProfile, name_match: bool, release_from_album: bool) -> dict:
    """Sources and confidence of each non-empty facet."""
    facets: dict[str, dict] = {}
    if profile.genres:
        facets["genres"] = _entry([LIBRARY_SOURCE], "medium")
    features = profile.audio.model_dump()
    if features.pop("moods"):
        facets["audio.moods"] = _entry([AUDIO_SOURCE], "high")
    if any(value is not None for value in features.values()):
        facets["audio"] = _entry([AUDIO_SOURCE], "high")
    if profile.artist_mbid:
        facets["artist_mbid"] = (_entry([LIBRARY_SOURCE, "name_match"], "low") if name_match
                                 else _entry([LIBRARY_SOURCE], "high"))
    if profile.release_group_mbid:
        # The album's release ID may name another edition than the track's own would.
        facets["release_group_mbid"] = (
            _entry([RELEASE_SOURCE, "album_release_id"], "medium") if release_from_album
            else _entry([RELEASE_SOURCE, "track_release_id"], "high"))
    return facets


def build_track(row: dict, taxonomy: Taxonomy) -> tuple[TrackProfile, dict]:
    """The track's profile and the provenance of each non-empty facet."""
    artist_mbid = row["artist_key"] if row["match"] in ("mbid", "name") else None
    # Either the library artist was matched to MusicBrainz by name, or the track to
    # the library artist ignoring case and outer spaces.
    name_match = row["match"] == "name" or bool(row["artist_by_normalised_name"])
    confidence = ("low" if name_match
                  else track_confidence(row["recording_mbid"], artist_mbid))
    raw_genres = genre_values(row["genre"])
    parts = [part.strip() for value in raw_genres
             for part in GENRE_SEPARATORS.split(value) if part.strip()]
    profile = track_profile(
        row, artist_mbid=artist_mbid, release_group_mbid=row["rg_mbid"],
        genres=unique_genres(parts, taxonomy), raw_genres=raw_genres,
        moods=audio_moods(_mood_scores(row["mood_json"])), confidence=confidence)
    return profile, _facets(profile, name_match, bool(row["release_mbid_from_album"]))


def iter_track_rows(root: Path, taxonomy: Taxonomy | None = None, work_dir: Path | None = None
                    ) -> Iterator[tuple[str | None, TrackProfile, dict]]:
    """Yield ``(artist_key, profile, facets)`` per library track, one per ``entity_id``.

    Tracks without a title or an artist name give none. The work database and its
    spill files live in a temporary directory under ``work_dir``.
    """
    root = Path(root)
    check_tracks(root)
    taxonomy = taxonomy or Taxonomy(genre_vocabulary(root))
    with tempfile.TemporaryDirectory(prefix="tracks-", dir=work_dir) as work:
        db = duckdb.connect(str(Path(work) / "tracks.duckdb"), config={
            "memory_limit": MEMORY_LIMIT, "preserve_insertion_order": False,
            "threads": THREADS, "temp_directory": str(Path(work) / "spill")})
        try:
            _register(db, root)
            _aggregate(db)
            # The query keeps one row per raw ID; lower-casing the IDs can still collide.
            seen: set[str] = set()
            for batch in db.execute(_TRACKS).to_arrow_reader(5_000):
                for row in batch.to_pylist():
                    if not row["title"] or not row["artist"]:
                        continue
                    profile, facets = build_track(row, taxonomy)
                    if profile.entity_id not in seen:
                        seen.add(profile.entity_id)
                        yield row["artist_key"], profile, facets
        finally:
            db.close()


def iter_tracks(root: Path) -> Iterator[TrackProfile]:
    """Yield one :class:`TrackProfile` per library track of the snapshot."""
    for _, profile, _ in iter_track_rows(root):
        yield profile
