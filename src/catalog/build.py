"""Build the read-only SQLite catalog, validate it and publish it atomically.

Albums and library tracks are loaded when the canonical directory has them. Against
a baseline catalogue, a candidate whose facet coverage drops is not published.

Publishing permanently deletes all but the newest previous versions and the one
that was being served.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Sequence

import pyarrow.parquet as pq

from src.catalog import coverage
from src.catalog.names import CURRENT, DATED, SUFFIX
from src.common.album_order import ALBUM_ORDER
from src.common.mbid import mbid_key
from src.common.names import facet_slug

BATCH = 20_000
KEEP_PREVIOUS = 2
# Floors of a real build, from the command line; ``build`` itself asks for no albums or
# recordings. About half of the 36.8M recordings the 2026-12-03 dumps hold.
MIN_ARTISTS = 3_000_000
MIN_ALBUMS = 4_000_000
MIN_RECORDINGS = 20_000_000
SCHEMA = """
CREATE TABLE artists(
  mbid TEXT PRIMARY KEY, name TEXT, disambiguation TEXT, country TEXT, begin_date TEXT,
  end_date TEXT, rg_count INTEGER, local_priority INTEGER, has_genres INTEGER,
  profile_json TEXT, facets_json TEXT, principal_decades TEXT);
CREATE TABLE featured_labels(
  slug TEXT PRIMARY KEY, name TEXT, aliases_json TEXT, mbids_json TEXT, discogs_ids_json TEXT,
  tag_match TEXT, takes_genre INTEGER, albums_original INTEGER, albums_reissue INTEGER,
  albums_undated INTEGER, artists INTEGER);
CREATE TABLE album_labels(
  rg_mbid TEXT, artist_mbid TEXT, slug TEXT, label_mbid TEXT, role TEXT, confidence TEXT,
  sources_json TEXT, first_year INTEGER, first_year_editions INTEGER, first_year_total INTEGER,
  countries_json TEXT, PRIMARY KEY(rg_mbid, slug));
CREATE TABLE release_years(
  release_mbid TEXT PRIMARY KEY, rg_mbid TEXT, year INTEGER, first_year INTEGER) WITHOUT ROWID;
CREATE TABLE scenes(
  slug TEXT PRIMARY KEY, name TEXT, first_year INTEGER, last_year INTEGER, artists INTEGER);
CREATE TABLE scene_artists(slug TEXT, mbid TEXT, PRIMARY KEY(slug, mbid)) WITHOUT ROWID;
CREATE TABLE names(name_norm TEXT, mbid TEXT, kind TEXT);
CREATE VIRTUAL TABLE names_fts USING fts5(
  name_norm, mbid UNINDEXED, tokenize='unicode61 remove_diacritics 0');
CREATE TABLE albums(
  rg_mbid TEXT PRIMARY KEY, artist_mbid TEXT, title_norm TEXT, first_date TEXT, official INTEGER,
  profile_json TEXT, facets_json TEXT);
CREATE TABLE tracks(
  entity_id TEXT PRIMARY KEY, recording_mbid TEXT, artist_key TEXT, title_norm TEXT,
  profile_json TEXT, facets_json TEXT);
-- Columns, not profiles: 36.8M profile_json rows would be about 20 GB. The four
-- identifiers are 16-byte keys (see src/common/mbid.py); the service assembles the
-- TrackProfile on read. ``prominence`` stays NULL until it is computed.
CREATE TABLE recordings(
  recording_mbid BLOB PRIMARY KEY, artist_mbid BLOB, title TEXT, title_norm TEXT,
  release_mbid BLOB, rg_mbid BLOB, track_number INTEGER, disc_number INTEGER,
  length_ms INTEGER, genres_json TEXT, appearances INTEGER, prominence INTEGER) WITHOUT ROWID;
-- What the sources say about an entity beyond its profile, served in ``meta``. Ids are
-- 16-byte keys as in ``recordings`` (BLOB affinity keeps a non-UUID text as text).
CREATE TABLE signals(
  kind TEXT, mbid BLOB, signals_json TEXT, PRIMARY KEY(kind, mbid)) WITHOUT ROWID;
