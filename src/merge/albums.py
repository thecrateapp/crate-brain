"""Album profiles: one per MusicBrainz release group, from its own tags and releases.

The album's artist is the first artist credited on the release group; groups
credited first to a placeholder (``Various Artists``, ``[unknown]``...), and those
without a title or a credited artist known to ``mb_artist``, give no album. Genres
come only from the group's own tags (D2), never from its artist. Editions are the
official releases, oldest first: a partial date counts as the end of its period
(``1971`` after ``1971-08-20``), undated releases go last.

As in :mod:`src.merge.evidence`, every list is built in DuckDB one slice of release
groups at a time under a memory limit; Python only receives finished albums.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import duckdb

from src.dataset.schema import AlbumEdition, AlbumProfile
from src.etl import extract_mb_release_groups, extract_mb_releases
from src.etl.snapshot import part_paths
from src.merge import releases
from src.merge.evidence import (MEMORY_LIMIT, THREADS, _completed, _placeholders,
                                _register)
from src.merge.facets import EARLIEST_RECORDING, SOURCE_NAMES, _entry, _year, pick_genres
from src.merge.releases import NO_LABEL_MBID, partitioned
from src.merge.taxonomy import Taxonomy

MAX_EDITIONS = 20
MAX_RAW_GENRES = 20
RELEASE_SOURCE = "musicbrainz_release"
GROUP_SOURCE = SOURCE_NAMES["mb_release_group"]
# ISO dates sort as text once a partial one is padded past any real month or day.
EDITION_SORT_KEY = r"""
CREATE OR REPLACE TEMP MACRO edition_sort_key(day) AS CASE
  WHEN regexp_full_match(day, '\d{4}') THEN day || '-99-99'
  WHEN regexp_full_match(day, '\d{4}-\d{2}') THEN day || '-99'
  ELSE day END;
