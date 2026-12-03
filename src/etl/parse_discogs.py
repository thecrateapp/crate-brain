"""Incrementally ingest Discogs XML dumps into an isolated DuckDB staging file.

All XML files are read through gzip + iterparse; only one artist, label, or
release element is retained at a time. Completed files are recorded so reruns
skip them, and batches are upserted for safe restart after interruption.

Superseded by ``src.etl.extract_discogs_artists``, ``extract_discogs_masters`` and
``extract_discogs_releases``; the labels dump has no replacement, as each release
carries its labels' IDs and names. Kept for reference; the catalog never reads its
output.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import duckdb
from lxml import etree as ET
try:
    from .incremental import content_hash, existing_hashes, upsert_hashes
except ImportError:
    from incremental import content_hash, existing_hashes, upsert_hashes

MBID_RE = re.compile(r"musicbrainz\.org/artist/([0-9a-f-]{36})", re.I)


def txt(element: ET.Element | None) -> str | None:
    if element is None or element.text is None:
        return None
    value = element.text.strip()
    return value or None


def children_text(element: ET.Element | None, path: str) -> list[str]:
    if element is None:
        return []
    return [v for node in element.findall(path) if (v := txt(node))]


def init_db(db: duckdb.DuckDBPyConnection) -> None:
    db.execute("""
      CREATE TABLE IF NOT EXISTS discogs_artists (
        discogs_artist_id BIGINT PRIMARY KEY, name VARCHAR, realname VARCHAR,
        profile VARCHAR, name_variations JSON, aliases JSON, urls JSON,
        musicbrainz_mbid VARCHAR
      )
    """)
    db.execute("""
      CREATE TABLE IF NOT EXISTS discogs_labels (
        discogs_label_id BIGINT PRIMARY KEY, name VARCHAR, profile VARCHAR,
        urls JSON, musicbrainz_mbid VARCHAR
      )
    """)
    db.execute("""
      CREATE TABLE IF NOT EXISTS discogs_releases (
        release_id BIGINT PRIMARY KEY, title VARCHAR, year INTEGER, country VARCHAR,
        status VARCHAR
      )
    """)
    db.execute("CREATE TABLE IF NOT EXISTS discogs_release_artists (edge_key VARCHAR PRIMARY KEY, release_id BIGINT, discogs_artist_id BIGINT)")
    db.execute("CREATE TABLE IF NOT EXISTS discogs_release_labels (edge_key VARCHAR PRIMARY KEY, release_id BIGINT, discogs_label_id BIGINT, label_name VARCHAR, catno VARCHAR)")
    db.execute("CREATE TABLE IF NOT EXISTS discogs_release_styles (edge_key VARCHAR PRIMARY KEY, release_id BIGINT, style VARCHAR, genre VARCHAR)")
    db.execute("""
      CREATE TABLE IF NOT EXISTS discogs_source_files (
        source_key VARCHAR PRIMARY KEY, path VARCHAR, size_bytes BIGINT,
        completed_at TIMESTAMP
      )
    """)
    db.execute("""
      CREATE TABLE IF NOT EXISTS discogs_source_progress (
        source_key VARCHAR PRIMARY KEY, last_record BIGINT, completed BOOLEAN,
        updated_at TIMESTAMP DEFAULT current_timestamp
      )
    """)
    db.execute("""
      CREATE TABLE IF NOT EXISTS discogs_artist_entity_hashes (
        source VARCHAR, entity_id VARCHAR, content_hash VARCHAR,
        updated_at TIMESTAMP DEFAULT current_timestamp, PRIMARY KEY(source,entity_id)
      )
    """)
    db.execute("CREATE TABLE IF NOT EXISTS discogs_artist_changes (source_key VARCHAR, discogs_artist_id BIGINT, changed_at TIMESTAMP DEFAULT current_timestamp, PRIMARY KEY(source_key,discogs_artist_id))")


def is_done(db, source_key: str, path: Path) -> bool:
    base_key = f"{path.name}:{path.stat().st_size}"
    if source_key == base_key:
        return db.execute("""
          SELECT 1 FROM discogs_source_files
          WHERE source_key=? OR (source_key=? AND size_bytes=?)
        """, [source_key, path.name, path.stat().st_size]).fetchone() is not None
    return db.execute("SELECT 1 FROM discogs_source_files WHERE source_key=?",
                      [source_key]).fetchone() is not None


def mark_done(db, path: Path, source_key: str) -> None:
    db.execute("INSERT OR REPLACE INTO discogs_source_files VALUES (?, ?, ?, current_timestamp)",
               [source_key, str(path), path.stat().st_size])


def stream_records(path: Path, record_tag: str, batch_size: int = 10000,
                   db_path: Path = Path("data/processed/discogs_staging.duckdb"),
                   artist_ids: set[int] | None = None,
                   artist_mbids: set[str] | None = None) -> int:
    """Stream record elements whose parent is the archive's document root."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = duckdb.connect(str(db_path))
    init_db(db)
    if record_tag == "release" and artist_mbids is not None:
        mbids = sorted(value.lower() for value in artist_mbids)
        if mbids:
            placeholders = ",".join("?" for _ in mbids)
            matches = db.execute(
                f"SELECT DISTINCT discogs_artist_id FROM discogs_artists "
                f"WHERE lower(musicbrainz_mbid) IN ({placeholders})", mbids
            ).fetchall()
        else:
            matches = []
        artist_ids = {int(row[0]) for row in matches}
        if not artist_ids:
            db.close()
            raise RuntimeError("No Discogs artist IDs matched the MBID allowlist; import artists first")
        print(f"Discogs MBID crosswalk selected {len(artist_ids):,} artist IDs", flush=True)
    if record_tag == "release" and artist_ids is not None and not artist_ids:
        db.close()
        raise RuntimeError("The Discogs release artist allowlist is empty")
    base_key = f"{path.name}:{path.stat().st_size}"
    source_key = base_key
    if record_tag == "release" and artist_ids is not None:
        digest = hashlib.sha256(",".join(map(str, sorted(artist_ids))).encode()).hexdigest()[:16]
        source_key = f"{base_key}:artists-{digest}"
    if is_done(db, source_key, path):
        print(f"Skip completed source: {path.name}")
        db.close()
        return 0

    incremental_artists = False
    if record_tag == "artist":
        has_hashes = db.execute("SELECT 1 FROM discogs_artist_entity_hashes LIMIT 1").fetchone()
        if not has_hashes:
            seed_discogs_artist_hashes(db)
            has_hashes = db.execute("SELECT 1 FROM discogs_artist_entity_hashes LIMIT 1").fetchone()
        incremental_artists = has_hashes is not None

    count = 0
    batch: list[tuple] = []
    progress = db.execute("SELECT last_record,completed FROM discogs_source_progress WHERE source_key=?",
                          [source_key]).fetchone()
    last_record = int(progress[0]) if progress else 0
    if progress and progress[1]:
        mark_done(db, path, source_key)
        db.close()
        return 0
    batch_last_record = last_record
    last_checkpoint = last_record
    with gzip.open(path, "rb") as source:
        expected_root = {"artist": "artists", "label": "labels", "release": "releases"}[record_tag]
        context = ET.iterparse(source, events=("end",), tag=record_tag, huge_tree=True)
        for _, elem in context:
            parent = elem.getparent()
            if parent is not None and parent.tag == expected_root:
                count += 1
                if count > last_record:
                    record_rows = parse_record(record_tag, elem, artist_ids=artist_ids)
                    batch.extend(record_rows)
                    batch_last_record = count
                if count - last_checkpoint >= batch_size:
                    write_batch(db, record_tag, batch, source_key, count, False, incremental_artists)
                    batch.clear()
                    last_checkpoint = count
                if count % 100000 == 0:
                    print(f"{path.name}: streamed {count:,} {record_tag} records", flush=True)
                elem.clear()
                # Release already processed top-level siblings from libxml2's tree.
                while elem.getprevious() is not None:
                    del parent[0]
            else:
                elem.clear()
    write_batch(db, record_tag, batch, source_key, count, True, incremental_artists)
    mark_done(db, path, source_key)
    db.close()
    print(f"Finished {path.name}: {count:,} {record_tag} records", flush=True)
    return count


