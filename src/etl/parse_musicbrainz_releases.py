"""Stream MusicBrainz release JSON lines into the shared knowledge DuckDB.

Superseded by ``src.etl.extract_mb_releases``, which writes the Parquet snapshot
the catalog is built from. Kept for reference; the catalog never reads its output.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
from typing import Any, Iterator

import duckdb
try:
    from .streaming_tar import iter_jsonl_member
except ImportError:
    from streaming_tar import iter_jsonl_member


def release_records(path: Path, start_after: int = 0, xz_threads: int = 0) -> Iterator[tuple[int, dict[str, Any]]]:
    yield from iter_jsonl_member(path, "mbdump/release", start_after=start_after,
                                 xz_threads=xz_threads)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--releases", type=Path, default=Path("data/release.tar.xz"))
    ap.add_argument("--db", type=Path, default=Path("data/processed/music_kb.duckdb"))
    ap.add_argument("--batch-size", type=int, default=20000)
    ap.add_argument("--xz-threads", type=int, default=0,
                    help="xz decoder threads (0 uses all available; 1 uses Python LZMA)")
    ap.add_argument("--artist-mbids-file", type=Path,
                    help="optional newline-delimited MBID allowlist; only retain matching releases")
    args = ap.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    db = duckdb.connect(str(args.db))
    db.execute("""
      CREATE TABLE IF NOT EXISTS mb_releases (
        release_mbid VARCHAR PRIMARY KEY, title VARCHAR, release_group_mbid VARCHAR,
        date VARCHAR, country VARCHAR, status VARCHAR
      )
    """)
    db.execute("""
      CREATE TABLE IF NOT EXISTS mb_release_artists (
        edge_key VARCHAR PRIMARY KEY, release_mbid VARCHAR, artist_mbid VARCHAR, credited_name VARCHAR
      )
    """)
    db.execute("""
      CREATE TABLE IF NOT EXISTS mb_release_labels (
        edge_key VARCHAR PRIMARY KEY, release_mbid VARCHAR, label_mbid VARCHAR,
        label_name VARCHAR, catalog_number VARCHAR
      )
    """)
    db.execute("""
      CREATE TABLE IF NOT EXISTS mb_release_progress (
        source_key VARCHAR PRIMARY KEY, last_line BIGINT, completed BOOLEAN,
        updated_at TIMESTAMP DEFAULT current_timestamp
      )
    """)
    artist_allowlist = None
    if args.artist_mbids_file:
        artist_allowlist = {line.strip().lower() for line in args.artist_mbids_file.read_text().splitlines() if line.strip()}
        print(f"Filtering releases to {len(artist_allowlist):,} artist MBIDs", flush=True)
    filter_key = "all"
    if artist_allowlist is not None:
        digest = hashlib.sha256("\n".join(sorted(artist_allowlist)).encode()).hexdigest()[:16]
        filter_key = f"artists-{digest}"
    source_key = f"{args.releases.name}:{args.releases.stat().st_size}:{filter_key}"
    state = db.execute("SELECT last_line,completed FROM mb_release_progress WHERE source_key=?", [source_key]).fetchone()
    if state and state[1]:
        print(f"MusicBrainz release source already complete: {source_key}")
        db.close()
        return
    last_line = int(state[0]) if state else 0
    releases, artists, labels = [], [], []
    batch_last_line = last_line
    written = 0
    for line_no, row in release_records(args.releases, start_after=last_line,
                                        xz_threads=args.xz_threads):
        release_mbid = row.get("id")
        credits = row.get("artist-credit") or []
        matched_credits = []
        for credit in credits:
            if isinstance(credit, dict):
                artist = credit.get("artist") or {}
                if artist.get("id") and (artist_allowlist is None or artist["id"].lower() in artist_allowlist):
                    matched_credits.append((artist, credit))
        if release_mbid and (artist_allowlist is None or matched_credits):
            group = row.get("release-group") or {}
            releases.append((release_mbid, row.get("title"), group.get("id"), row.get("date"),
                             row.get("country"), row.get("status")))
            for artist, credit in matched_credits:
                credited_name = credit.get("name") or artist.get("name")
                artists.append((f"{release_mbid}:{artist['id']}:{credited_name or ''}", release_mbid,
                                artist["id"], credited_name))
            for info in row.get("label-info") or []:
                label = info.get("label") or {}
                label_mbid, label_name, catalog = label.get("id"), label.get("name"), info.get("catalog-number")
                labels.append((f"{release_mbid}:{label_mbid or ''}:{label_name or ''}:{catalog or ''}",
                               release_mbid, label_mbid, label_name, catalog))
            written += 1
        batch_last_line = line_no
        if line_no - last_line >= args.batch_size:
            flush(db, releases, artists, labels, source_key, batch_last_line, False)
            releases, artists, labels = [], [], []
            last_line = batch_last_line
            print(f"MusicBrainz releases checkpoint at line {last_line:,}; {written:,} releases this run", flush=True)
    flush(db, releases, artists, labels, source_key, batch_last_line, True)
    db.close()
    print(f"Finished: {written:,} releases this run -> {args.db}")


def flush(db, releases, artists, labels, source_key, last_line, completed):
    db.execute("BEGIN TRANSACTION")
    if releases:
        db.executemany("INSERT OR REPLACE INTO mb_releases VALUES (?, ?, ?, ?, ?, ?)", releases)
    if artists:
        db.executemany("INSERT OR REPLACE INTO mb_release_artists VALUES (?, ?, ?, ?)", artists)
    if labels:
        db.executemany("INSERT OR REPLACE INTO mb_release_labels VALUES (?, ?, ?, ?, ?)", labels)
    db.execute("""
      INSERT OR REPLACE INTO mb_release_progress(source_key,last_line,completed,updated_at)
      VALUES (?, ?, ?, current_timestamp)
    """, [source_key, last_line, completed])
    db.execute("COMMIT")


if __name__ == "__main__":
    main()
