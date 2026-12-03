"""Build the read-only SQLite catalog, validate it and publish it atomically.

Publishing permanently deletes all but the newest previous versions and the one
that was being served.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import pyarrow.parquet as pq

BATCH = 20_000
CURRENT = "catalog.sqlite"
KEEP_PREVIOUS = 2
# The unsuffixed name is the first publication of its version; later ones count from 2.
SUFFIX = r"(?:-([2-9]|[1-9]\d+))?\.sqlite"
# Only dated versions can be ordered, so only they are ever deleted.
DATED = re.compile(r"catalog-(\d{4}-\d{2}-\d{2})" + SUFFIX)
SCHEMA = """
CREATE TABLE artists(
  mbid TEXT PRIMARY KEY, name TEXT, disambiguation TEXT, country TEXT, begin_date TEXT,
  end_date TEXT, rg_count INTEGER, local_priority INTEGER, has_genres INTEGER,
  profile_json TEXT, facets_json TEXT);
CREATE TABLE names(name_norm TEXT, mbid TEXT, kind TEXT);
CREATE VIRTUAL TABLE names_fts USING fts5(
  name_norm, mbid UNINDEXED, tokenize='unicode61 remove_diacritics 0');
CREATE TABLE vocabulary(term TEXT PRIMARY KEY);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
"""


class CatalogError(RuntimeError):
    """The candidate catalog failed validation and was not published."""


@dataclass(frozen=True)
class Control:
    mbid: str
    country: str
    genre: str  # empty: only the country is checked


DEFAULT_CONTROLS = (Control("b071f9fa-14b0-4217-8e97-eb41da73f598", "United Kingdom", "rock"),)


def _non_empty_facets(profile: dict) -> set[str]:
    values = {
        "origin.country": profile["origin"]["country"], "origin.city": profile["origin"]["city"],
        "era": profile["era"]["active_decades"], "era.peak": profile["era"]["peak_era"],
        "genres": profile["genres"], "scene": profile["scene"], "mood": profile["mood"],
        "labels": profile["labels"], "language": profile["language"],
        "rhythm": profile["rhythm"]["tempo_profile"] or profile["rhythm"]["feel"],
        "sonic_traits": profile["sonic_traits"], "sonic_peers": profile["sonic_peers"]}
    return {facet for facet, value in values.items() if value}


def _load(db: sqlite3.Connection, canonical: Path) -> None:
    """Fill the tables, rejecting any facet published without a source."""
    for batch in pq.ParquetFile(canonical / "artists.parquet").iter_batches(BATCH):
        rows = []
        for row in batch.to_pylist():
            profile = json.loads(row["profile_json"])
            facets = json.loads(row["facets_json"])
            unsourced = [f for f in _non_empty_facets(profile)
                         if not facets.get(f, {}).get("sources")]
            if unsourced:
                raise CatalogError(f"{row['mbid']}: facets without a source: {sorted(unsourced)}")
            rows.append((row["mbid"], row["name"], row["disambiguation"], row["country"],
                         row["begin_date"], row["end_date"], row["rg_count"],
                         int(row["local_priority"]), int(bool(profile["genres"])),
                         row["profile_json"], row["facets_json"]))
        db.executemany("INSERT INTO artists VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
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


def _check_integrity(db: sqlite3.Connection) -> None:
    try:
        problems = [row[0] for row in db.execute("PRAGMA integrity_check(10)")]
    except sqlite3.DatabaseError as error:
        raise CatalogError(f"integrity check failed: {error}") from error
    if problems != ["ok"]:
        raise CatalogError(f"integrity check failed: {'; '.join(problems)}")


def _validate(db: sqlite3.Connection, min_artists: int, controls: list[Control]) -> None:
    _check_integrity(db)
    count = db.execute("SELECT count(*) FROM artists").fetchone()[0]
    if count < min_artists:
        raise CatalogError(f"only {count:,} artists, expected at least {min_artists:,}")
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
          keep_previous: int = KEEP_PREVIOUS) -> Path:
    """Publish ``canonical`` as the current catalog.

    Once it is published, only the ``keep_previous`` newest earlier versions stay,
    plus the one that was being served if it is not among them.
    """
    if keep_previous < 0:
        raise ValueError(f"keep_previous must not be negative: {keep_previous}")
    canonical, out_dir = Path(canonical), Path(out_dir)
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
                    "missing_sources": json.dumps(manifest["missing_sources"])}
            db.executemany("INSERT INTO meta VALUES (?,?)",
                           [(key, str(value)) for key, value in meta.items()])
            db.commit()
            _validate(db, min_artists, controls)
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--canonical", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, default=Path("data/processed/catalog"))
    parser.add_argument("--min-artists", type=int, default=3_000_000)
    args = parser.parse_args()
    published = build(args.canonical, args.out_dir, args.min_artists, list(DEFAULT_CONTROLS))
    print(f"Published {published} ({published.stat().st_size / 1e9:.2f} GB)")


if __name__ == "__main__":
    main()
