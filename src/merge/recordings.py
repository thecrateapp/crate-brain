"""Recording profiles: one row per MusicBrainz recording on an official release.

The artist is the first one credited on the recording itself (the extractor falls back to
the track's credit), so a compilation credited to Various Artists still gives every track
its real artist. A recording whose first artist is a placeholder or unknown to
``mb_artist``, or that has no title, gives no row and is counted. Its place is the first
of its official releases in the album edition order (:data:`albums.EDITION_SORT_KEY`, then
a tracklist, then the MBID). Genres come only from the recording's own tags, read with the
album rule; they are never inherited from the artist.

As in :mod:`src.merge.albums`, everything is built in DuckDB one slice of recordings at a
time under a memory limit; Python only receives finished rows.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Iterator, TypedDict

import duckdb
import pyarrow.parquet as pq

from src.common.names import normalize_name
from src.etl import extract_mb_release_groups, extract_mb_releases
from src.etl.snapshot import part_paths
from src.merge import albums
from src.merge.evidence import MEMORY_LIMIT, THREADS, _completed, _placeholders, _register
from src.merge.facets import pick_genres
from src.merge.releases import partitioned
from src.merge.taxonomy import Taxonomy

OUTPUT_COLUMNS = ("recording_mbid", "artist_mbid", "title", "title_norm", "release_mbid",
                  "rg_mbid", "track_number", "disc_number", "length_ms", "genres_json",
                  "appearances")
# 36.8M recordings over 8 slices would hold about 4.6M of them, with their release rows
# joined in, per slice: too much for the memory limit.
PARTITIONS = 32


class RecordingCounts(TypedDict):
    recordings: int
    recordings_with_album: int
    recordings_with_duration: int
    recordings_dropped_no_artist: int
    recordings_dropped_no_title: int


def has_recording_details(root: Path) -> bool:
    """Whether ``mb_release`` is complete and its tracks carry the recording's own title."""
    source = extract_mb_releases.SOURCE
    paths = part_paths(root, source, "tracks") if _completed(root, source) else []
    return bool(paths) and "recording_title" in pq.read_schema(paths[0]).names


def _counts_path(work: Path) -> Path:
    return Path(f"{work}.counts.json")


def last_counts(work: Path) -> RecordingCounts:
    """The counts of the last :func:`iter_recordings` run that used ``work``."""
    return json.loads(_counts_path(Path(work)).read_text())


def _write_counts(work: Path, counts: RecordingCounts) -> None:
    target = _counts_path(work)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(json.dumps(counts))
    temporary.replace(target)


def _aggregate(db: duckdb.DuckDBPyConnection, root: Path) -> None:
    """Create ``ranked``: one row per official recording with its status and place."""
    _placeholders(db)
    db.execute(albums.EDITION_SORT_KEY)
    credits = albums._ordered_view(db, root, extract_mb_release_groups.SOURCE, "credits")
    db.execute(f"""
    CREATE TABLE known_artists AS
      SELECT DISTINCT mbid FROM mb_artist__artists
      WHERE nullif(trim(name), '') IS NOT NULL AND mbid NOT IN (SELECT mbid FROM placeholders);
    -- The groups that publish an album: a title and a first credited artist that counts.
    -- The ordered first() over every credit at once ran out of memory: slice it like albums.
    {partitioned("first_credits", f'''
      SELECT rg_mbid, first(artist_mbid ORDER BY filename, file_row_number) AS artist_mbid
      FROM {credits}
      WHERE artist_mbid IS NOT NULL AND hash(rg_mbid) % {{slice}}
      GROUP BY rg_mbid''')}
    CREATE TABLE album_groups AS
      SELECT g.rg_mbid
      FROM (SELECT DISTINCT rg_mbid FROM mb_release_group__release_groups
            WHERE nullif(trim(title), '') IS NOT NULL) g
      JOIN first_credits c USING (rg_mbid)
      WHERE c.artist_mbid IN (SELECT mbid FROM known_artists);
    DROP TABLE first_credits;
    CREATE TABLE official_releases AS
      SELECT DISTINCT ON (release_mbid) release_mbid, rg_mbid,
             edition_sort_key(date) AS sort_key, coalesce(track_count, 0) > 0 AS has_tracks
      FROM mb_release__releases
      WHERE status = 'Official' AND rg_mbid IS NOT NULL AND release_mbid IS NOT NULL;
    {partitioned("ranked", f'''
      WITH joined AS (
        SELECT t.*, o.rg_mbid, o.sort_key, o.has_tracks
        FROM mb_release__tracks t JOIN official_releases o USING (release_mbid)
        WHERE t.recording_mbid IS NOT NULL AND hash(t.recording_mbid) % {{slice}})
      SELECT r.recording_mbid, r.artist_mbid, r.title, r.release_mbid, r.rg_mbid,
             r.position AS track_number, r.medium_position AS disc_number, r.length_ms,
             a.appearances, g.rg_mbid IS NOT NULL AS has_album,
             CASE WHEN r.title IS NULL THEN 'no_title'
                  WHEN k.mbid IS NULL THEN 'no_artist' ELSE 'ok' END AS status,
             CASE WHEN r.title IS NOT NULL AND k.mbid IS NOT NULL THEN r.tags_json END AS tags_json
      FROM (SELECT recording_mbid, artist_mbid, nullif(trim(recording_title), '') AS title,
                   release_mbid, rg_mbid, position, medium_position, length_ms, tags_json,
                   row_number() OVER (
                     PARTITION BY recording_mbid
                     ORDER BY sort_key ASC NULLS LAST, has_tracks DESC, release_mbid,
                              medium_position, position) AS n
            FROM joined) r
      JOIN (SELECT recording_mbid, count(DISTINCT rg_mbid) AS appearances
            FROM joined GROUP BY recording_mbid) a USING (recording_mbid)
      LEFT JOIN known_artists k ON k.mbid = r.artist_mbid
      LEFT JOIN album_groups g ON g.rg_mbid = r.rg_mbid
      WHERE r.n = 1''', PARTITIONS)}
    DROP TABLE official_releases; DROP TABLE album_groups; DROP TABLE known_artists;
    """)


