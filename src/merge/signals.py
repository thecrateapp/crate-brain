"""Signals and external identifiers of the canonical tables.

A signal is a count with its source: it travels in ``meta.signals`` of a response, never
in a profile, and an entity without evidence for it has no key (not 0). Albums get here
``editions`` and ``countries`` (official MusicBrainz releases of the group, counted from
the releases rather than from the profile, which keeps at most
:data:`albums.MAX_EDITIONS` of them) and ``discogs_versions`` (releases of its Discogs
master, when the group links exactly one). ``sitelinks`` counts the Wikipedia language
editions of the Wikidata item matched one to one with an artist, album or recording.
A recording also gets ``recordings_of_work`` (how many recordings its MusicBrainz work
has) and an artist ``events`` (distinct events listing it as a main performer).
``appearances`` of a recording is a column of ``recordings.parquet`` instead: 36.8M rows of JSON would cost far more than one integer.

External identifiers are the URL relations of the MusicBrainz artist dump that name
another service or code, grouped by kind. Everything is computed in DuckDB; Python only
serialises finished rows.
"""
from __future__ import annotations

import json
import os
from itertools import chain
from pathlib import Path
from typing import Iterator

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from src.etl import (extract_mb_artists, extract_mb_release_groups, extract_mb_releases,
                     extract_wikidata)
from src.etl.snapshot import part_paths
from src.merge.evidence import MEMORY_LIMIT, THREADS, _completed, _register

SIGNALS = pa.schema([("kind", pa.string()), ("mbid", pa.string()),
                     ("signals_json", pa.string())])
EXTERNAL_IDS = pa.schema([("mbid", pa.string()), ("ids_json", pa.string())])
# Kinds of ``mb_artist.links`` that are identifiers of the artist elsewhere. ``discogs``
# and ``wikidata`` are the identity joins of the merge and are not repeated here.
EXTERNAL_KINDS = ("streaming", "allmusic", "lastfm", "songkick", "imdb", "official_homepage",
                  "isni", "ipi")
RELEASE_SOURCE = "musicbrainz_release"
DISCOGS_SOURCE = "discogs"
RATING_SOURCE = "musicbrainz"
WIKIDATA_SOURCE = "wikidata"
WORK_SOURCE = "musicbrainz_work"
EVENT_SOURCE = "musicbrainz_event"
LISTEN_SOURCE = "listenbrainz"
BATCH = 50_000


def _signal(value: int, source: str) -> dict:
    return {"value": value, "source": source}


def _has_columns(root: Path, source: str, table: str, columns: set[str]) -> bool:
    """Whether the snapshot's ``table`` was extracted with all of ``columns``."""
    paths = part_paths(root, source, table) if _completed(root, source) else []
    return bool(paths) and columns <= set(pq.read_schema(paths[0]).names)


def _has_ratings(root: Path, source: str, table: str) -> bool:
    return _has_columns(root, source, table, {"rating_value", "rating_votes"})


def _rating(row: dict) -> dict | None:
    """A rating is shown with its votes and never alone; without votes there is none."""
    if row["rating_value"] is None or not row["rating_votes"] or row["rating_votes"] < 0:
        return None
    return {"value": round(row["rating_value"], 2), "votes": row["rating_votes"],
            "source": RATING_SOURCE}


def _has_sitelinks(root: Path) -> bool:
    """Whether the Wikidata members were extracted with their entity kind and sitelinks."""
    return _has_columns(root, extract_wikidata.ARTIST_SOURCE, "artists", {"kind", "sitelinks"})


def _sitelink_counts(db: duckdb.DuckDBPyConnection, enabled: bool) -> None:
    """``sitelink_counts(kind, mbid, sitelinks)``: the Wikipedia editions of each match.

    Only one-to-one matches count: an item naming several entities, or an entity claimed by
    several items, cannot be attributed. The check runs before the items without sitelinks
    are dropped, so a bare duplicate still makes its entity ambiguous.
    """
    db.execute("CREATE TABLE sitelink_counts (kind VARCHAR, mbid VARCHAR, sitelinks BIGINT)")
    if enabled:
        db.execute("""
          INSERT INTO sitelink_counts
          WITH items AS (
            SELECT DISTINCT kind, qid, lower(mbid) AS mbid, sitelinks
            FROM wikidata_artist__artists WHERE kind IS NOT NULL)
          SELECT kind, mbid, sitelinks FROM items
          WHERE sitelinks > 0
            AND qid IN (SELECT qid FROM items GROUP BY qid HAVING count(*) = 1)
            AND (kind, mbid) IN (SELECT kind, mbid FROM items GROUP BY kind, mbid
                                 HAVING count(*) = 1)""")