def mbid_in_urls(urls: list[str]) -> str | None:
    for url in urls:
        match = MBID_RE.search(url)
        if match:
            return match.group(1).lower()
    return None


def parse_record(tag: str, elem: ET.Element, artist_ids: set[int] | None = None) -> list[tuple]:
    if tag == "artist":
        discogs_id = int(txt(elem.find("id")))
        urls = children_text(elem, "./urls/url")
        variations = children_text(elem, "./namevariations/name")
        aliases = [{"id": n.attrib.get("id"), "name": txt(n)} for n in elem.findall("./aliases/name")]
        return [(discogs_id, txt(elem.find("name")), txt(elem.find("realname")),
                 txt(elem.find("profile")), json.dumps(variations, ensure_ascii=False),
                 json.dumps(aliases, ensure_ascii=False), json.dumps(urls, ensure_ascii=False),
                 mbid_in_urls(urls))]
    if tag == "label":
        discogs_id = int(txt(elem.find("id")))
        urls = children_text(elem, "./urls/url")
        return [(discogs_id, txt(elem.find("name")), txt(elem.find("profile")),
                 json.dumps(urls, ensure_ascii=False), mbid_in_urls(urls))]
    if tag == "release":
        release_id = int(elem.attrib["id"])
        release_artist_ids = [int(value) for value in children_text(elem, "./artists/artist/id")
                              if value.isdigit()]
        if artist_ids is not None and not artist_ids.intersection(release_artist_ids):
            return []
        year_value = txt(elem.find("year"))
        try:
            year = int(year_value) if year_value else None
        except ValueError:
            year = None
        rows: list[tuple] = [("release", (release_id, txt(elem.find("title")), year,
                                          txt(elem.find("country")), txt(elem.find("status"))))]
        rows.extend(("release_artist", (f"{release_id}:{artist_id}", release_id, artist_id))
                    for artist_id in release_artist_ids
                    if artist_ids is None or artist_id in artist_ids)
        for label in elem.findall("./labels/label"):
            label_id = label.attrib.get("id")
            label_name = label.attrib.get("name")
            catno = label.attrib.get("catno")
            edge = f"{release_id}:{label_id or ''}:{label_name or ''}:{catno or ''}"
            rows.append(("release_label", (edge, release_id, int(label_id) if label_id and label_id.isdigit() else None,
                                           label_name, catno)))
        for i, style in enumerate(elem.findall("./styles/style")):
            rows.append(("release_style", (f"{release_id}:{i}", release_id, txt(style), None)))
        for i, genre in enumerate(elem.findall("./genres/genre")):
            rows.append(("release_style", (f"{release_id}:g:{i}", release_id, None, txt(genre))))
        return rows
    raise ValueError(f"Unsupported Discogs record type: {tag}")