"""


@dataclass(frozen=True)
class Edition:
    release_mbid: str
    date: str | None
    country: str | None
    # Tracks listed on its media; 0 when MusicBrainz has no tracklist.
    track_count: int | None
    # In the release's own order, without "[no label]" or "Not On Label" entries.
    labels: tuple[str, ...]
    # Editions with the same sort date disagree on the track count (among those with
    # a tracklist) or on the label set (among those with labels).
    tracks_disputed: bool = False
    labels_disputed: bool = False


@dataclass(frozen=True)
class AlbumEvidence:
    rg_mbid: str
    title: str
    artist_mbid: str
    artist_name: str
    primary_type: str | None
    secondary_types: tuple[str, ...]
    first_release_date: str | None
    # Tags with positive votes.
    tags: dict[str, int]
    # Set only when the group links exactly one Discogs master.
    discogs_master_id: int | None
    # Whether any of its releases is official; None without a release source.
    official: bool | None
    # Official releases by date (partial dates at the end of their period, undated
    # last), at most MAX_EDITIONS.
    editions: tuple[Edition, ...]


def _ordered_view(db: duckdb.DuckDBPyConnection, root: Path, source: str, table: str) -> str:
    """``<source>__<table>`` plus its position in the dump (file, row); returns the view."""
    name = f"ordered_{source}__{table}"
    paths = ([str(path) for path in part_paths(root, source, table)]
             if _completed(root, source) else [])
    if paths:
        # One dump record is never split across parts, so (file, row) keeps its order.
        db.read_parquet(paths, filename=True, file_row_number=True).create_view(name)
    else:
        db.execute(f"""CREATE VIEW {name} AS SELECT *, ''::VARCHAR AS filename,
                       0::BIGINT AS file_row_number FROM {source}__{table}""")
    return name


def _aggregate(db: duckdb.DuckDBPyConnection, root: Path, has_releases: bool) -> None:
    """Create ``album_rows``, one finished row per publishable release group."""
    _placeholders(db)
    releases.define_macros(db)
    db.execute(EDITION_SORT_KEY)
    credits = _ordered_view(db, root, extract_mb_release_groups.SOURCE, "credits")
    labels = _ordered_view(db, root, extract_mb_releases.SOURCE, "labels")
    official = "e.rg_mbid IS NOT NULL" if has_releases else "NULL::BOOLEAN"
    db.execute(f"""
    {partitioned("first_credits", f'''
      SELECT rg_mbid, first(artist_mbid ORDER BY filename, file_row_number) AS artist_mbid
      FROM {credits}
      WHERE artist_mbid IS NOT NULL AND hash(rg_mbid) % {{slice}}
      GROUP BY rg_mbid''')}
    CREATE TABLE artist_names AS
      SELECT mbid, min(name) AS name FROM mb_artist__artists
      WHERE nullif(trim(name), '') IS NOT NULL GROUP BY mbid;
    CREATE TABLE masters AS
      SELECT rg_mbid, min(discogs_master_id) AS discogs_master_id
      FROM mb_release_group__links WHERE discogs_master_id IS NOT NULL
      GROUP BY rg_mbid HAVING count(DISTINCT discogs_master_id) = 1;
    {partitioned("tag_lists", '''
      SELECT rg_mbid, list(struct_pack(k := tag, v := votes)) AS tags FROM (
        SELECT rg_mbid, tag, CAST(sum(votes) AS BIGINT) AS votes
        FROM mb_release_group__tags
        WHERE votes > 0 AND tag IS NOT NULL AND hash(rg_mbid) % {slice}
        GROUP BY rg_mbid, tag)
      GROUP BY rg_mbid''')}
    -- A partial date stands for the end of its period: "1971-08" after the days of August
    -- 1971, "1971" after every dated edition of 1971 and before 1972. Undated go last.
    {partitioned("official_releases", '''
      SELECT DISTINCT ON (release_mbid) release_mbid, rg_mbid, date, country, track_count,
             edition_sort_key(date) AS sort_key
      FROM mb_release__releases
      WHERE status = 'Official' AND rg_mbid IS NOT NULL AND release_mbid IS NOT NULL
        AND hash(rg_mbid) % {slice}''')}
    {partitioned("edition_labels", f'''
      SELECT release_mbid, list(name ORDER BY position) AS labels,
             list_sort(list(name)) AS label_set
      FROM (
        SELECT l.release_mbid, coalesce(l.label_name, m.name) AS name,
               min((l.filename, l.file_row_number)) AS position
        FROM {labels} l
        LEFT JOIN (SELECT mbid, min(name) AS name FROM mb_label__labels GROUP BY mbid) m
          ON m.mbid = l.label_mbid
        WHERE l.release_mbid IN (SELECT release_mbid FROM official_releases)
          AND l.label_mbid IS DISTINCT FROM '{NO_LABEL_MBID}'
          AND hash(l.release_mbid) % {{slice}}
        GROUP BY 1, 2)
      WHERE name IS NOT NULL AND NOT is_no_label(name)
      GROUP BY release_mbid''')}
    -- Editions sharing a sort date are tied. Among them, those with a tracklist and then
    -- those with labels come first, then the most frequent track count and label set;
    -- the MBID only keeps the order deterministic. A tie whose editions with a tracklist
    -- (with labels) still disagree is flagged, and lowers that facet's confidence.
    {partitioned("editions", f'''
      SELECT *,
             row_number() OVER (PARTITION BY rg_mbid
                                ORDER BY sort_key ASC NULLS LAST, has_tracks DESC,
                                         has_labels DESC, same_tracks DESC, same_labels DESC,
                                         release_mbid) AS n
      FROM (
        SELECT o.*, el.labels, coalesce(o.track_count, 0) > 0 AS has_tracks,
               el.labels IS NOT NULL AS has_labels,
               count(*) OVER (PARTITION BY o.rg_mbid, o.sort_key, o.track_count) AS same_tracks,
               count(*) OVER (PARTITION BY o.rg_mbid, o.sort_key, el.label_set) AS same_labels,
               coalesce(min(nullif(o.track_count, 0)) OVER tie
                        <> max(nullif(o.track_count, 0)) OVER tie, FALSE) AS tracks_disputed,
               coalesce(min(el.label_set) OVER tie <> max(el.label_set) OVER tie,
                        FALSE) AS labels_disputed
        FROM official_releases o LEFT JOIN edition_labels el USING (release_mbid)
        WHERE hash(o.rg_mbid) % {{slice}}
        WINDOW tie AS (PARTITION BY o.rg_mbid, o.sort_key))
      QUALIFY n <= {MAX_EDITIONS}''')}
    {partitioned("edition_lists", '''
      SELECT rg_mbid,
             list(struct_pack(r := release_mbid, d := date, c := country, t := track_count,
                              l := labels, td := tracks_disputed, ld := labels_disputed)
                  ORDER BY n) AS editions
      FROM editions WHERE hash(rg_mbid) % {slice}
      GROUP BY rg_mbid''')}
    {partitioned("album_rows", f'''
      SELECT g.rg_mbid, g.title, g.primary_type, g.secondary_types, g.first_release_date,
             c.artist_mbid, a.name AS artist_name, t.tags, m.discogs_master_id,
             e.editions, {official} AS official
      FROM (SELECT DISTINCT ON (rg_mbid) * FROM mb_release_group__release_groups
            WHERE nullif(trim(title), '') IS NOT NULL AND hash(rg_mbid) % {{slice}}) g
      JOIN (SELECT * FROM first_credits WHERE hash(rg_mbid) % {{slice}}) c USING (rg_mbid)
      JOIN artist_names a ON a.mbid = c.artist_mbid
      LEFT JOIN (SELECT * FROM tag_lists WHERE hash(rg_mbid) % {{slice}}) t USING (rg_mbid)
      LEFT JOIN masters m USING (rg_mbid)
      LEFT JOIN (SELECT * FROM edition_lists WHERE hash(rg_mbid) % {{slice}}) e USING (rg_mbid)
      WHERE c.artist_mbid NOT IN (SELECT mbid FROM placeholders)''')}
    DROP TABLE first_credits; DROP TABLE artist_names; DROP TABLE masters;
    DROP TABLE tag_lists; DROP TABLE official_releases; DROP TABLE edition_labels;
    DROP TABLE editions; DROP TABLE edition_lists;
    """)


def _evidence(row: dict) -> AlbumEvidence:
    return AlbumEvidence(
        rg_mbid=row["rg_mbid"], title=row["title"], artist_mbid=row["artist_mbid"],
        artist_name=row["artist_name"], primary_type=row["primary_type"],
        secondary_types=tuple(row["secondary_types"] or ()),
        first_release_date=row["first_release_date"],
        tags={pair["k"]: int(pair["v"]) for pair in row["tags"] or ()},
        discogs_master_id=row["discogs_master_id"],
        official=row["official"],
        editions=tuple(
            Edition(release_mbid=e["r"], date=e["d"], country=e["c"], track_count=e["t"],
                    labels=tuple(e["l"] or ()), tracks_disputed=bool(e["td"]),
                    labels_disputed=bool(e["ld"]))
            for e in row["editions"] or ()))


def iter_albums(root: Path, work_db: Path, batch_size: int = 5_000) -> Iterator[AlbumEvidence]:
    """Yield one :class:`AlbumEvidence` per publishable MusicBrainz release group."""
    root, work_db = Path(root), Path(work_db)
    work_db.parent.mkdir(parents=True, exist_ok=True)
    work_db.unlink(missing_ok=True)
    db = duckdb.connect(str(work_db), config={
        "memory_limit": MEMORY_LIMIT, "preserve_insertion_order": False, "threads": THREADS,
        "temp_directory": f"{work_db}.tmp"})
    try:
        _register(db, root)
        has_releases = db.execute(
            "SELECT EXISTS (SELECT 1 FROM mb_release__releases)").fetchone()[0]
        _aggregate(db, root, has_releases)
        reader = db.execute("SELECT * FROM album_rows").to_arrow_reader(batch_size)
        for batch in reader:
            for row in batch.to_pylist():
                yield _evidence(row)
    finally:
        db.close()
        work_db.unlink(missing_ok=True)


def build_album(ev: AlbumEvidence, taxonomy: Taxonomy) -> tuple[AlbumProfile, dict]:
    """The album's profile and the provenance of each non-empty facet."""
    facets: dict[str, dict] = {}
    genres, genre_entry = pick_genres({"mb_release_group": ev.tags}, taxonomy)
    if genre_entry:
        facets["genres"] = genre_entry
    raw_genres = [tag for tag, _ in sorted(ev.tags.items(), key=lambda item: (-item[1], item[0]))]
    official = bool(ev.official)
    year = _year(ev.first_release_date)
    if year is not None and year >= EARLIEST_RECORDING:
        # Without an official release the first date is a bootleg's or a promo's.
        facets["decade"] = _entry([GROUP_SOURCE], "high" if official else "low")

    master = str(ev.discogs_master_id) if ev.discogs_master_id is not None else None
    editions = [AlbumEdition(release_mbid=e.release_mbid, discogs_master_id=master,
                             release_date=e.date, country=e.country, labels=list(e.labels))
                for e in ev.editions[:MAX_EDITIONS]]
    first = ev.editions[0] if ev.editions else None
    # A release without a tracklist says nothing about the number of tracks.
    track_count = (first.track_count or None) if first else None
    if editions:
        facets["editions"] = _entry([RELEASE_SOURCE], "high")
        if master:
            facets["discogs_master_id"] = _entry([GROUP_SOURCE], "high")
    # Same-date editions that still disagree make the pick a vote: one step lower.
    if first and first.labels:
        # Labels of the first official edition, from MusicBrainz alone.
        facets["labels"] = _entry([RELEASE_SOURCE],
                                  "low" if first.labels_disputed else "medium")
    if first and track_count is not None:
        facets["track_count"] = _entry([RELEASE_SOURCE],
                                       "medium" if first.tracks_disputed else "high")

    confidence = "high" if genres and official else "medium" if genres or official else "low"
    profile = AlbumProfile(
        entity_id=ev.rg_mbid, album=ev.title, artist=ev.artist_name,
        artist_mbid=ev.artist_mbid, release_group_mbid=ev.rg_mbid,
        primary_type=ev.primary_type, secondary_types=list(ev.secondary_types),
        track_count=track_count, genres=genres, raw_genres=raw_genres[:MAX_RAW_GENRES],
        editions=editions, confidence=confidence)
    return profile, facets
