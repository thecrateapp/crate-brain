"""Stream MusicBrainz label and place JSON-line tar.xz dumps.

Superseded for labels by ``src.etl.extract_mb_labels``; places have no replacement
and the catalog does not use them. Kept for reference; the catalog never reads its
output.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Iterator

import duckdb
try:
    from .streaming_tar import iter_jsonl_member
except ImportError:
    from streaming_tar import iter_jsonl_member


def json_records(path: Path, member_name: str, xz_threads: int = 0) -> Iterator[tuple[int, dict[str, Any]]]:
    yield from iter_jsonl_member(path, member_name, xz_threads=xz_threads)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--labels", type=Path, default=Path("data/label.tar.xz"))
    ap.add_argument("--places", type=Path, default=Path("data/place.tar.xz"))
    ap.add_argument("--db", type=Path, default=Path("data/processed/music_kb.duckdb"))
    ap.add_argument("--batch-size", type=int, default=20000)
    ap.add_argument("--xz-threads", type=int, default=0)
    args = ap.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    db = duckdb.connect(str(args.db))
    db.execute("CREATE TABLE IF NOT EXISTS mb_labels (mbid VARCHAR PRIMARY KEY, name VARCHAR, sort_name VARCHAR, label_type VARCHAR, area VARCHAR, life_begin VARCHAR, life_end VARCHAR, life_ended BOOLEAN, tags_json JSON, aliases_json JSON)")
    db.execute("CREATE TABLE IF NOT EXISTS mb_label_tags (mbid VARCHAR, tag VARCHAR, votes BIGINT)")
    db.execute("CREATE TABLE IF NOT EXISTS mb_label_urls (mbid VARCHAR, relation_type VARCHAR, url VARCHAR)")
    db.execute("CREATE TABLE IF NOT EXISTS mb_places (mbid VARCHAR PRIMARY KEY, name VARCHAR, place_type VARCHAR, address VARCHAR, area VARCHAR, begin_date VARCHAR, end_date VARCHAR, ended BOOLEAN, latitude DOUBLE, longitude DOUBLE)")
    db.execute("CREATE TABLE IF NOT EXISTS mb_place_urls (mbid VARCHAR, relation_type VARCHAR, url VARCHAR)")
    db.execute("CREATE TABLE IF NOT EXISTS mb_reference_progress (source_key VARCHAR PRIMARY KEY, last_line BIGINT, completed BOOLEAN, updated_at TIMESTAMP DEFAULT current_timestamp)")
    try:
        if args.labels.exists():
            ingest(db, args.labels, "label", "mbdump/label", args.batch_size, args.xz_threads)
        if args.places.exists():
            ingest(db, args.places, "place", "mbdump/place", args.batch_size, args.xz_threads)
    finally:
        db.close()


def ingest(db, path: Path, entity: str, member_name: str, batch_size: int, xz_threads: int) -> None:
    source_key = f"{path.name}:{path.stat().st_size}"
    state = db.execute("SELECT last_line,completed FROM mb_reference_progress WHERE source_key=?", [source_key]).fetchone()
    if state and state[1]:
        print(f"MusicBrainz {entity} source already complete", flush=True)
        return
    last_line = int(state[0]) if state else 0
    main_rows, tags, urls = [], [], []
    batch_last = last_line
    count = 0
    for line_no, item in json_records(path, member_name, xz_threads):
        if line_no <= last_line:
            continue
        mbid = item.get("id")
        if mbid:
            life = item.get("life-span") or {}
            if entity == "label":
                main_rows.append((mbid, item.get("name"), item.get("sort-name"), item.get("type"),
                                  (item.get("area") or {}).get("name"), life.get("begin"), life.get("end"),
                                  life.get("ended"), json.dumps(item.get("tags") or [], ensure_ascii=False),
                                  json.dumps(item.get("aliases") or [], ensure_ascii=False)))
                tags.extend((mbid, t["name"], int(t.get("count") or 0))
                            for t in (item.get("tags") or []) if isinstance(t, dict) and t.get("name"))
            else:
                coordinates = item.get("coordinates") or {}
                main_rows.append((mbid, item.get("name"), item.get("type"), item.get("address"),
                                  (item.get("area") or {}).get("name"), life.get("begin"), life.get("end"),
                                  life.get("ended"), coordinates.get("latitude"), coordinates.get("longitude")))
            for relation in item.get("relations") or []:
                url = relation.get("url")
                resource = url.get("resource") if isinstance(url, dict) else None
                if resource:
                    urls.append((mbid, relation.get("type"), resource))
            count += 1
        batch_last = line_no
        if line_no - last_line >= batch_size:
            flush(db, entity, main_rows, tags, urls, source_key, batch_last, False)
            main_rows, tags, urls = [], [], []
            last_line = batch_last
            print(f"MusicBrainz {entity}: checkpoint at input line {last_line:,}", flush=True)
    flush(db, entity, main_rows, tags, urls, source_key, batch_last, True)
    print(f"MusicBrainz {entity} import complete: {count:,} new entities", flush=True)


def flush(db, entity, main_rows, tags, urls, source_key, last_line, complete):
    db.execute("BEGIN TRANSACTION")
    if entity == "label":
        if main_rows:
            db.executemany("INSERT OR REPLACE INTO mb_labels VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", main_rows)
        if tags:
            db.executemany("INSERT INTO mb_label_tags VALUES (?, ?, ?)", tags)
        if urls:
            db.executemany("INSERT INTO mb_label_urls VALUES (?, ?, ?)", urls)
    else:
        if main_rows:
            db.executemany("INSERT OR REPLACE INTO mb_places VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", main_rows)
        if urls:
            db.executemany("INSERT INTO mb_place_urls VALUES (?, ?, ?)", urls)
    db.execute("INSERT OR REPLACE INTO mb_reference_progress VALUES (?, ?, ?, current_timestamp)",
               [source_key, last_line, complete])
    db.execute("COMMIT")


if __name__ == "__main__":
    main()
