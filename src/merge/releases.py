"""Record labels, official release groups and release styles from release-level sources.

MusicBrainz counts distinct release groups with an official release, per artist
credited on the release group and per label. Discogs counts distinct masters (the
release itself when it has none) per artist of the crosswalk and per label. A
label's key is its MBID; a Discogs label linked from exactly one MusicBrainz
label takes that MBID, any other label its normalised name without Discogs'
`` (n)`` disambiguation suffix. Placeholder artists never reach these tables.
"""
from __future__ import annotations

import duckdb

PARTITIONS = 8
MAX_LABELS = 5
# MusicBrainz's special purpose label.
NO_LABEL_MBID = "157afde4-4bf5-4039-8ad2-5a15acc85176"

_MACROS = r"""
CREATE OR REPLACE TEMP MACRO label_display_name(name) AS
  trim(regexp_replace(name, '\s*\(\d+\)\s*$', ''));
CREATE OR REPLACE TEMP MACRO label_key_name(name) AS
  coalesce(nullif(trim(regexp_replace(lower(label_display_name(name)),
                                      '[^\pL\pN\pM]+', ' ', 'g')), ''),
           nullif(lower(trim(name)), ''));
-- "[no label]" and Discogs' "Not On Label" entries, self-released variants included.
CREATE OR REPLACE TEMP MACRO is_no_label(name) AS
  coalesce(lower(trim(name)) = '[no label]' OR lower(trim(name)) LIKE 'not on label%', FALSE);
"""


def define_macros(db: duckdb.DuckDBPyConnection) -> None:
    """Create the label name macros used by :func:`aggregate`."""
    db.execute(_MACROS)


def partitioned(table: str, query: str, partitions: int = PARTITIONS) -> str:
    """SQL creating ``table`` from ``query`` one slice of artists at a time.

    ``query`` marks its artist filter with ``{slice}``, e.g. ``hash(mbid) % {slice}``,
    which becomes ``hash(mbid) % <partitions> = <part>``. ``list()`` barely spills to
    disk, and over every artist at once it needs nearly the whole memory limit.
    """
    statements = []
    for part in range(partitions):
        target = f"CREATE TABLE {table} AS" if part == 0 else f"INSERT INTO {table}"
        statements.append(f"{target} {query.replace('{slice}', f'{partitions} = {part}')};\n")
    return "".join(statements)


