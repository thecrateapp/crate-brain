"""Which release groups belong to each featured label, and the year of each edition.

A release group belongs to a label when one of its editions carries one of the
label's IDs: official MusicBrainz releases, and the Discogs releases not marked
unofficial of the group's master (only when the group links exactly one). The
group's first year is that of its earliest dated edition in either source. The
relation is ``original`` when the label is on an edition of that year, ``reissue``
when it is only on later ones and ``undated`` when its editions carry no year.
"""
from __future__ import annotations

import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Sequence

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from src.merge import releases
from src.merge.evidence import MEMORY_LIMIT, THREADS, _register
from src.merge.facets import EARLIEST_RECORDING
from src.merge.featured_labels import FeaturedLabel
from src.merge.releases import partitioned

ALBUM_LABELS = pa.schema([
    ("rg_mbid", pa.string()), ("artist_mbid", pa.string()), ("slug", pa.string()),
    ("label_mbid", pa.string()), ("role", pa.string()), ("confidence", pa.string()),
    ("sources", pa.list_(pa.string())), ("first_year", pa.int32()),
    # MusicBrainz editions of the first year: those with the label, and all of them.
    ("first_year_editions", pa.int32()), ("first_year_total", pa.int32()),
    ("countries", pa.list_(pa.string()))])
RELEASE_YEARS = pa.schema([
    ("release_mbid", pa.string()), ("rg_mbid", pa.string()), ("year", pa.int32()),
    ("first_year", pa.int32())])
BATCH_ROWS = 50_000


def _register_entries(db: duckdb.DuckDBPyConnection,
                      labels: Sequence[FeaturedLabel]) -> None:
    """Create ``entry_mbids`` and ``entry_discogs``.

    A label's Discogs IDs are those it lists and those MusicBrainz links to its
    MBIDs and to no other.
    """
    tables = {
        "entry_mbid_rows": pa.Table.from_pylist(
            [{"slug": label.slug, "label_mbid": mbid} for label in labels
             for mbid in label.mbids],
            schema=pa.schema([("slug", pa.string()), ("label_mbid", pa.string())])),
        "entry_discogs_rows": pa.Table.from_pylist(
            [{"slug": label.slug, "discogs_label_id": discogs_id} for label in labels
             for discogs_id in label.discogs_ids],
            schema=pa.schema([("slug", pa.string()), ("discogs_label_id", pa.int64())])),
    }
    for name, table in tables.items():
        db.register(name, table)
    db.execute("""
    CREATE TABLE entry_mbids AS SELECT * FROM entry_mbid_rows;
    CREATE TABLE entry_discogs AS
      SELECT slug, discogs_label_id FROM entry_discogs_rows
      UNION
      SELECT min(m.slug), l.discogs_label_id
      FROM (SELECT DISTINCT discogs_label_id, mbid FROM mb_label__links) l
      LEFT JOIN entry_mbids m ON m.label_mbid = l.mbid
      GROUP BY l.discogs_label_id
      HAVING count(m.slug) = count(*) AND count(DISTINCT m.slug) = 1;
    """)


