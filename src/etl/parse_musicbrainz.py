"""Stream the JSON-lines artist member of a MusicBrainz .tar.xz dump."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Iterator

import duckdb
try:
    from .incremental import content_hash, existing_hashes, upsert_hashes
except ImportError:
    from incremental import content_hash, existing_hashes, upsert_hashes
try:
    from .streaming_tar import iter_jsonl_member
except ImportError:
    from streaming_tar import iter_jsonl_member


def artist_records(path: Path, start_after: int = 0, xz_threads: int = 0) -> Iterator[tuple[int, dict[str, Any]]]:
    """Yield artist JSON objects via a streamed, optionally parallel XZ reader."""
    yield from iter_jsonl_member(path, "mbdump/artist", start_after=start_after,
                                 xz_threads=xz_threads)


def relation_urls(mbid: str, relations: list[dict[str, Any]]):
    for relation in relations:
        url = relation.get("url")
        resource = url.get("resource") if isinstance(url, dict) else None
        if resource:
            yield (mbid, relation.get("type"), resource)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--artist", type=Path, default=Path("data/artist.tar.xz"))
    ap.add_argument("--db", type=Path, default=Path("data/processed/music_kb.duckdb"))
    ap.add_argument("--batch-size", type=int, default=20000)
    ap.add_argument("--xz-threads", type=int, default=0,
                    help="xz decoder threads (0 uses all available; 1 uses Python LZMA)")
    ap.add_argument("--seed-hashes-from-current", action="store_true",
                    help="one-time baseline from existing MusicBrainz artist/tags/URLs; do this before importing a newer snapshot")
    args = ap.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    db = duckdb.connect(str(args.db))
    db.execute("""
      CREATE TABLE IF NOT EXISTS mb_artists (
        mbid VARCHAR PRIMARY KEY, name VARCHAR, sort_name VARCHAR, artist_type VARCHAR,
        gender VARCHAR, area VARCHAR, country VARCHAR, begin_area VARCHAR, end_area VARCHAR,
        life_begin VARCHAR, life_end VARCHAR, life_ended BOOLEAN, disambiguation VARCHAR,
        tags_json JSON, genres_json JSON, aliases_json JSON
      )
    """)
    db.execute("CREATE TABLE IF NOT EXISTS mb_artist_tags (mbid VARCHAR, tag VARCHAR, votes BIGINT)")
    db.execute("CREATE TABLE IF NOT EXISTS mb_artist_urls (mbid VARCHAR, relation_type VARCHAR, url VARCHAR)")
    db.execute("CREATE TABLE IF NOT EXISTS mb_artist_tags_import (mbid VARCHAR, tag VARCHAR, votes BIGINT)")
    db.execute("CREATE TABLE IF NOT EXISTS mb_artist_urls_import (mbid VARCHAR, relation_type VARCHAR, url VARCHAR)")
    db.execute("""
      CREATE TABLE IF NOT EXISTS mb_artist_entity_hashes (
        source VARCHAR, entity_id VARCHAR, content_hash VARCHAR,
        updated_at TIMESTAMP DEFAULT current_timestamp, PRIMARY KEY(source,entity_id)
      )
    """)
    db.execute("""
      CREATE TABLE IF NOT EXISTS mb_artist_progress (
        source_key VARCHAR PRIMARY KEY, last_line BIGINT, completed BOOLEAN,
        updated_at TIMESTAMP DEFAULT current_timestamp
      )
    """)
    db.execute("CREATE TABLE IF NOT EXISTS mb_artist_run_modes (source_key VARCHAR PRIMARY KEY, incremental BOOLEAN)")
    db.execute("CREATE TABLE IF NOT EXISTS mb_artist_changes (source_key VARCHAR, mbid VARCHAR, changed_at TIMESTAMP DEFAULT current_timestamp, PRIMARY KEY(source_key,mbid))")
    source_key = f"{args.artist.name}:{args.artist.stat().st_size}"
    if args.seed_hashes_from_current:
        seed_current_hashes(db)
        db.close()
        return
    # Existing installations predate the hash index. Seed it from normalized
    # rows automatically once, so the first newer snapshot is a true diff.
    seed_current_hashes(db)
    state = db.execute("SELECT last_line,completed FROM mb_artist_progress WHERE source_key=?", [source_key]).fetchone()
    if state and state[1]:
        print(f"MusicBrainz artist source already complete: {source_key}")
        db.close()
        return
    mode_row = db.execute("SELECT incremental FROM mb_artist_run_modes WHERE source_key=?", [source_key]).fetchone()
    if mode_row:
        incremental_mode = bool(mode_row[0])
    else:
        incremental_mode = db.execute(
            "SELECT 1 FROM mb_artist_entity_hashes WHERE source='musicbrainz-artist' LIMIT 1"
        ).fetchone() is not None
        db.execute("INSERT OR REPLACE INTO mb_artist_run_modes VALUES (?, ?)", [source_key, incremental_mode])
    if not state:
        # Older runs may have committed data without a progress table. Preserve
        # those rows, replay the stream from its beginning, and build relation
        # tables off to the side so the old snapshot remains intact until the
        # replacement tables and final checkpoint commit atomically.
        db.execute("BEGIN TRANSACTION")
        db.execute("DELETE FROM mb_artist_tags_import")
        db.execute("DELETE FROM mb_artist_urls_import")
        db.execute("""
          INSERT OR REPLACE INTO mb_artist_progress(source_key,last_line,completed,updated_at)
          VALUES (?, 0, FALSE, current_timestamp)
        """, [source_key])
        db.execute("COMMIT")
        last_line = 0
        print("No checkpoint found; preserving artists and replaying source from line 1", flush=True)
    else:
        last_line = int(state[0])
    artists: list[tuple] = []
    tags_out: list[tuple] = []
    urls_out: list[tuple] = []
    hashes_out: list[tuple[str, str]] = []
    total = 0
    batch_last_line = last_line
    for line_no, artist in artist_records(args.artist, start_after=last_line,
                                          xz_threads=args.xz_threads):
        mbid, name = artist.get("id"), artist.get("name")
        if mbid and name:
            life = artist.get("life-span") or {}
            area = artist.get("area") or {}
            begin_area = artist.get("begin-area") or {}
            end_area = artist.get("end-area") or {}
            tags = artist.get("tags") or []
            genres = artist.get("genres") or []
            if tags or genres or area.get("name") or begin_area.get("name") or life.get("begin"):
                artist_row = (
                    mbid, name, artist.get("sort-name"), artist.get("type"), artist.get("gender"),
                    area.get("name"), artist.get("country"), begin_area.get("name"), end_area.get("name"),
                    life.get("begin"), life.get("end"), life.get("ended"), artist.get("disambiguation"),
                    json.dumps(tags, ensure_ascii=False), json.dumps(genres, ensure_ascii=False),
                    json.dumps(artist.get("aliases") or [], ensure_ascii=False),
                )
                artist_tags = [(mbid, tag["name"], int(tag.get("count") or 0))
                               for tag in tags if isinstance(tag, dict) and tag.get("name")]
                artist_urls = list(relation_urls(mbid, artist.get("relations") or []))
                artists.append(artist_row)
                tags_out.extend(artist_tags)
                urls_out.extend(artist_urls)
                hashes_out.append((mbid, artist_digest(artist_row, artist_tags, artist_urls)))
                total += 1
        batch_last_line = line_no
        if line_no - last_line >= args.batch_size:
            flush(db, artists, tags_out, urls_out, hashes_out, source_key, batch_last_line, False, incremental_mode)
            artists, tags_out, urls_out, hashes_out = [], [], [], []
            last_line = batch_last_line
            print(f"Checkpoint at input line {last_line:,}; {total:,} relevant artists in this run", flush=True)
    flush(db, artists, tags_out, urls_out, hashes_out, source_key, batch_last_line, True, incremental_mode)
    db.close()
    print(f"Finished: {total:,} new relevant artists -> {args.db}")


def artist_digest(artist_row, tags, urls) -> str:
    normalized = list(artist_row)
    for index in (13, 14, 15):
        if isinstance(normalized[index], str):
            try:
                normalized[index] = json.loads(normalized[index])
            except json.JSONDecodeError:
                pass
    return content_hash([normalized, sorted((row[1], row[2]) for row in tags),
                         sorted((row[1], row[2]) for row in urls)])


def seed_current_hashes(db) -> None:
    """Build a one-time baseline from the already-imported normalized tables."""
    source = "musicbrainz-artist"
    if db.execute("SELECT 1 FROM mb_artist_entity_hashes WHERE source=? LIMIT 1", [source]).fetchone():
        print("MusicBrainz artist hash baseline already exists; leaving it unchanged", flush=True)
        return
    cursor = db.execute("""SELECT mbid,name,sort_name,artist_type,gender,area,country,begin_area,end_area,
                          life_begin,life_end,life_ended,disambiguation,tags_json,genres_json,aliases_json
                          FROM mb_artists ORDER BY mbid""")
    total = 0
    while True:
        batch = cursor.fetchmany(5000)
        if not batch:
            break
        ids = [row[0] for row in batch]
        marks = ",".join("?" for _ in ids)
        tags_rows = db.execute(
            f"SELECT mbid,tag,votes FROM mb_artist_tags WHERE mbid IN ({marks})", ids
        ).fetchall()
        urls_rows = db.execute(
            f"SELECT mbid,relation_type,url FROM mb_artist_urls WHERE mbid IN ({marks})", ids
        ).fetchall()
        tags_by_id: dict[str, list[tuple]] = {}
        urls_by_id: dict[str, list[tuple]] = {}
        for mbid, tag, votes in tags_rows:
            tags_by_id.setdefault(mbid, []).append((tag, votes))
        for mbid, relation, url in urls_rows:
            urls_by_id.setdefault(mbid, []).append((relation, url))
        hash_rows = [(source, row[0], artist_digest(
            row, [(row[0], *tag) for tag in tags_by_id.get(row[0], [])],
            [(row[0], *url) for url in urls_by_id.get(row[0], [])]
        )) for row in batch]
        db.executemany("INSERT INTO mb_artist_entity_hashes(source,entity_id,content_hash) VALUES (?,?,?)", hash_rows)
        total += len(batch)
        if total % 100000 == 0:
            print(f"Seeded hashes for {total:,} existing MB artists", flush=True)
    print(f"Seeded baseline for {total:,} MB artists", flush=True)


def flush(db, artists, tags, urls, hashes, source_key, last_line, completed, incremental):
    db.execute("BEGIN TRANSACTION")
    source = "musicbrainz-artist"
    old_hashes = existing_hashes(db, "mb_artist_entity_hashes", source, (row[0] for row in hashes))
    changed = {mbid for mbid, digest in hashes if old_hashes.get(mbid) != digest}
    changed_artists = [row for row in artists if row[0] in changed]
    changed_tags = [row for row in tags if row[0] in changed]
    changed_urls = [row for row in urls if row[0] in changed]
    if incremental:
        if changed_artists:
            db.executemany("INSERT OR REPLACE INTO mb_artists VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", changed_artists)
            changed_ids = list(changed)
            marks = ",".join("?" for _ in changed_ids)
            db.execute(f"DELETE FROM mb_artist_tags WHERE mbid IN ({marks})", changed_ids)
            db.execute(f"DELETE FROM mb_artist_urls WHERE mbid IN ({marks})", changed_ids)
            if changed_tags:
                db.executemany("INSERT INTO mb_artist_tags VALUES (?, ?, ?)", changed_tags)
            if changed_urls:
                db.executemany("INSERT INTO mb_artist_urls VALUES (?, ?, ?)", changed_urls)
        upsert_hashes(db, "mb_artist_entity_hashes", source, ((mbid, digest) for mbid, digest in hashes))
    else:
        if artists:
            db.executemany("INSERT OR REPLACE INTO mb_artists VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", artists)
        if tags:
            db.executemany("INSERT INTO mb_artist_tags_import VALUES (?, ?, ?)", tags)
        if urls:
            db.executemany("INSERT INTO mb_artist_urls_import VALUES (?, ?, ?)", urls)
        upsert_hashes(db, "mb_artist_entity_hashes", source, ((mbid, digest) for mbid, digest in hashes))
    if changed:
        db.executemany("INSERT OR REPLACE INTO mb_artist_changes(source_key,mbid) VALUES (?,?)",
                       [(source_key, mbid) for mbid in changed])
    db.execute("""
      INSERT OR REPLACE INTO mb_artist_progress(source_key,last_line,completed,updated_at)
      VALUES (?, ?, ?, current_timestamp)
    """, [source_key, last_line, completed])
    if completed and not incremental:
        db.execute("CREATE OR REPLACE TABLE mb_artist_tags AS SELECT * FROM mb_artist_tags_import")
        db.execute("CREATE OR REPLACE TABLE mb_artist_urls AS SELECT * FROM mb_artist_urls_import")
        db.execute("DROP TABLE mb_artist_tags_import")
        db.execute("DROP TABLE mb_artist_urls_import")
    db.execute("COMMIT")
    if (changed if incremental else artists):
        print(f"  batch changed {len(changed) if incremental else len(artists):,} artists", flush=True)


if __name__ == "__main__":
    main()