CREATE TABLE external_ids(mbid BLOB PRIMARY KEY, ids_json TEXT) WITHOUT ROWID;
CREATE TABLE vocabulary(term TEXT PRIMARY KEY);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
"""
# Created after loading, which is much faster than keeping them up to date. Both album
# indexes end in the order their lookups ask for: without it on the title index, SQLite
# prefers to walk the artist's whole discography to avoid sorting.
INDEXES = (
    f"CREATE INDEX albums_artist ON albums(artist_mbid, {ALBUM_ORDER})",
    f"CREATE INDEX albums_title ON albums(title_norm, artist_mbid, {ALBUM_ORDER})",
    "CREATE INDEX tracks_recording ON tracks(recording_mbid)",
    "CREATE INDEX album_labels_slug ON album_labels(slug, role, rg_mbid)",
    "CREATE INDEX album_labels_artist ON album_labels(artist_mbid)",
    "CREATE INDEX recordings_artist ON recordings(artist_mbid, title_norm)",
)
RECORDING_COLUMNS = ("recording_mbid", "artist_mbid", "title", "title_norm", "release_mbid",
                     "rg_mbid", "track_number", "disc_number", "length_ms", "genres_json",
                     "appearances")
RECORDING_KEYS = ("recording_mbid", "artist_mbid", "release_mbid", "rg_mbid")
# ``recordings_prominence.parquet``; its manifest count is ``prominence_recordings``.
RECORDING_PROMINENCE = "recordings_prominence"
# Written next to the canonical tables since the featured labels; older directories
# declare and hold neither.
DISCOGRAPHY_TABLES = ("album_labels", "release_years")
ALBUM_LABEL_COLUMNS = ("rg_mbid", "artist_mbid", "slug", "label_mbid", "role", "confidence",
                       "sources", "first_year", "first_year_editions", "first_year_total",
                       "countries")
RELEASE_YEAR_COLUMNS = ("release_mbid", "rg_mbid", "year", "first_year")


class CatalogError(RuntimeError):
    """The candidate catalog failed validation and was not published."""


@dataclass(frozen=True)
class Control:
    mbid: str
    country: str
    genre: str  # empty: only the country is checked


DEFAULT_CONTROLS = (Control("b071f9fa-14b0-4217-8e97-eb41da73f598", "United Kingdom", "rock"),)


def _check_sources(entity: str, published: set[str], facets: dict) -> None:
    unsourced = [facet for facet in published if not facets.get(facet, {}).get("sources")]
    if unsourced:
        raise CatalogError(f"{entity}: facets without a source: {sorted(unsourced)}")


# Tables a canonical directory may lack. Columns are named alike on both sides,
# the identifier first.
OPTIONAL_TABLES: dict[str, tuple[tuple[str, ...], Callable[[dict, dict], set[str]]]] = {
    "albums": (("rg_mbid", "artist_mbid", "title_norm", "first_date", "official",
                "profile_json", "facets_json"), coverage.album_facets),
    "tracks": (("entity_id", "recording_mbid", "artist_key", "title_norm", "profile_json",
                "facets_json"), coverage.track_facets),
}


def _checked(counts: Counter[str], table: str, entity: str, published: set[str],
             facets_json: str) -> None:
    """Require a source for every published facet, and count it."""
    _check_sources(entity, published, json.loads(facets_json))
    counts.update(f"{table}.{facet}" for facet in published)


def _load_optional(db: sqlite3.Connection, canonical: Path, table: str,
                   counts: Counter[str]) -> None:
    """Copy one optional table batch by batch, so memory does not grow with its size."""
    path = canonical / f"{table}.parquet"
    if not path.exists():
        return
    columns, published = OPTIONAL_TABLES[table]
    insert = (f"INSERT INTO {table} ({', '.join(columns)}) "
              f"VALUES ({', '.join('?' for _ in columns)})")
    for batch in pq.ParquetFile(path).iter_batches(BATCH, columns=list(columns)):
        rows = []
        for row in batch.to_pylist():
            _checked(counts, table, row[columns[0]],
                     published(row, json.loads(row["profile_json"])), row["facets_json"])
            rows.append(tuple(row[column] for column in columns))
        db.executemany(insert, rows)


def _load_recordings(db: sqlite3.Connection, canonical: Path) -> None:
    """Copy the recordings batch by batch, turning their identifiers into 16-byte keys."""
    insert = (f"INSERT INTO recordings ({', '.join(RECORDING_COLUMNS)}) "
              f"VALUES ({', '.join('?' for _ in RECORDING_COLUMNS)})")
    for rows in _batches(canonical / "recordings.parquet"):
        db.executemany(insert, [
            tuple(mbid_key(row[column]) if column in RECORDING_KEYS else row[column]
                  for column in RECORDING_COLUMNS) for row in rows])
    # The estimated prominence, written apart so recordings.parquet is written once; a
    # canonical without it leaves the column NULL.
    for rows in _batches(canonical / f"{RECORDING_PROMINENCE}.parquet"):
        db.executemany("UPDATE recordings SET prominence=? WHERE recording_mbid=?",
                       [(row["prominence"], mbid_key(row["recording_mbid"])) for row in rows])


def _load_signals(db: sqlite3.Connection, canonical: Path) -> None:
    """Load the signals and external identifiers; a canonical without them has none."""
    for rows in _batches(canonical / "signals.parquet"):
        db.executemany("INSERT INTO signals VALUES (?,?,?)",
                       [(r["kind"], mbid_key(r["mbid"]), r["signals_json"]) for r in rows])
    for rows in _batches(canonical / "external_ids.parquet"):
        db.executemany("INSERT INTO external_ids VALUES (?,?)",
                       [(mbid_key(r["mbid"]), r["ids_json"]) for r in rows])


def _read_list(path: Path) -> list:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _batches(path: Path) -> Iterator[list[dict]]:
    if path.exists():
        for batch in pq.ParquetFile(path).iter_batches(BATCH):
            yield batch.to_pylist()


def _json(value: list) -> str:
    return json.dumps(value, ensure_ascii=False)


def _load_featured_labels(db: sqlite3.Connection, canonical: Path) -> set[str]:
    """Load the registry the canonical was built with; return its slugs."""
    rows = [(facet_slug(entry["facet"]), entry["facet"], _json(entry["aliases"]),
             _json(entry["mbids"]), _json(entry["discogs_ids"]), entry["tag_match"],
             int(entry["takes_genre"]))
            for entry in _read_list(canonical / "featured_labels.json")]
    db.executemany(
        "INSERT INTO featured_labels(slug, name, aliases_json, mbids_json, discogs_ids_json, "
        "tag_match, takes_genre) VALUES (?,?,?,?,?,?,?)", rows)
    return {row[0] for row in rows}


def _load_discography(db: sqlite3.Connection, canonical: Path) -> None:
    """Load the label relations, rejecting any without a source or a listed label."""
    known = _load_featured_labels(db, canonical)
    insert = f"INSERT INTO album_labels VALUES ({','.join('?' * len(ALBUM_LABEL_COLUMNS))})"
    for rows in _batches(canonical / "album_labels.parquet"):
        values = []
        for row in rows:
            relation = f"{row['rg_mbid']} on {row['slug']}"
            if not row["sources"]:
                raise CatalogError(f"label relation without a source: {relation}")
            if row["slug"] not in known:
                raise CatalogError(f"label relation of an unlisted label: {relation}")
            values.append(tuple(
                _json(row[column]) if column in ("sources", "countries") else row[column]
                for column in ALBUM_LABEL_COLUMNS))
        db.executemany(insert, values)
    for rows in _batches(canonical / "release_years.parquet"):
        db.executemany("INSERT INTO release_years VALUES (?,?,?,?)",
                       [tuple(row[column] for column in RELEASE_YEAR_COLUMNS) for row in rows])


def _count_featured_labels(db: sqlite3.Connection) -> None:
    of_label = "FROM album_labels a WHERE a.slug = featured_labels.slug AND a.role"
    db.execute(f"""
      UPDATE featured_labels SET
        albums_original = (SELECT count(*) {of_label} = 'original'),
        albums_reissue = (SELECT count(*) {of_label} = 'reissue'),
        albums_undated = (SELECT count(*) {of_label} = 'undated'),
        artists = (SELECT count(DISTINCT a.artist_mbid) {of_label} = 'original')""")


def _load_scene_definitions(db: sqlite3.Connection, canonical: Path) -> None:
    """The scenes with a reviewed definition; their names win over the profiles' spellings."""
    db.executemany(
        "INSERT OR IGNORE INTO scenes(slug, name, first_year, last_year) VALUES (?,?,?,?)",
        [(slug, scene["name"], scene["first_year"], scene["last_year"])
         for scene in _read_list(canonical / "scenes.json")
         if (slug := facet_slug(scene["name"]))])