def _aggregate(db: duckdb.DuckDBPyConnection, today: date) -> None:
    """Create the editions of the albums, their first years and the label relations."""
    releases.define_macros(db)
    db.execute(f"""
    CREATE TEMP MACRO valid_year(y) AS
      CASE WHEN y BETWEEN {EARLIEST_RECORDING} AND {today.year + 1} THEN y END;
    {partitioned("official_editions", '''
      SELECT DISTINCT ON (release_mbid) release_mbid, rg_mbid, country,
             valid_year(TRY_CAST(regexp_extract(date, '^[0-9]{4}') AS INTEGER)) AS year
      FROM mb_release__releases
      WHERE status = 'Official' AND release_mbid IS NOT NULL
        AND rg_mbid IN (SELECT rg_mbid FROM groups) AND hash(rg_mbid) % {slice}''')}
    CREATE TABLE group_masters AS
      SELECT rg_mbid, min(discogs_master_id) AS master_id FROM mb_release_group__links
      WHERE discogs_master_id IS NOT NULL AND rg_mbid IN (SELECT rg_mbid FROM groups)
      GROUP BY rg_mbid HAVING count(DISTINCT discogs_master_id) = 1;
    {partitioned("discogs_editions", '''
      SELECT DISTINCT ON (m.rg_mbid, r.release_id) m.rg_mbid, r.release_id,
             valid_year(r.year) AS year
      FROM discogs_release__releases r JOIN group_masters m ON m.master_id = r.master_id
      WHERE r.unofficial IS NOT TRUE AND hash(m.rg_mbid) % {slice}''')}
    {partitioned("group_years", '''
      SELECT rg_mbid, min(year) AS first_year FROM (
        SELECT rg_mbid, year FROM official_editions WHERE hash(rg_mbid) % {slice}
        UNION ALL SELECT rg_mbid, year FROM discogs_editions WHERE hash(rg_mbid) % {slice})
      GROUP BY rg_mbid''')}

    -- Only the editions that carry a featured label, and then only their groups.
    CREATE TABLE mb_hits AS
      SELECT DISTINCT e.rg_mbid, e.release_mbid, e.year, e.country, m.slug, l.label_mbid
      FROM mb_release__labels l
      JOIN entry_mbids m ON m.label_mbid = l.label_mbid
      JOIN official_editions e ON e.release_mbid = l.release_mbid;
    CREATE TABLE discogs_hits AS
      SELECT DISTINCT e.rg_mbid, e.release_id, e.year, d.slug
      FROM discogs_release__labels l
      JOIN entry_discogs d ON d.discogs_label_id = l.discogs_label_id
      JOIN discogs_editions e ON e.release_id = l.release_id
      WHERE NOT is_no_label(l.name);
    CREATE TABLE relations AS
      SELECT rg_mbid, slug FROM mb_hits UNION SELECT rg_mbid, slug FROM discogs_hits;

    CREATE TABLE first_totals AS
      SELECT e.rg_mbid, count(*) AS total
      FROM official_editions e
      JOIN group_years y ON y.rg_mbid = e.rg_mbid AND y.first_year = e.year
      WHERE e.rg_mbid IN (SELECT rg_mbid FROM relations)
      GROUP BY e.rg_mbid;
    CREATE TABLE mb_stats AS
      SELECT h.rg_mbid, h.slug,
             count(DISTINCT h.release_mbid) FILTER (WHERE h.year = y.first_year) AS editions,
             bool_or(h.year IS NOT NULL) AS dated,
             list(DISTINCT h.country) FILTER (
               WHERE h.country IS NOT NULL AND h.year = y.first_year) AS first_countries,
             list(DISTINCT h.country) FILTER (WHERE h.country IS NOT NULL) AS countries
      FROM mb_hits h JOIN group_years y USING (rg_mbid)
      GROUP BY h.rg_mbid, h.slug;
    CREATE TABLE discogs_stats AS
      SELECT h.rg_mbid, h.slug, bool_or(h.year = y.first_year) AS in_first_year,
             bool_or(h.year IS NOT NULL) AS dated
      FROM discogs_hits h JOIN group_years y USING (rg_mbid)
      GROUP BY h.rg_mbid, h.slug;
    -- The label ID on most MusicBrainz editions: those of the first year when they exist.
    CREATE TABLE label_picks AS
      SELECT rg_mbid, slug,
             first(label_mbid ORDER BY first_n DESC, label_mbid)
               FILTER (WHERE first_n > 0) AS first_mbid,
             first(label_mbid ORDER BY n DESC, label_mbid) AS any_mbid
      FROM (
        SELECT h.rg_mbid, h.slug, h.label_mbid, count(DISTINCT h.release_mbid) AS n,
               count(DISTINCT h.release_mbid) FILTER (WHERE h.year = y.first_year) AS first_n
        FROM mb_hits h JOIN group_years y USING (rg_mbid)
        GROUP BY h.rg_mbid, h.slug, h.label_mbid)
      GROUP BY rg_mbid, slug;
    """)


