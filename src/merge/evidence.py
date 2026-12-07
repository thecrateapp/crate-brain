"""Per-MBID evidence joined from the source snapshots.

Aggregation happens inside DuckDB, bounded by a memory limit and spilling to a
work file; Python only receives Arrow batches of finished artists.

Identity: Discogs joins through MusicBrainz's own ``discogs.com/artist`` links.
A Discogs ID linked from several MBIDs contributes nothing. The reverse URL
found in Discogs is used only for an MBID without a link of its own and with a
single Discogs artist pointing at it.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from src.common.names import normalize_name
from src.etl import (extract_discogs_artists, extract_discogs_masters, extract_discogs_releases,
                     extract_listenbrainz, extract_local_library, extract_mb_artists,
                     extract_mb_events, extract_mb_labels, extract_mb_release_groups, extract_mb_releases,
                     extract_mb_works, extract_wikidata)
from src.etl.snapshot import SourceError, part_paths, read_manifest
from src.merge import releases
from src.merge.releases import partitioned

REQUIRED = extract_mb_artists.SOURCE
SOURCES = {module.SOURCE: module.SCHEMAS for module in (
    extract_mb_artists, extract_mb_release_groups, extract_mb_releases, extract_mb_labels,
    extract_discogs_artists, extract_discogs_masters, extract_discogs_releases,
    extract_local_library, extract_mb_works, extract_mb_events)}
SOURCES[extract_wikidata.ARTIST_SOURCE] = extract_wikidata.ARTIST_SCHEMAS
SOURCES[extract_wikidata.TERM_SOURCE] = extract_wikidata.TERM_SCHEMAS
SOURCES[extract_listenbrainz.ARTIST_SOURCE] = extract_listenbrainz.ARTIST_SCHEMAS
SOURCES[extract_listenbrainz.RECORDING_SOURCE] = extract_listenbrainz.RECORDING_SCHEMAS
# "Various Artists" and "[unknown]" are placeholders, not artists; MusicBrainz's
# other bracketed "special purpose" entries are recognised from the dump.
SPECIAL_MBIDS = ("89ad4ac3-39f7-470e-963a-56509c546377", "125ec42a-7229-4250-afc5-e057484327fe")
SPECIAL_DISCOGS = (194, 355)
# Without these a source would silently mean something else (bootlegs counted as labels).
REQUIRED_COLUMNS = {(extract_discogs_releases.SOURCE, "releases"): ("unofficial",),
                    (extract_local_library.SOURCE, "artists"): ("entity_uid",),
                    (extract_local_library.SOURCE, "tracks"): ("entity_uid",)}
MIN_AUDIO_TRACKS = 3
MEMORY_LIMIT = "2GB"
# Memory outside DuckDB's limit grows with threads: on the 2026-12-03 snapshot, with this
# 2 GB limit, 22 threads peaked at 4.4 GB of RSS (or ran out of memory), 8 at 2.5 GB.
THREADS = 8


@dataclass(frozen=True)
class ReleaseGroup:
    primary_type: str | None
    secondary_types: tuple[str, ...]
    first_release_date: str | None
    # Whether any of its releases is official; None without a release source.
    official: bool | None = None


@dataclass(frozen=True)
class LocalAudio:
    tempo_profile: str | None
    mood_scores: dict[str, float]
    rhythm_feel: tuple[str, ...]
    sonic_traits: tuple[str, ...]
    sonic_peers: tuple[str, ...]


@dataclass(frozen=True)
class WikidataClaim:
    label: str
    iso: str | None
    preferred: bool


@dataclass(frozen=True)
class ArtistEvidence:
    mbid: str
    name: str
    artist_type: str | None
    disambiguation: str | None
    country_code: str | None
    area_name: str | None
    area_iso: str | None
    begin_area_name: str | None
    # Set only when the begin area is a whole country.
    begin_area_iso: str | None
    begin_date: str | None
    end_date: str | None
    ended: bool
    aliases: tuple[str, ...]
    mb_tags: dict[str, int]
    rg_tags: dict[str, int]
    discogs_styles: dict[str, int]
    discogs_genres: dict[str, int]
    release_groups: tuple[ReleaseGroup, ...]
    audio: LocalAudio | None
    local_priority: bool
    from_local_only: bool
    # Claims by property, preferred rank first and then in statement order.
    wikidata: dict[str, tuple[WikidataClaim, ...]] = field(default_factory=dict)
    local_genres: dict[str, int] = field(default_factory=dict)
    # The library data was attached by artist name, for lack of an MBID.
    name_match: bool = False
    # (label, MusicBrainz release groups, Discogs masters), best first, at most five.
    release_labels: tuple[tuple[str, int, int], ...] = ()


def _completed(root: Path, source: str) -> bool:
    manifest = read_manifest(root, source)
    return bool(manifest and manifest["completed"])


def missing_sources(root: Path) -> list[str]:
    return [source for source in SOURCES if not _completed(root, source)]


def check_columns(root: Path) -> None:
    """Fail on a present source extracted before a column the merge cannot do without."""
    for (source, table), columns in REQUIRED_COLUMNS.items():
        paths = part_paths(root, source, table) if _completed(root, source) else []
        missing = [column for column in columns
                   if paths and column not in pq.read_schema(paths[0]).names]
        if missing:
            raise SourceError(
                f"{source}.{table} under {root} lacks {', '.join(missing)}: it was extracted by "
                f"an older extractor; re-extract {source} into a new snapshot directory")


def _register(db: duckdb.DuckDBPyConnection, root: Path) -> None:
    """Expose every source table as ``<source>__<table>``; absent sources are empty."""
    if not _completed(root, REQUIRED):
        raise SourceError(f"{REQUIRED} is missing or incomplete under {root}")
    check_columns(root)
    for source, schemas in SOURCES.items():
        for table, schema in schemas.items():
            name = f"{source}__{table}"
            # A snapshot taken before a table existed simply has none of it.
            paths = ([str(path) for path in part_paths(root, source, table)]
                     if _completed(root, source) else [])
            if paths:
                db.read_parquet(paths).create_view(name)
            else:
                db.register(name, schema.empty_table())


def genre_vocabulary(root: Path) -> list[str]:
    """Curated MusicBrainz genre tags plus Discogs styles."""
    db = duckdb.connect()
    try:
        _register(db, root)
        # MusicBrainz terms come first: their spelling is the one displayed.
        rows = db.execute("""
          SELECT term FROM (
            SELECT tag AS term, 0 AS origin FROM mb_artist__tags WHERE is_genre
            UNION ALL SELECT tag, 0 FROM mb_release_group__tags WHERE is_genre
            UNION ALL SELECT value, 1 FROM discogs_master__styles WHERE kind='style')
          GROUP BY term ORDER BY min(origin), term
        """).fetchall()
        return [row[0] for row in rows]
    finally:
        db.close()


def _release_group_lists(special: str, has_releases: bool) -> str:
    """Build ``rg_lists``; ``official`` stays NULL when there is no release source."""
    official = "o.rg_mbid IS NOT NULL" if has_releases else "NULL::BOOLEAN"
    return partitioned("rg_lists", f"""
      SELECT c.artist_mbid AS mbid,
             list(struct_pack(p := g.primary_type, s := g.secondary_types,
                              d := g.first_release_date, o := {official})) AS release_groups
      FROM mb_release_group__credits c
      JOIN mb_release_group__release_groups g USING (rg_mbid)
      LEFT JOIN official_groups o ON o.rg_mbid = c.rg_mbid
      WHERE c.artist_mbid NOT IN ({special}) AND hash(c.artist_mbid) % {{slice}}
      GROUP BY c.artist_mbid""")


def _placeholders(db: duckdb.DuckDBPyConnection) -> None:
    """Create ``placeholders``: the MBIDs that stand for no artist in particular."""
    fixed = ",".join(f"('{mbid}')" for mbid in SPECIAL_MBIDS)
    db.execute(f"""
      CREATE TABLE placeholders AS
      SELECT mbid FROM (VALUES {fixed}) AS known(mbid)
      UNION SELECT mbid FROM mb_artist__artists
      WHERE name LIKE '[%]' AND lower(disambiguation) LIKE '%special purpose%'""")


def _placeholder_names(db: duckdb.DuckDBPyConnection) -> frozenset[str]:
    """Casefolded names under which a placeholder can be listed as a sonic peer.

    Peers are stored by name: the MusicBrainz one, or whatever the library calls
    a row that carries a placeholder MBID.
    """
    rows = db.execute("""
      SELECT name FROM mb_artist__artists WHERE mbid IN (SELECT mbid FROM placeholders)
      UNION SELECT name FROM local_library__artists
      WHERE mbid IN (SELECT mbid FROM placeholders)""").fetchall()
    return frozenset(name.casefold() for (name,) in rows if name)


def _local_identities(db: duckdb.DuckDBPyConnection) -> None:
    """Create ``local_identity``: the artist key of every library artist.

    The MBID when the library has one. Otherwise its name, as a last resort and
    only when exactly one MusicBrainz artist carries it (as name or alias), no
    other library artist wants it, and the countries do not contradict each
    other. Everything else keeps its own ``local:<entity_uid>``. Placeholders are never
    candidates, so ``placeholders`` must exist already.
    """
    placeholders = {mbid for (mbid,) in db.execute("SELECT mbid FROM placeholders").fetchall()}
    library = db.execute(
        "SELECT local_id, name, country, mbid, entity_uid FROM local_library__artists "
        "ORDER BY local_id").fetchall()
    taken = {mbid for _, _, _, mbid, _ in library if mbid}
    wanted: dict[str, list[int]] = {}
    for local_id, name, _, mbid, _ in library:
        if not mbid:
            wanted.setdefault(normalize_name(name or ""), []).append(local_id)
    candidates: dict[str, dict[str, str | None]] = {name: {} for name in wanted if name}
    if candidates:
        cursor = db.execute("""
          SELECT mbid, name, country FROM mb_artist__artists
          UNION ALL
          SELECT a.mbid, a.alias, m.country FROM mb_artist__aliases a
          JOIN mb_artist__artists m USING (mbid)""")
        while batch := cursor.fetchmany(50_000):
            for mbid, name, country in batch:
                found = candidates.get(normalize_name(name or ""))
                if found is not None and mbid not in placeholders:
                    found[mbid] = country
    rows = []
    for local_id, name, country, mbid, entity_uid in library:
        key, match = mbid, "mbid"
        if not mbid:
            key, match = f"local:{entity_uid}", "local"
            normalized = normalize_name(name or "")
            found = candidates.get(normalized, {})
            if len(wanted.get(normalized, ())) == 1 and len(found) == 1:
                candidate, theirs = next(iter(found.items()))
                conflicting = country and theirs and country.upper() != theirs.upper()
                if candidate not in taken and not conflicting:
                    key, match = candidate, "name"
        rows.append({"local_id": local_id, "artist_key": key, "match": match})
    schema = pa.schema([("local_id", pa.int64()), ("artist_key", pa.string()),
                        ("match", pa.string())])
    db.register("identity_rows", pa.Table.from_pylist(rows, schema=schema))
    db.execute("CREATE TABLE local_identity AS SELECT * FROM identity_rows")
    db.unregister("identity_rows")


def _aggregate(db: duckdb.DuckDBPyConnection) -> None:
    _placeholders(db)
    _local_identities(db)
    special = "SELECT mbid FROM placeholders"
    special_ids = ",".join(map(str, SPECIAL_DISCOGS))
    # Every list() is built one slice of artists at a time (see releases.partitioned).
    db.execute(f"""
    CREATE TABLE local_artists AS
      SELECT i.artist_key AS mbid, arg_min(l.name, l.local_id) AS name,
             arg_min(l.country, l.local_id) AS country, arg_min(l.area, l.local_id) AS area,
             bool_or(i.match = 'name') AS name_match
      FROM local_library__artists l JOIN local_identity i USING (local_id)
      GROUP BY i.artist_key;
    CREATE TABLE local_genres AS
      SELECT i.artist_key AS mbid, g.tag, CAST(sum(g.votes) AS BIGINT) AS votes
      FROM local_library__genres g JOIN local_identity i USING (local_id)
      WHERE i.artist_key NOT IN ({special})
      GROUP BY 1, 2;
    {partitioned("local_genre_lists", '''
      SELECT mbid, list(struct_pack(k := tag, v := votes)) AS local_genres
      FROM local_genres WHERE hash(mbid) % {slice} GROUP BY mbid''')}
    CREATE TABLE artists AS
      SELECT mbid, name, "type" AS artist_type, disambiguation, country AS country_code,
             area_name, area_iso, begin_area_name, begin_area_iso, begin_date, end_date, ended,
             FALSE AS from_local_only
      FROM (SELECT * FROM mb_artist__artists
            QUALIFY row_number() OVER (PARTITION BY mbid) = 1)
      UNION ALL
      SELECT mbid, name, NULL, NULL, country, area, NULL, NULL, NULL, NULL, NULL, FALSE, TRUE
      FROM local_artists WHERE mbid NOT IN (SELECT mbid FROM mb_artist__artists);

    CREATE TABLE forward_links AS
      SELECT DISTINCT mbid, TRY_CAST(external_id AS BIGINT) AS discogs_id
      FROM mb_artist__links WHERE kind='discogs';
    CREATE TABLE crosswalk AS
      SELECT mbid, discogs_id FROM forward_links
      WHERE discogs_id IN (SELECT discogs_id FROM forward_links
                           GROUP BY discogs_id HAVING count(DISTINCT mbid) = 1)
      UNION
      SELECT lower_mbid AS mbid, min(discogs_id) FROM (
        SELECT a.mbid AS lower_mbid, d.discogs_id
        FROM discogs_artist__artists d JOIN artists a ON lower(a.mbid) = lower(d.mbid_url)
        WHERE a.mbid NOT IN (SELECT mbid FROM forward_links)
      )
      GROUP BY lower_mbid
      HAVING count(DISTINCT discogs_id) = 1
         AND min(discogs_id) NOT IN (SELECT discogs_id FROM forward_links
                                     WHERE discogs_id IS NOT NULL);
    DELETE FROM crosswalk WHERE mbid IN ({special}) OR discogs_id IN ({special_ids});
    """)
    releases.aggregate(db)
    # An absent release source is an empty table: release groups then carry no status.
    has_releases = db.execute("SELECT EXISTS (SELECT 1 FROM mb_release__releases)").fetchone()[0]
    db.execute(f"""
    {partitioned("alias_lists", '''
      SELECT mbid, list(DISTINCT alias ORDER BY alias) AS aliases
      FROM mb_artist__aliases WHERE hash(mbid) % {slice} GROUP BY mbid''')}
    {partitioned("mb_tag_lists", f'''
      SELECT mbid, list(struct_pack(k := tag, v := votes)) AS mb_tags
      FROM mb_artist__tags
      WHERE votes > 0 AND mbid NOT IN ({special}) AND hash(mbid) % {{slice}}
      GROUP BY mbid''')}
    CREATE TABLE rg_tags AS
      SELECT c.artist_mbid AS mbid, t.tag, CAST(sum(t.votes) AS BIGINT) AS votes
      FROM mb_release_group__credits c JOIN mb_release_group__tags t USING (rg_mbid)
      WHERE t.votes > 0 AND c.artist_mbid NOT IN ({special})
      GROUP BY 1, 2;
    {partitioned("rg_tag_lists", '''
      SELECT mbid, list(struct_pack(k := tag, v := votes)) AS rg_tags
      FROM rg_tags WHERE hash(mbid) % {slice} GROUP BY mbid''')}
    {_release_group_lists(special, has_releases)}
    CREATE TABLE master_styles AS
      SELECT x.mbid, s.kind, s.value, count(DISTINCT s.master_id) AS n
      FROM crosswalk x
      JOIN discogs_master__master_artists m USING (discogs_id)
      JOIN discogs_master__styles s USING (master_id)
      GROUP BY 1, 2, 3;
    {partitioned("style_lists", '''
      SELECT mbid,
             list(struct_pack(k := value, v := n)) FILTER (WHERE kind = 'style') AS discogs_styles,
             list(struct_pack(k := value, v := n)) FILTER (WHERE kind = 'genre') AS discogs_genres
      FROM master_styles WHERE hash(mbid) % {slice}
      GROUP BY mbid''')}
    {partitioned("release_style_lists", '''
      SELECT mbid, list(struct_pack(k := value, v := n)) AS release_styles
      FROM release_styles WHERE hash(mbid) % {slice}
      GROUP BY mbid''')}
    {partitioned("label_lists", '''
      SELECT mbid,
             list(struct_pack(n := name, m := mb_count, d := discogs_count)
                  ORDER BY greatest(mb_count, discogs_count) DESC, name) AS release_labels
      FROM artist_labels WHERE hash(mbid) % {slice}
      GROUP BY mbid''')}
    CREATE TABLE wikidata_items AS
      SELECT DISTINCT qid, lower(mbid) AS mbid FROM wikidata_artist__artists;
    -- Only one-to-one matches: an item naming several artists, or an artist
    -- claimed by several items, cannot be attributed.
    CREATE TABLE wikidata_matches AS
      SELECT qid, mbid FROM wikidata_items
      WHERE qid IN (SELECT qid FROM wikidata_items GROUP BY qid HAVING count(*) = 1)
        AND mbid IN (SELECT mbid FROM wikidata_items GROUP BY mbid HAVING count(*) = 1);
    {partitioned("wikidata_lists", f'''
      SELECT a.mbid,
             list(struct_pack(prop := c.property, label := t.label, iso := t.iso,
                              preferred := c.preferred)
                  ORDER BY c.property, c.preferred DESC, c.ordinal) AS wikidata
      FROM wikidata_matches m
      JOIN artists a ON lower(a.mbid) = m.mbid
      JOIN wikidata_artist__claims c ON c.qid = m.qid
      JOIN wikidata_term__terms t ON t.qid = c.target
      WHERE a.mbid NOT IN ({special}) AND hash(a.mbid) % {{slice}}
      GROUP BY a.mbid''')}
    CREATE TABLE audio AS
      SELECT i.artist_key AS mbid, a.* EXCLUDE (mbid)
      FROM local_library__audio a JOIN local_identity i USING (local_id)
      WHERE a.track_count >= {MIN_AUDIO_TRACKS} AND NOT a.mbid_collision
        AND i.artist_key NOT IN ({special})
      QUALIFY row_number() OVER (PARTITION BY i.artist_key ORDER BY a.local_id) = 1;
    """)


_FINAL = """
SELECT a.*, al.aliases, mt.mb_tags, rt.rg_tags,
       -- Release styles stand in only for an artist without master styles.
       coalesce(st.discogs_styles, rs.release_styles) AS discogs_styles, st.discogs_genres,
       rg.release_groups, au.mbid IS NOT NULL AS has_audio, au.tempo_profile,
       au.mood_scores_json, au.rhythm_feel, au.sonic_traits, au.sonic_peers,
       la.mbid IS NOT NULL AS local_priority, la.name_match, lg.local_genres, wd.wikidata,
       ll.release_labels