def _published_sitelinks(db: duckdb.DuckDBPyConnection, kind: str, table: str,
                         column: str) -> None:
    """``<kind>_sitelinks(column, sitelinks)`` for the published ids of ``table``."""
    db.execute(f"""
      CREATE TABLE {kind}_sitelinks AS
      SELECT p.{column}, s.sitelinks FROM {table} p
      JOIN sitelink_counts s ON s.kind = '{kind}' AND s.mbid = lower(p.{column})""")


def _published_listens(db: duckdb.DuckDBPyConnection, kind: str, ids: str, column: str,
                       table: str, source_column: str, via: str = "") -> None:
    """``<kind>_listens(column, listens, listeners)`` for the published ids of ``ids``.

    ``listens`` sums every user's count and ``listeners`` counts each user once, however
    many times they list the item. ``via`` is an extra join that leads from the source's
    column to the published one (an album is reached through its releases).
    """
    db.execute(f"""
      CREATE TABLE {kind}_listens AS
      SELECT p.{column}, CAST(sum(l.listen_count) AS BIGINT) AS listens,
             CAST(count(DISTINCT l.user_id) AS BIGINT) AS listeners
      FROM {table} l {via} JOIN {ids} p ON p.{column} = {source_column}
      GROUP BY p.{column}""")


def _listen_signals(row: dict) -> dict:
    return {name: _signal(row[name], LISTEN_SOURCE) for name in ("listens", "listeners")
            if row[name]}


def _artist_signals(db: duckdb.DuckDBPyConnection, artists: Path,
                    ratings: bool = False) -> Iterator[dict]:
    db.execute("CREATE TABLE artist_ids AS SELECT mbid FROM read_parquet(?)", [str(artists)])
    db.execute("""
      CREATE TABLE artist_ratings (mbid VARCHAR, rating_value DOUBLE, rating_votes BIGINT)""")
    if ratings:
        db.execute("""
          INSERT INTO artist_ratings
          SELECT a.mbid, a.rating_value, a.rating_votes
          FROM mb_artist__artists a JOIN artist_ids USING (mbid)
          WHERE a.rating_votes > 0 AND a.rating_value IS NOT NULL""")
    _published_sitelinks(db, "artist", "artist_ids", "mbid")
    # Distinct events: an event listing an artist twice is still one event.
    db.execute("""
      CREATE TABLE artist_events AS
      SELECT e.artist_mbid AS mbid, count(DISTINCT e.event_mbid) AS events
      FROM mb_event__event_performers e JOIN artist_ids a ON a.mbid = e.artist_mbid
      GROUP BY e.artist_mbid""")
    _published_listens(db, "artist", "artist_ids", "mbid", "lb_artist__listens", "l.artist_mbid")
    reader = db.execute("""
      SELECT k.mbid, r.rating_value, r.rating_votes, s.sitelinks, v.events,
             l.listens, l.listeners
      FROM (SELECT mbid FROM artist_ratings UNION SELECT mbid FROM artist_sitelinks
            UNION SELECT mbid FROM artist_events UNION SELECT mbid FROM artist_listens) k
      LEFT JOIN artist_ratings r USING (mbid)
      LEFT JOIN artist_sitelinks s USING (mbid)
      LEFT JOIN artist_events v USING (mbid)
      LEFT JOIN artist_listens l USING (mbid)
      ORDER BY k.mbid""").to_arrow_reader(BATCH)
    for batch in reader:
        for row in batch.to_pylist():
            found = _listen_signals(row)
            if rating := _rating(row):
                found["rating"] = rating
            if row["sitelinks"]:
                found["sitelinks"] = _signal(row["sitelinks"], WIKIDATA_SOURCE)
            if row["events"]:
                found["events"] = _signal(row["events"], EVENT_SOURCE)
            if found:
                yield {"kind": "artist", "mbid": row["mbid"],
                       "signals_json": json.dumps(found, sort_keys=True)}