_RELATIONS = """
  SELECT rg_mbid, artist_mbid, slug,
         CASE WHEN editions > 0 THEN first_mbid ELSE any_mbid END AS label_mbid,
         role,
         CASE WHEN role = 'original' AND editions = 0 THEN 'low'
              WHEN role = 'original' AND 2 * editions > total THEN 'high'
              WHEN role = 'original' OR on_musicbrainz THEN 'medium'
              ELSE 'low' END AS confidence,
         list_concat(CASE WHEN on_discogs THEN ['discogs_release'] ELSE []::VARCHAR[] END,
                     CASE WHEN on_musicbrainz THEN ['musicbrainz_release']
                          ELSE []::VARCHAR[] END) AS sources,
         first_year, editions AS first_year_editions, total AS first_year_total,
         coalesce(list_sort(CASE WHEN role = 'original' THEN first_countries
                                 ELSE countries END), []::VARCHAR[]) AS countries
  FROM (
    SELECT r.rg_mbid, g.artist_mbid, r.slug, y.first_year,
           coalesce(m.editions, 0) AS editions, coalesce(t.total, 0) AS total,
           m.rg_mbid IS NOT NULL AS on_musicbrainz, d.rg_mbid IS NOT NULL AS on_discogs,
           CASE WHEN coalesce(m.editions, 0) > 0 OR coalesce(d.in_first_year, FALSE)
                  THEN 'original'
                WHEN coalesce(m.dated, FALSE) OR coalesce(d.dated, FALSE) THEN 'reissue'
                ELSE 'undated' END AS role,
           p.first_mbid, p.any_mbid, m.first_countries, m.countries
    FROM relations r
    JOIN groups g USING (rg_mbid)
    LEFT JOIN group_years y USING (rg_mbid)
    LEFT JOIN first_totals t USING (rg_mbid)
    LEFT JOIN mb_stats m ON m.rg_mbid = r.rg_mbid AND m.slug = r.slug
    LEFT JOIN discogs_stats d ON d.rg_mbid = r.rg_mbid AND d.slug = r.slug
    LEFT JOIN label_picks p ON p.rg_mbid = r.rg_mbid AND p.slug = r.slug)
  ORDER BY rg_mbid, slug
"""
_RELEASE_YEARS = """
  SELECT e.release_mbid, e.rg_mbid, e.year, y.first_year
  FROM official_editions e JOIN group_years y USING (rg_mbid)
  WHERE e.year IS NOT NULL
"""


def _write(db: duckdb.DuckDBPyConnection, query: str | None, schema: pa.Schema,
           path: Path) -> int:
    """Write the query's rows, or none without a query, under ``schema``; return how many."""
    temporary = path.with_name(f".{path.name}.tmp")
    count = 0
    with pq.ParquetWriter(temporary, schema) as writer:
        if query is not None:
            for batch in db.execute(query).to_arrow_reader(BATCH_ROWS):
                writer.write_table(pa.Table.from_batches([batch]).cast(schema))
                count += batch.num_rows
    os.replace(temporary, path)
    return count


def write_discography(root: Path, albums: Path, labels: Sequence[FeaturedLabel], out_dir: Path,
                      today: date, *, release_years: bool = True) -> dict[str, int]:
    """Write ``album_labels.parquet`` and ``release_years.parquet`` under ``out_dir``.

    Only the release groups of ``albums`` count; every entry of ``labels`` is used,
    reviewed or not. Returns the rows written to each file.
    """
    root, out_dir = Path(root), Path(out_dir)
    with tempfile.TemporaryDirectory(prefix=".memberships-", dir=out_dir) as work:
        db = duckdb.connect(str(Path(work) / "work.duckdb"), config={
            "memory_limit": MEMORY_LIMIT, "preserve_insertion_order": False, "threads": THREADS,
            "temp_directory": str(Path(work) / "spill")})
        try:
            _register(db, root)
            relations_query = years_query = None
            if db.execute("SELECT EXISTS (SELECT 1 FROM mb_release__releases)").fetchone()[0]:
                db.read_parquet(str(albums)).create_view("albums")
                db.execute("""
                  CREATE TABLE groups AS
                  SELECT rg_mbid, min(artist_mbid) AS artist_mbid FROM albums
                  WHERE rg_mbid IS NOT NULL GROUP BY rg_mbid""")
                _register_entries(db, labels)
                _aggregate(db, today)
                relations_query, years_query = _RELATIONS, _RELEASE_YEARS
            counts = {"album_labels": _write(db, relations_query, ALBUM_LABELS,
                                             out_dir / "album_labels.parquet"),
                      "release_years": 0}
            if release_years:
                counts["release_years"] = _write(db, years_query, RELEASE_YEARS,
                                                 out_dir / "release_years.parquet")
            return counts
        finally:
            db.close()
