"""Stream Last.fm tag associations and attribute mapped tracks to artists.

The bundled Last.fm tag DB uses Million Song Dataset ``TR...`` track IDs; only
IDs present in lastfm_subset.zip have an artist name, so output coverage is
explicitly limited to that bridge rather than guessed from MBIDs.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import unicodedata
import zipfile
from collections import defaultdict
from pathlib import Path

import duckdb


def normalize(name: str) -> str:
    value = unicodedata.normalize("NFKC", name).casefold()
    return " ".join(re.findall(r"[\w]+", value, flags=re.UNICODE))


def zip_track_artists(path: Path) -> dict[str, str]:
    mapping = {}
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if not name.endswith(".json"):
                continue
            tid = Path(name).stem
            with archive.open(name) as src:
                try:
                    artist = json.load(src).get("artist")
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
            if artist:
                mapping[tid] = artist
    return mapping


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tags-db", type=Path, default=Path("data/lastfm_tags.db"))
    ap.add_argument("--subset-zip", type=Path, default=Path("data/lastfm_subset.zip"))
    ap.add_argument("--out", type=Path, default=Path("data/processed/lastfm_staging.duckdb"))
    ap.add_argument("--batch-tracks", type=int, default=500)
    args = ap.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    signature = f"{args.tags_db.name}:{args.tags_db.stat().st_size}|{args.subset_zip.name}:{args.subset_zip.stat().st_size}"
    out = duckdb.connect(str(args.out))
    out.execute("""
      CREATE TABLE IF NOT EXISTS lastfm_artist_tags (
        source_key VARCHAR, normalized_artist VARCHAR, artist_name VARCHAR, tag VARCHAR,
        weight_sum DOUBLE, track_support BIGINT,
        PRIMARY KEY(source_key, normalized_artist, tag)
      )
    """)
    out.execute("""
      CREATE TABLE IF NOT EXISTS lastfm_progress (
        source_key VARCHAR PRIMARY KEY, last_track_index BIGINT, mapped_tracks BIGINT,
        completed BOOLEAN, updated_at TIMESTAMP DEFAULT current_timestamp
      )
    """)
    progress = out.execute("SELECT last_track_index,completed FROM lastfm_progress WHERE source_key=?",
                           [signature]).fetchone()
    if progress and progress[1]:
        print(f"Last.fm source already complete: {signature}")
        out.close()
        return

    artist_by_tid = zip_track_artists(args.subset_zip)
    src = sqlite3.connect(f"file:{args.tags_db.resolve()}?mode=ro", uri=True)
    tids_by_id = {}
    tids = list(artist_by_tid)
    for start in range(0, len(tids), 400):
        chunk = tids[start:start + 400]
        slots = ",".join("?" for _ in chunk)
        for rowid, tid in src.execute(f"SELECT rowid,tid FROM tids WHERE tid IN ({slots})", chunk):
            tids_by_id[int(rowid)] = (tid, artist_by_tid[tid])
    ordered = sorted(tids_by_id.items())
    last_index = int(progress[0]) if progress else 0
    total_mapped = len(ordered)
    mapped_per_chunk = last_index
    artist_by_mapped_tid = {tid: artist for tid, artist in artist_by_tid.items()}

    for start in range(last_index, len(ordered), args.batch_tracks):
        batch = ordered[start:start + args.batch_tracks]
        rowids = [rowid for rowid, _ in batch]
        slots = ",".join("?" for _ in rowids)
        sql = f"""
          SELECT x.tid,t.tag,v.val
          FROM tid_tag v JOIN tids x ON x.rowid=v.tid JOIN tags t ON t.rowid=v.tag
          WHERE v.tid IN ({slots})
        """
        aggregate = defaultdict(lambda: [0.0, 0, ""])
        for tid, tag, weight in src.execute(sql, rowids):
            artist = artist_by_mapped_tid.get(tid)
            if not artist:
                continue
            key = (normalize(artist), str(tag).strip().casefold())
            aggregate[key][0] += float(weight or 0)
            aggregate[key][1] += 1
            aggregate[key][2] = artist
        out.execute("BEGIN TRANSACTION")
        if aggregate:
            out.executemany("""
              INSERT INTO lastfm_artist_tags VALUES (?, ?, ?, ?, ?, ?)
              ON CONFLICT(source_key,normalized_artist,tag) DO UPDATE SET
                weight_sum=lastfm_artist_tags.weight_sum+excluded.weight_sum,
                track_support=lastfm_artist_tags.track_support+excluded.track_support,
                artist_name=excluded.artist_name
            """, [(signature, norm, artist, tag, vals[0], vals[1])
                  for (norm, tag), vals in aggregate.items() for artist in [vals[2]]])
        mapped_per_chunk += len(batch)
        out.execute("""
          INSERT OR REPLACE INTO lastfm_progress(source_key,last_track_index,mapped_tracks,completed,updated_at)
          VALUES (?, ?, ?, ?, current_timestamp)
        """, [signature, start + len(batch), mapped_per_chunk, start + len(batch) == len(ordered)])
        out.execute("COMMIT")
        print(f"Last.fm mapped tracks {start + len(batch):,}/{len(ordered):,}", flush=True)
    src.close()
    out.close()
    print(f"Wrote Last.fm tags for {len(artist_by_tid):,} subset tracks -> {args.out}")


if __name__ == "__main__":
    main()