def _recording_signals(db: duckdb.DuckDBPyConnection, recordings: Path,
                       works: bool = False) -> Iterator[dict]:
    db.execute("CREATE TABLE recording_ids AS SELECT recording_mbid FROM read_parquet(?)",
               [str(recordings)])
    _published_sitelinks(db, "recording", "recording_ids", "recording_mbid")
    db.execute("CREATE TABLE work_counts (recording_mbid VARCHAR, recordings BIGINT)")
    if works:
        # Every recording of a work carries the work's count, so the same song recorded
        # many times reads as widely covered whichever version is looked up.
        db.execute("""
          INSERT INTO work_counts
          SELECT t.recording_mbid, max(w.recording_count)
          FROM mb_release__tracks t
          JOIN recording_ids r ON r.recording_mbid = t.recording_mbid
          JOIN mb_work__works w ON w.work_mbid = t.work_mbid
          GROUP BY t.recording_mbid""")
    _published_listens(db, "recording", "recording_ids", "recording_mbid",
                       "lb_recording__listens", "l.recording_mbid")
    reader = db.execute("""
      SELECT k.recording_mbid AS mbid, s.sitelinks, c.recordings, l.listens, l.listeners
      FROM (SELECT recording_mbid FROM recording_sitelinks
            UNION SELECT recording_mbid FROM work_counts
            UNION SELECT recording_mbid FROM recording_listens) k
      LEFT JOIN recording_sitelinks s USING (recording_mbid)
      LEFT JOIN work_counts c USING (recording_mbid)
      LEFT JOIN recording_listens l USING (recording_mbid)
      ORDER BY k.recording_mbid""").to_arrow_reader(BATCH)
    for batch in reader:
        for row in batch.to_pylist():
            found = _listen_signals(row)
            if row["sitelinks"]:
                found["sitelinks"] = _signal(row["sitelinks"], WIKIDATA_SOURCE)
            if row["recordings"]:
                found["recordings_of_work"] = _signal(row["recordings"], WORK_SOURCE)
            if found:
                yield {"kind": "recording", "mbid": row["mbid"],
                       "signals_json": json.dumps(found, sort_keys=True)}


def _album_signals(db: duckdb.DuckDBPyConnection, albums: Path,
                   ratings: bool = False) -> Iterator[dict]:
    db.execute("CREATE TABLE album_ids AS SELECT rg_mbid FROM read_parquet(?)", [str(albums)])
    _published_sitelinks(db, "album", "album_ids", "rg_mbid")
    # Old snapshots have no rating columns: an empty table keeps the joins below the same.
    db.execute("""
      CREATE TABLE album_ratings (rg_mbid VARCHAR, rating_value DOUBLE, rating_votes BIGINT)""")
    if ratings:
        db.execute("""
          INSERT INTO album_ratings
          SELECT g.rg_mbid, g.rating_value, g.rating_votes
          FROM mb_release_group__release_groups g JOIN album_ids USING (rg_mbid)
          WHERE g.rating_votes > 0 AND g.rating_value IS NOT NULL""")
    db.execute("""
      CREATE TABLE edition_counts AS
      SELECT r.rg_mbid, count(*) AS editions, count(DISTINCT r.country) AS countries
      FROM mb_release__releases r JOIN album_ids USING (rg_mbid)
      WHERE r.status = 'Official'
      GROUP BY r.rg_mbid""")
    # As in the album profile, a master counts only when the group links exactly one.
    db.execute("""
      CREATE TABLE masters AS
      SELECT rg_mbid, min(discogs_master_id) AS master_id
      FROM mb_release_group__links WHERE discogs_master_id IS NOT NULL
      GROUP BY rg_mbid HAVING count(DISTINCT discogs_master_id) = 1""")
    db.execute("""
      CREATE TABLE version_counts AS
      SELECT m.rg_mbid, count(*) AS versions
      FROM masters m
      JOIN album_ids a ON a.rg_mbid = m.rg_mbid
      JOIN discogs_release__releases d ON d.master_id = m.master_id
      WHERE NOT coalesce(d.unofficial, false)
      GROUP BY m.rg_mbid""")
    # An album is listened to through its recordings, each of which names its release.
    _published_listens(
        db, "album", "album_ids", "rg_mbid", "lb_recording__listens", "r.rg_mbid",
        via="JOIN mb_release__releases r ON r.release_mbid = l.release_mbid")
    reader = db.execute("""
      SELECT k.rg_mbid AS mbid, e.editions, e.countries, v.versions,
             r.rating_value, r.rating_votes, s.sitelinks, l.listens, l.listeners
      FROM (SELECT rg_mbid FROM edition_counts UNION SELECT rg_mbid FROM version_counts
            UNION SELECT rg_mbid FROM album_ratings
            UNION SELECT rg_mbid FROM album_sitelinks
            UNION SELECT rg_mbid FROM album_listens) k
      LEFT JOIN edition_counts e USING (rg_mbid)
      LEFT JOIN version_counts v USING (rg_mbid)
      LEFT JOIN album_ratings r USING (rg_mbid)
      LEFT JOIN album_sitelinks s USING (rg_mbid)
      LEFT JOIN album_listens l USING (rg_mbid)
      ORDER BY mbid""").to_arrow_reader(BATCH)
    for batch in reader:
        for row in batch.to_pylist():
            found = _listen_signals(row)
            if rating := _rating(row):
                found["rating"] = rating
            if row["editions"]:
                found["editions"] = _signal(row["editions"], RELEASE_SOURCE)
            if row["countries"]:
                found["countries"] = _signal(row["countries"], RELEASE_SOURCE)
            if row["versions"]:
                found["discogs_versions"] = _signal(row["versions"], DISCOGS_SOURCE)
            if row["sitelinks"]:
                found["sitelinks"] = _signal(row["sitelinks"], WIKIDATA_SOURCE)
            if found:
                yield {"kind": "album", "mbid": row["mbid"],
                       "signals_json": json.dumps(found, sort_keys=True)}