def _counts(db: duckdb.DuckDBPyConnection) -> RecordingCounts:
    recordings, with_album, with_duration, no_artist, no_title = db.execute("""
      SELECT count(*) FILTER (WHERE status = 'ok'),
             count(*) FILTER (WHERE status = 'ok' AND has_album),
             count(length_ms) FILTER (WHERE status = 'ok'),
             count(*) FILTER (WHERE status = 'no_artist'),
             count(*) FILTER (WHERE status = 'no_title')
      FROM ranked""").fetchone()
    return RecordingCounts(
        recordings=recordings, recordings_with_album=with_album,
        recordings_with_duration=with_duration, recordings_dropped_no_artist=no_artist,
        recordings_dropped_no_title=no_title)


def _genres_json(tags_json: str | None, taxonomy: Taxonomy) -> str | None:
    """The recording's canonical genres, from its own tags with positive votes."""
    votes: Counter[str] = Counter()
    for name, count, _is_genre in json.loads(tags_json) if tags_json else ():
        if count and count > 0:
            votes[name] += count
    genres, _ = pick_genres({"mb_release_group": dict(votes)}, taxonomy) if votes else ([], None)
    return json.dumps(genres, ensure_ascii=False) if genres else None


def iter_recordings(root: Path, work: Path, taxonomy: Taxonomy,
                    batch_size: int = 50_000) -> Iterator[dict]:
    """Yield one row (keys :data:`OUTPUT_COLUMNS`) per publishable recording.

    ``work`` is the scratch DuckDB file, removed at the end; the counts are left next to
    it for :func:`last_counts`. A snapshot without recording details yields nothing.
    """
    root, work = Path(root), Path(work)
    work.parent.mkdir(parents=True, exist_ok=True)
    work.unlink(missing_ok=True)
    _counts_path(work).unlink(missing_ok=True)
    if not has_recording_details(root):
        _write_counts(work, RecordingCounts(
            recordings=0, recordings_with_album=0, recordings_with_duration=0,
            recordings_dropped_no_artist=0, recordings_dropped_no_title=0))
        return
    db = duckdb.connect(str(work), config={
        "memory_limit": MEMORY_LIMIT, "preserve_insertion_order": False, "threads": THREADS,
        "temp_directory": f"{work}.tmp"})
    try:
        _register(db, root)
        _aggregate(db, root)
        _write_counts(work, _counts(db))
        reader = db.execute("""
          SELECT recording_mbid, artist_mbid, title, release_mbid, rg_mbid, track_number,
                 disc_number, length_ms, tags_json, appearances
          FROM ranked WHERE status = 'ok'""").to_arrow_reader(batch_size)
        for batch in reader:
            for row in batch.to_pylist():
                tags_json = row.pop("tags_json")
                yield {**row, "title_norm": normalize_name(row["title"]),
                       "genres_json": _genres_json(tags_json, taxonomy)}
    finally:
        db.close()
        work.unlink(missing_ok=True)