FROM artists a
LEFT JOIN release_style_lists rs USING (mbid)
LEFT JOIN label_lists ll USING (mbid)
LEFT JOIN local_genre_lists lg USING (mbid)
LEFT JOIN wikidata_lists wd USING (mbid)
LEFT JOIN alias_lists al USING (mbid)
LEFT JOIN mb_tag_lists mt USING (mbid)
LEFT JOIN rg_tag_lists rt USING (mbid)
LEFT JOIN style_lists st USING (mbid)
LEFT JOIN rg_lists rg USING (mbid)
LEFT JOIN audio au USING (mbid)
LEFT JOIN local_artists la USING (mbid)
"""


def _counts(pairs: list[dict] | None) -> dict[str, int]:
    return {pair["k"]: int(pair["v"]) for pair in pairs or []}


def _claims(rows: list[dict] | None) -> dict[str, tuple[WikidataClaim, ...]]:
    claims: dict[str, list[WikidataClaim]] = {}
    for row in rows or []:
        claims.setdefault(row["prop"], []).append(
            WikidataClaim(row["label"], row["iso"], bool(row["preferred"])))
    return {prop: tuple(values) for prop, values in claims.items()}


def _evidence(row: dict, placeholder_names: frozenset[str]) -> ArtistEvidence:
    audio = None
    if row["has_audio"]:
        audio = LocalAudio(
            tempo_profile=row["tempo_profile"],
            mood_scores=json.loads(row["mood_scores_json"] or "{}"),
            rhythm_feel=tuple(row["rhythm_feel"] or ()),
            sonic_traits=tuple(row["sonic_traits"] or ()),
            sonic_peers=tuple(peer for peer in row["sonic_peers"] or ()
                              if peer.casefold() not in placeholder_names))
    return ArtistEvidence(
        mbid=row["mbid"], name=row["name"], artist_type=row["artist_type"],
        disambiguation=row["disambiguation"], country_code=row["country_code"],
        area_name=row["area_name"], area_iso=row["area_iso"],
        begin_area_name=row["begin_area_name"], begin_area_iso=row["begin_area_iso"],
        begin_date=row["begin_date"], end_date=row["end_date"], ended=bool(row["ended"]),
        aliases=tuple(row["aliases"] or ()),
        mb_tags=_counts(row["mb_tags"]), rg_tags=_counts(row["rg_tags"]),
        discogs_styles=_counts(row["discogs_styles"]),
        discogs_genres=_counts(row["discogs_genres"]),
        release_groups=tuple(
            ReleaseGroup(group["p"], tuple(group["s"] or ()), group["d"], group["o"])
            for group in row["release_groups"] or ()),
        audio=audio, local_priority=bool(row["local_priority"]),
        from_local_only=bool(row["from_local_only"]), wikidata=_claims(row["wikidata"]),
        local_genres=_counts(row["local_genres"]), name_match=bool(row["name_match"]),
        release_labels=tuple((label["n"], int(label["m"]), int(label["d"]))
                             for label in row["release_labels"] or ()))


def iter_evidence(root: Path, work_db: Path, batch_size: int = 5_000) -> Iterator[ArtistEvidence]:
    """Yield one :class:`ArtistEvidence` per MusicBrainz or local-library MBID."""
    work_db = Path(work_db)
    work_db.parent.mkdir(parents=True, exist_ok=True)
    work_db.unlink(missing_ok=True)
    db = duckdb.connect(str(work_db), config={
        "memory_limit": MEMORY_LIMIT, "preserve_insertion_order": False, "threads": THREADS,
        "temp_directory": f"{work_db}.tmp"})
    try:
        _register(db, root)
        _aggregate(db)
        placeholder_names = _placeholder_names(db)
        reader = db.execute(_FINAL).to_arrow_reader(batch_size)
        for batch in reader:
            for row in batch.to_pylist():
                yield _evidence(row, placeholder_names)
    finally:
        db.close()
        work_db.unlink(missing_ok=True)