def _load_scene_artists(db: sqlite3.Connection, found: list[tuple[str, str, str]]) -> None:
    """``found`` are the ``(slug, name, mbid)`` of the scenes published in profiles."""
    db.executemany("INSERT OR IGNORE INTO scenes(slug, name) VALUES (?,?)",
                   [(slug, name) for slug, name, _ in found])
    db.executemany("INSERT OR IGNORE INTO scene_artists VALUES (?,?)",
                   [(slug, mbid) for slug, _, mbid in found])


def _load(db: sqlite3.Connection, canonical: Path) -> None:
    """Fill the tables, rejecting any facet published without a source.

    The coverage of what is loaded goes to ``meta``.
    """
    counts: Counter[str] = Counter()
    _load_scene_definitions(db, canonical)
    for batch in pq.ParquetFile(canonical / "artists.parquet").iter_batches(BATCH):
        rows, scenes = [], []
        for row in batch.to_pylist():
            profile = json.loads(row["profile_json"])
            _checked(counts, "artists", row["mbid"], coverage.artist_facets(row, profile),
                     row["facets_json"])
            decades = row.get("principal_decades")
            rows.append((row["mbid"], row["name"], row["disambiguation"], row["country"],
                         row["begin_date"], row["end_date"], row["rg_count"],
                         int(row["local_priority"]), int(bool(profile["genres"])),
                         row["profile_json"], row["facets_json"],
                         None if decades is None else _json(decades)))
            scenes.extend((slug, name, row["mbid"]) for name in profile["scene"]
                          if (slug := facet_slug(name)))
        db.executemany("INSERT INTO artists VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        _load_scene_artists(db, scenes)
    db.execute("""UPDATE scenes SET artists =
                  (SELECT count(*) FROM scene_artists s WHERE s.slug = scenes.slug)""")
    for batch in pq.ParquetFile(canonical / "names.parquet").iter_batches(BATCH):
        db.executemany("INSERT INTO names VALUES (?,?,?)",
                       [(r["name_norm"], r["mbid"], r["kind"]) for r in batch.to_pylist()])
    db.execute("CREATE INDEX names_norm ON names(name_norm)")
    # Inserted most prolific first: search can take the first matches by rowid
    # instead of ranking every row that contains a common word.
    db.execute("""INSERT INTO names_fts(name_norm, mbid)
                  SELECT n.name_norm, n.mbid FROM names n JOIN artists a USING (mbid)
                  ORDER BY a.rg_count DESC, a.local_priority DESC, n.mbid""")
    terms = json.loads((canonical / "vocabulary.json").read_text(encoding="utf-8"))
    db.executemany("INSERT OR IGNORE INTO vocabulary VALUES (?)", [(term,) for term in terms])
    for table in OPTIONAL_TABLES:
        _load_optional(db, canonical, table, counts)
    _load_recordings(db, canonical)
    _load_signals(db, canonical)
    _load_discography(db, canonical)
    for index in INDEXES:
        db.execute(index)
    _count_featured_labels(db)
    counts.update(coverage.recording_counts(db))
    db.execute("INSERT INTO meta VALUES (?,?)", [coverage.META_KEY, json.dumps(dict(counts))])


def _check_integrity(db: sqlite3.Connection) -> None:
    try:
        problems = [row[0] for row in db.execute("PRAGMA integrity_check(10)")]
    except sqlite3.DatabaseError as error:
        raise CatalogError(f"integrity check failed: {error}") from error
    if problems != ["ok"]:
        raise CatalogError(f"integrity check failed: {'; '.join(problems)}")


def _count(db: sqlite3.Connection, table: str) -> int:
    return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _check_coverage(db: sqlite3.Connection, before: dict[str, int],
                    allow_drop: Sequence[str]) -> None:
    after = json.loads(db.execute("SELECT value FROM meta WHERE key=?",
                                  [coverage.META_KEY]).fetchone()[0])
    dropped = coverage.regressions(before, after, allow=allow_drop)
    if dropped:
        changes = "; ".join(f"{facet} {before[facet]:,} -> {after.get(facet, 0):,}"
                            for facet in dropped)
        raise CatalogError(f"coverage dropped by more than {coverage.MAX_DROP:.0%}: {changes}")


def _baseline_coverage(baseline: Path) -> dict[str, int]:
    try:
        return coverage.of(baseline)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        raise CatalogError(f"cannot read the baseline catalogue {baseline}: {error}") from error


def _check_discography(db: sqlite3.Connection, canonical: Path, manifest: dict) -> None:
    for table in DISCOGRAPHY_TABLES:
        if (declared := manifest.get(table)) is None:
            continue
        if not (canonical / f"{table}.parquet").exists():
            raise CatalogError(f"the manifest declares {table}, but {table}.parquet is missing")
        if (loaded := _count(db, table)) != declared:
            raise CatalogError(
                f"{loaded:,} {table} loaded, but the manifest declares {declared:,}")


def _check_recordings(db: sqlite3.Connection, canonical: Path, manifest: dict,
                      min_recordings: int) -> None:
    loaded = _count(db, "recordings")
    # A manifest written before the recordings declares none.
    if (declared := manifest.get("recordings")) is not None and loaded != declared:
        raise CatalogError(
            f"{loaded:,} recordings loaded, but the manifest declares {declared:,}")
    if loaded < min_recordings:
        raise CatalogError(f"only {loaded:,} recordings, expected at least {min_recordings:,}")
    # A manifest written before the prominence declares none.
    if (declared := manifest.get("prominence_recordings")) is None:
        return
    if declared and not (canonical / f"{RECORDING_PROMINENCE}.parquet").exists():
        raise CatalogError(f"the manifest declares {declared:,} estimates, but "
                           f"{RECORDING_PROMINENCE}.parquet is missing")
    joined = db.execute("SELECT count(*) FROM recordings WHERE prominence IS NOT NULL"
                        ).fetchone()[0]
    if joined != declared:
        raise CatalogError(f"{joined:,} recording estimates joined, but the manifest "
                           f"declares {declared:,}")


def _validate(db: sqlite3.Connection, canonical: Path, manifest: dict, min_artists: int,
              controls: list[Control], min_albums: int, min_recordings: int = 0) -> None:
    _check_integrity(db)
    _check_discography(db, canonical, manifest)
    count = _count(db, "artists")
    if count < min_artists:
        raise CatalogError(f"only {count:,} artists, expected at least {min_artists:,}")
    # A manifest written before albums and tracks declares neither.
    for table in OPTIONAL_TABLES:
        loaded, declared = _count(db, table), manifest.get(table)
        if declared is not None and loaded != declared:
            raise CatalogError(
                f"{loaded:,} {table} loaded, but the manifest declares {declared:,}")
    albums = _count(db, "albums")
    if albums < min_albums:
        raise CatalogError(f"only {albums:,} albums, expected at least {min_albums:,}")
    _check_recordings(db, canonical, manifest, min_recordings)
    for control in controls:
        row = db.execute("SELECT profile_json FROM artists WHERE mbid=?", [control.mbid]).fetchone()
        profile = json.loads(row[0]) if row else None
        if (profile is None or profile["origin"]["country"] != control.country
                or (control.genre and control.genre not in profile["genres"])):
            raise CatalogError(f"control case failed: {control}; found {profile}")


def _free_name(out_dir: Path, version: str) -> tuple[str, Path]:
    """Name the next publication of ``version``, numbered after every one still there.

    Pruning leaves gaps, and filling one would make the new file look old.
    """
    pattern = re.compile(re.escape(f"catalog-{version}") + SUFFIX)
    taken = [int(match.group(1) or 1) for path in out_dir.iterdir()
             if (match := pattern.fullmatch(path.name))]
    number = max(taken, default=0) + 1
    candidate = version if number == 1 else f"{version}-{number}"
    return candidate, out_dir / f"catalog-{candidate}.sqlite"


def _prune(out_dir: Path, published: Path, served: Path, keep_previous: int) -> None:
    """Delete the dated versions beyond the ``keep_previous`` newest besides ``published``.

    Newest means by catalog date, then by numeric suffix. ``served``, the resolved
    file in service before this publication, stays even when it falls outside them:
    after a rollback, or next to newer dates, it need not rank among the newest.
    """
    previous = sorted(
        ((match.group(1), int(match.group(2) or 1), path) for path in out_dir.iterdir()
         if (match := DATED.fullmatch(path.name)) and path.name != published.name
         and path.is_file() and not path.is_symlink()),
        reverse=True)
    for _, _, path in previous[keep_previous:]:
        if path.resolve() == served:
            continue
        path.unlink()
        print(f"Deleted old catalog {path}", flush=True)


def build(canonical: Path, out_dir: Path, min_artists: int, controls: list[Control],
          keep_previous: int = KEEP_PREVIOUS, min_albums: int = 0,
          baseline: Path | None = None, allow_drop: Sequence[str] = (),
          min_recordings: int = 0) -> Path:
    """Publish ``canonical`` as the current catalog.

    A candidate with fewer than ``min_artists`` artists, ``min_albums`` albums or
    ``min_recordings`` recordings, or
    losing facet coverage against ``baseline`` outside ``allow_drop``, is neither
    published nor followed by any deletion. Once it is published, only the
    ``keep_previous`` newest earlier versions stay, plus the one that was being served
    if it is not among them.
    """
    if keep_previous < 0:
        raise ValueError(f"keep_previous must not be negative: {keep_previous}")
    canonical, out_dir = Path(canonical), Path(out_dir)
    # Read first: an unreadable baseline should not cost a whole load.
    before = None if baseline is None else _baseline_coverage(Path(baseline))
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((canonical / "manifest.json").read_text(encoding="utf-8"))
    version, target = _free_name(out_dir, manifest["version"])
    temporary = out_dir / f".{target.name}.tmp"
    temporary.unlink(missing_ok=True)
    try:
        db = sqlite3.connect(temporary)
        try:
            db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;" + SCHEMA)
            _load(db, canonical)
            meta = {"catalog_version": version, "artists": manifest["artists"],
                    "with_genres": manifest["with_genres"],
                    **{table: _count(db, table) for table in (*OPTIONAL_TABLES, "recordings")},
                    "missing_sources": json.dumps(manifest["missing_sources"])}
            db.executemany("INSERT INTO meta VALUES (?,?)",
                           [(key, str(value)) for key, value in meta.items()])
            db.commit()
            _validate(db, canonical, manifest, min_artists, controls, min_albums,
                      min_recordings)
            if before is not None:
                _check_coverage(db, before, allow_drop)
        finally:
            db.close()
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    # Read just before the swap, so a rollback made during the build still counts.
    served = (out_dir / CURRENT).resolve()
    link = out_dir / f".{CURRENT}.link"
    link.unlink(missing_ok=True)
    os.symlink(target.name, link)
    os.replace(link, out_dir / CURRENT)
    _prune(out_dir, target, served, keep_previous)
    return target


def _non_negative(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError(f"must not be negative: {value}")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--canonical", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, default=Path("data/processed/catalog"))
    parser.add_argument("--min-artists", type=int, default=MIN_ARTISTS)
    parser.add_argument("--min-albums", type=_non_negative, default=MIN_ALBUMS,
                        help="fail, before publishing, with fewer albums (default: %(default)s; "
                             "0 publishes a canonical without albums)")
    parser.add_argument("--min-recordings", type=_non_negative, default=MIN_RECORDINGS,
                        help="fail, before publishing, with fewer recordings (default: "
                             "%(default)s; 0 publishes a canonical without recordings)")
    parser.add_argument("--keep-previous", type=_non_negative, default=KEEP_PREVIOUS,
                        help="earlier versions kept after publishing; older ones are deleted "
                             "(default: %(default)s)")
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--baseline", type=Path,
                            help="catalogue whose facet coverage must not drop "
                                 "(default: the one served in --out-dir)")
    comparison.add_argument("--no-baseline", action="store_true",
                            help="publish without comparing coverage")
    parser.add_argument("--allow-drop", action="append", default=[], metavar="TABLE.FACET",
                        help="a facet allowed to drop; may be repeated")
    args = parser.parse_args()
    baseline = args.baseline
    if baseline is None and not args.no_baseline and (args.out_dir / CURRENT).exists():
        baseline = args.out_dir / CURRENT
    published = build(args.canonical, args.out_dir, args.min_artists, list(DEFAULT_CONTROLS),
                      keep_previous=args.keep_previous, min_albums=args.min_albums,
                      baseline=baseline, allow_drop=args.allow_drop,
                      min_recordings=args.min_recordings)
    print(f"Published {published} ({published.stat().st_size / 1e9:.2f} GB)")


if __name__ == "__main__":
    main()