def seed_discogs_artist_hashes(db) -> None:
    """One-time baseline so the next dated artists dump can be diffed."""
    cursor = db.execute("SELECT discogs_artist_id,name,realname,profile,name_variations,aliases,urls,musicbrainz_mbid FROM discogs_artists ORDER BY discogs_artist_id")
    total = 0
    while True:
        rows = cursor.fetchmany(10000)
        if not rows:
            break
        db.executemany(
            "INSERT INTO discogs_artist_entity_hashes(source,entity_id,content_hash) VALUES ('discogs-artists',?,?)",
            [(str(row[0]), discogs_artist_digest(row[1:])) for row in rows]
        )
        total += len(rows)
    if total:
        print(f"Seeded hashes for {total:,} existing Discogs artists", flush=True)


def discogs_artist_digest(payload) -> str:
    normalized = list(payload)
    for index in (3, 4, 5):
        if isinstance(normalized[index], str):
            try:
                normalized[index] = json.loads(normalized[index])
            except json.JSONDecodeError:
                pass
    return content_hash(normalized)


def write_batch(db, record_tag: str, batch: list[tuple], source_key: str,
                last_record: int, completed: bool, incremental_artists: bool = False) -> None:
    db.execute("BEGIN TRANSACTION")
    if record_tag == "artist":
        hashes = [(str(row[0]), discogs_artist_digest(row[1:])) for row in batch]
        old = existing_hashes(db, "discogs_artist_entity_hashes", "discogs-artists", (r[0] for r in hashes))
        changed_ids = {entity_id for entity_id, digest in hashes if old.get(entity_id) != digest}
        changed_rows = [row for row in batch if str(row[0]) in changed_ids]
        if changed_rows:
            db.executemany("INSERT OR REPLACE INTO discogs_artists VALUES (?, ?, ?, ?, ?, ?, ?, ?)", changed_rows)
        upsert_hashes(db, "discogs_artist_entity_hashes", "discogs-artists", hashes)
        if changed_ids:
            db.executemany("INSERT OR REPLACE INTO discogs_artist_changes(source_key,discogs_artist_id) VALUES (?,?)",
                           [(source_key, int(entity_id)) for entity_id in changed_ids])
        if changed_rows:
            print(f"  batch changed {len(changed_rows):,} Discogs artists", flush=True)
    elif record_tag == "label":
        db.executemany("INSERT OR REPLACE INTO discogs_labels VALUES (?, ?, ?, ?, ?)", batch)
    else:
        releases, artists, labels, styles = [], [], [], []
        for kind, row in batch:
            {"release": releases, "release_artist": artists,
             "release_label": labels, "release_style": styles}[kind].append(row)
        if releases:
            db.executemany("INSERT OR REPLACE INTO discogs_releases VALUES (?, ?, ?, ?, ?)", releases)
        if artists:
            db.executemany("INSERT OR REPLACE INTO discogs_release_artists VALUES (?, ?, ?)", artists)
        if labels:
            db.executemany("INSERT OR REPLACE INTO discogs_release_labels VALUES (?, ?, ?, ?, ?)", labels)
        if styles:
            db.executemany("INSERT OR REPLACE INTO discogs_release_styles VALUES (?, ?, ?, ?)", styles)
    db.execute("""
      INSERT OR REPLACE INTO discogs_source_progress(source_key,last_record,completed,updated_at)
      VALUES (?, ?, ?, current_timestamp)
    """, [source_key, last_record, completed])
    db.execute("COMMIT")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--artists", type=Path)
    ap.add_argument("--labels", type=Path)
    ap.add_argument("--releases", type=Path)
    ap.add_argument("--db", type=Path, default=Path("data/processed/discogs_staging.duckdb"))
    filter_group = ap.add_mutually_exclusive_group()
    filter_group.add_argument("--artist-ids-file", type=Path,
                              help="newline-delimited Discogs artist ID allowlist for releases")
    filter_group.add_argument("--artist-mbids-file", type=Path,
                              help="MBID allowlist resolved through imported Discogs artist URLs")
    ap.add_argument("--include-releases", action="store_true", help="Process the large release dump too")
    ap.add_argument("--batch-size", type=int, default=10000)
    args = ap.parse_args()
    artists = args.artists or first_match(args.data_dir, "*_artists.xml.gz")
    labels = args.labels or first_match(args.data_dir, "*_labels.xml.gz")
    releases = args.releases or first_match(args.data_dir, "*_releases.xml.gz")
    artist_ids = None
    if args.artist_ids_file:
        artist_ids = {int(value) for value in args.artist_ids_file.read_text().splitlines()
                      if value.strip().isdigit()}
        print(f"Filtering releases to {len(artist_ids):,} Discogs artist IDs", flush=True)
    artist_mbids = None
    if args.artist_mbids_file:
        artist_mbids = {value.strip().lower() for value in args.artist_mbids_file.read_text().splitlines()
                        if value.strip()}
        print(f"Resolving {len(artist_mbids):,} MBIDs through imported Discogs artist URLs", flush=True)
    for tag, path in (("artist", artists), ("label", labels)):
        if path:
            stream_records(path, tag, args.batch_size, args.db)
    if args.include_releases and releases:
        stream_records(releases, "release", args.batch_size, args.db, artist_ids, artist_mbids)


def first_match(directory: Path, pattern: str) -> Path | None:
    return next(iter(sorted(directory.glob(pattern))), None)


if __name__ == "__main__":
    main()