def aggregate(db: duckdb.DuckDBPyConnection) -> None:
    """Create ``official_groups``, ``artist_labels`` and ``release_styles``.

    Needs the source views of :mod:`src.merge.evidence` and its ``placeholders`` and
    ``crosswalk`` tables. Absent sources are empty tables, so everything still exists.
    """
    define_macros(db)
    # Each step is a narrow join or a plain GROUP BY into a work table: a single wide
    # statement (four joins, a union and a string min() per unit) ran out of memory
    # on the real snapshot with a 2 GB limit.
    db.execute(f"""
    CREATE TABLE official_groups AS
      SELECT DISTINCT rg_mbid FROM mb_release__releases
      WHERE status = 'Official' AND rg_mbid IS NOT NULL;

    CREATE TABLE discogs_label_candidates AS
      SELECT DISTINCT discogs_label_id, mbid AS label_mbid FROM mb_label__links;
    CREATE TABLE discogs_label_links AS
      SELECT discogs_label_id, min(label_mbid) AS label_mbid FROM discogs_label_candidates
      GROUP BY discogs_label_id HAVING count(*) = 1;

    -- The Discogs releases of each artist of the crosswalk, and what they count as.
    -- Release styles use them all; labels only the official ones.
    CREATE TABLE discogs_units AS
      SELECT x.mbid, a.release_id, coalesce('m' || r.master_id, 'r' || r.release_id) AS unit,
             r.unofficial IS TRUE AS unofficial
      FROM crosswalk x
      JOIN discogs_release__artists a USING (discogs_id)
      JOIN discogs_release__releases r USING (release_id);

    CREATE TABLE label_rows AS
      SELECT DISTINCT c.artist_mbid AS mbid,
             coalesce(l.label_mbid, 'name:' || label_key_name(l.label_name)) AS label_key,
             'mb' AS source, r.rg_mbid AS unit, label_display_name(l.label_name) AS display
      FROM mb_release__releases r
      JOIN mb_release__labels l USING (release_mbid)
      JOIN mb_release_group__credits c ON c.rg_mbid = r.rg_mbid
      WHERE r.status = 'Official' AND NOT is_no_label(l.label_name)
        AND l.label_mbid IS DISTINCT FROM '{NO_LABEL_MBID}'
        AND c.artist_mbid NOT IN (SELECT mbid FROM placeholders);

    -- A Discogs label linked from several MusicBrainz labels takes, for each artist, the
    -- candidate that artist's own MusicBrainz releases use most; otherwise its name.
    CREATE TABLE discogs_label_choices AS
      SELECT mbid, discogs_label_id, first(label_mbid ORDER BY n DESC, label_mbid) AS label_mbid
      FROM (
        SELECT d.mbid, d.discogs_label_id, c.label_mbid, count(DISTINCT m.unit) AS n
        FROM (SELECT DISTINCT u.mbid, l.discogs_label_id
              FROM discogs_units u JOIN discogs_release__labels l USING (release_id)
              WHERE NOT u.unofficial AND l.discogs_label_id NOT IN (
                SELECT discogs_label_id FROM discogs_label_links)) d
        JOIN discogs_label_candidates c USING (discogs_label_id)
        JOIN label_rows m ON m.mbid = d.mbid AND m.label_key = c.label_mbid
        GROUP BY 1, 2, 3)
      GROUP BY mbid, discogs_label_id;

    INSERT INTO label_rows
      SELECT DISTINCT u.mbid,
             coalesce(k.label_mbid, c.label_mbid, 'name:' || label_key_name(l.name)),
             'discogs', u.unit, label_display_name(l.name)
      FROM discogs_units u
      JOIN discogs_release__labels l USING (release_id)
      LEFT JOIN discogs_label_links k USING (discogs_label_id)
      LEFT JOIN discogs_label_choices c
        ON c.mbid = u.mbid AND c.discogs_label_id = l.discogs_label_id
      WHERE NOT u.unofficial AND NOT is_no_label(l.name);
    DELETE FROM label_rows WHERE label_key IS NULL;

    -- MusicBrainz's own name for a label with an MBID, else its most common spelling.
    CREATE TABLE label_names AS
      SELECT r.label_key, coalesce(m.name, r.display) AS name
      FROM (SELECT label_key, first(display ORDER BY n DESC, display) AS display
            FROM (SELECT label_key, display, count(display) AS n FROM label_rows
                  GROUP BY label_key, display)
            GROUP BY label_key) r
      LEFT JOIN (SELECT mbid, min(name) AS name FROM mb_label__labels GROUP BY mbid) m
        ON m.mbid = r.label_key;

    CREATE TABLE label_counts AS
      SELECT c.*, n.name FROM (
        SELECT mbid, label_key,
               count(*) FILTER (WHERE source = 'mb') AS mb_count,
               count(*) FILTER (WHERE source = 'discogs') AS discogs_count
        FROM (SELECT DISTINCT mbid, label_key, source, unit FROM label_rows)
        GROUP BY mbid, label_key) c
      JOIN label_names n USING (label_key);
    """)
    # Keys sharing a displayed name for one artist (a MusicBrainz label and an unlinked
    # Discogs label called the same) are one label: each source keeps its larger count,
    # and the name of a key with an MBID wins. D4: a label weighs max(MusicBrainz, Discogs).
    db.execute(partitioned("artist_labels", f"""
      SELECT mbid, name, mb_count, discogs_count FROM (
        SELECT mbid,
               first(name ORDER BY label_key LIKE 'name:%', greatest(mb_count, discogs_count)
                     DESC, label_key) AS name,
               max(mb_count) AS mb_count, max(discogs_count) AS discogs_count
        FROM label_counts
        WHERE hash(mbid) % {{slice}} AND name IS NOT NULL AND NOT is_no_label(name)
        GROUP BY mbid, lower(name))
      QUALIFY row_number() OVER (
        PARTITION BY mbid ORDER BY greatest(mb_count, discogs_count) DESC, name) <= {MAX_LABELS}
    """))
    db.execute("""
    CREATE TABLE release_styles AS
      SELECT mbid, value, count(*) AS n FROM (
        SELECT DISTINCT u.mbid, s.value, u.unit
        FROM discogs_units u JOIN discogs_release__styles s USING (release_id)
        WHERE s.kind = 'style')
      GROUP BY mbid, value;
    DROP TABLE discogs_label_candidates;
    DROP TABLE discogs_label_links;
    DROP TABLE discogs_label_choices;
    DROP TABLE discogs_units;
    DROP TABLE label_rows;
    DROP TABLE label_names;
    DROP TABLE label_counts;
    """)