def _external_ids(db: duckdb.DuckDBPyConnection, artists: Path) -> Iterator[dict]:
    kinds = ", ".join(f"'{kind}'" for kind in EXTERNAL_KINDS)
    reader = db.execute(f"""
      SELECT l.mbid, l.kind, list(DISTINCT l.external_id ORDER BY l.external_id) AS ids
      FROM mb_artist__links l
      JOIN (SELECT mbid FROM read_parquet(?)) a ON a.mbid = l.mbid
      WHERE l.kind IN ({kinds}) AND l.external_id IS NOT NULL
      GROUP BY l.mbid, l.kind ORDER BY l.mbid, l.kind""", [str(artists)]).to_arrow_reader(BATCH)
    current, found = None, {}
    for batch in reader:
        for row in batch.to_pylist():
            if row["mbid"] != current:
                if found:
                    yield {"mbid": current, "ids_json": json.dumps(found, sort_keys=True)}
                current, found = row["mbid"], {}
            ids = row["ids"]
            found[row["kind"]] = ids[0] if len(ids) == 1 else ids
    if found:
        yield {"mbid": current, "ids_json": json.dumps(found, sort_keys=True)}


def _write(path: Path, schema: pa.Schema, rows: Iterator[dict]) -> int:
    """Write ``rows`` to ``path`` atomically and return how many there were."""
    temporary = path.with_name(f"{path.name}.tmp")
    written, buffer = 0, []
    with pq.ParquetWriter(temporary, schema) as writer:
        for row in rows:
            buffer.append(row)
            written += 1
            if len(buffer) >= BATCH:
                writer.write_table(pa.Table.from_pylist(buffer, schema=schema))
                buffer.clear()
        if buffer:
            writer.write_table(pa.Table.from_pylist(buffer, schema=schema))
    os.replace(temporary, path)
    return written


def write_signals(root: Path, out: Path) -> dict[str, int]:
    """Write ``signals.parquet`` and ``external_ids.parquet`` into ``out``.

    Reads the sources under ``root`` and the published ``albums.parquet`` and
    ``artists.parquet`` of ``out``, so only published entities carry signals. Without those
    files the corresponding output is empty. Returns the number of rows of each.
    """
    root, out = Path(root), Path(out)
    work = out / "signals.duckdb"
    work.unlink(missing_ok=True)
    db = duckdb.connect(str(work), config={
        "memory_limit": MEMORY_LIMIT, "preserve_insertion_order": False, "threads": THREADS,
        "temp_directory": f"{work}.tmp"})
    try:
        _register(db, root)
        albums, artists = out / "albums.parquet", out / "artists.parquet"
        recordings = out / "recordings.parquet"
        _sitelink_counts(db, _has_sitelinks(root))
        counts = {
            "signals": _write(out / "signals.parquet", SIGNALS, chain(
                _album_signals(db, albums, _has_ratings(
                    root, extract_mb_release_groups.SOURCE, "release_groups"))
                if albums.exists() else iter(()),
                _artist_signals(db, artists, _has_ratings(
                    root, extract_mb_artists.SOURCE, "artists"))
                if artists.exists() else iter(()),
                _recording_signals(db, recordings, _has_columns(
                    root, extract_mb_releases.SOURCE, "tracks", {"work_mbid"}))
                if recordings.exists() else iter(()))),
            "external_ids": _write(out / "external_ids.parquet", EXTERNAL_IDS,
                                   _external_ids(db, artists) if artists.exists()
                                   else iter(()))}
    finally:
        db.close()
        work.unlink(missing_ok=True)
    return counts
