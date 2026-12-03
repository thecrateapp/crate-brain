"""Two-pass, RAM-bounded importer for a Wikidata JSON entity dump.

Pass one stores artist entities identified by MusicBrainz P434 plus the needed
claims. Pass two scans labels only for QIDs referenced by those claims.
Nothing is extracted to disk; each pass checkpoints in its own transaction.
"""
from __future__ import annotations

import argparse
import bz2
import gzip
import json
from pathlib import Path
from typing import Any, BinaryIO

import duckdb
import ijson
try:
    from .incremental import content_hash, existing_hashes, upsert_hashes
except ImportError:
    from incremental import content_hash, existing_hashes, upsert_hashes

PROPERTIES = ("P135", "P136", "P1412", "P264")


def open_dump(path: Path) -> BinaryIO:
    if path.suffix == ".bz2":
        return bz2.open(path, "rb")
    if path.suffix == ".gz":
        return gzip.open(path, "rb")
    return path.open("rb")


def values_for(claims: dict[str, Any], property_id: str):
    for statement in claims.get(property_id, []):
        snak = statement.get("mainsnak") or {}
        dv = snak.get("datavalue") or {}
        value = dv.get("value")
        if isinstance(value, dict):
            qid = value.get("id")
            if qid:
                yield qid
        elif isinstance(value, (str, int, float)):
            yield str(value)


def record_artist(db, item: dict[str, Any], source_key: str) -> None:
    qid = item.get("id")
    claims = item.get("claims") or {}
    mbids = list(values_for(claims, "P434"))
    if not qid or not mbids:
        return
    labels = item.get("labels") or {}
    name = (labels.get("en") or next(iter(labels.values()), {})).get("value")
    aliases = [alias.get("value") for alias in (item.get("aliases") or {}).get("en", []) if alias.get("value")]
    edges = []
    for prop in PROPERTIES:
        for target in values_for(claims, prop):
            edges.append((qid, prop, target))
    digest = content_hash([mbids[0], name, sorted(aliases),
                           sorted((prop, target) for _, prop, target in edges)])
    old = existing_hashes(db, "wikidata_artist_entity_hashes", "wikidata-artist", [qid]).get(qid)
    if old != digest:
        db.execute("BEGIN TRANSACTION")
        db.execute("INSERT OR REPLACE INTO wikidata_artists VALUES (?, ?, ?, ?, ?)",
                   [qid, mbids[0], name, json.dumps(aliases, ensure_ascii=False), source_key])
        db.execute("DELETE FROM wikidata_artist_claims WHERE qid=?", [qid])
        if edges:
            db.executemany("INSERT OR REPLACE INTO wikidata_artist_claims VALUES (?, ?, ?, ?)",
                           [(qid, prop, target, source_key) for qid, prop, target in edges])
        db.execute("INSERT OR REPLACE INTO wikidata_artist_changes(source_key,qid) VALUES (?,?)", [source_key, qid])
        upsert_hashes(db, "wikidata_artist_entity_hashes", "wikidata-artist", [(qid, digest)])
        db.execute("COMMIT")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dump", type=Path, help="Wikidata JSON, .json.gz, or .json.bz2")
    ap.add_argument("--db", type=Path, default=Path("data/processed/wikidata_staging.duckdb"))
    ap.add_argument("--batch-size", type=int, default=5000)
    ap.add_argument("--phase", choices=("artists", "labels", "all"), default="all")
    args = ap.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    db = duckdb.connect(str(args.db))
    db.execute("CREATE TABLE IF NOT EXISTS wikidata_artists (qid VARCHAR PRIMARY KEY, artist_mbid VARCHAR, name VARCHAR, aliases JSON, source_key VARCHAR)")
    db.execute("CREATE TABLE IF NOT EXISTS wikidata_artist_claims (qid VARCHAR, property_id VARCHAR, target_qid VARCHAR, source_key VARCHAR, PRIMARY KEY(qid,property_id,target_qid))")
    db.execute("CREATE TABLE IF NOT EXISTS wikidata_terms (qid VARCHAR PRIMARY KEY, label VARCHAR, source_key VARCHAR)")
    db.execute("CREATE TABLE IF NOT EXISTS wikidata_artist_entity_hashes (source VARCHAR, entity_id VARCHAR, content_hash VARCHAR, updated_at TIMESTAMP DEFAULT current_timestamp, PRIMARY KEY(source,entity_id))")
    db.execute("CREATE TABLE IF NOT EXISTS wikidata_artist_changes (source_key VARCHAR, qid VARCHAR, changed_at TIMESTAMP DEFAULT current_timestamp, PRIMARY KEY(source_key,qid))")
    db.execute("CREATE TABLE IF NOT EXISTS wikidata_progress (source_key VARCHAR, phase VARCHAR, last_entity BIGINT, completed BOOLEAN, updated_at TIMESTAMP DEFAULT current_timestamp, PRIMARY KEY(source_key,phase))")
    source_key = f"{args.dump.name}:{args.dump.stat().st_size}"
    try:
        if args.phase in ("artists", "all"):
            scan_phase(db, args.dump, source_key, "artists", args.batch_size)
        if args.phase in ("labels", "all"):
            scan_phase(db, args.dump, source_key, "labels", args.batch_size)
    finally:
        db.close()


def scan_phase(db, path: Path, source_key: str, phase: str, batch_size: int) -> None:
    if phase == "artists":
        seed_wikidata_hashes(db)
    state = db.execute("SELECT last_entity,completed FROM wikidata_progress WHERE source_key=? AND phase=?",
                       [source_key, phase]).fetchone()
    if state and state[1]:
        print(f"Wikidata {phase} phase already complete", flush=True)
        return
    last_entity = int(state[0]) if state else 0
    wanted = set()
    if phase == "labels":
        # Claims of unchanged artists keep their original source_key. Retain the
        # full target set so changed labels for those entities are still seen.
        wanted = {row[0] for row in db.execute("SELECT DISTINCT target_qid FROM wikidata_artist_claims").fetchall()}
    processed = 0
    with open_dump(path) as source:
        for ordinal, item in enumerate(ijson.items(source, "item"), start=1):
            if ordinal <= last_entity:
                continue
            if phase == "artists":
                record_artist(db, item, source_key)
            else:
                qid = item.get("id")
                if qid in wanted:
                    labels = item.get("labels") or {}
                    label = (labels.get("en") or next(iter(labels.values()), {})).get("value")
                    if label:
                        db.execute("INSERT OR REPLACE INTO wikidata_terms VALUES (?, ?, ?)", [qid, label, source_key])
            processed = ordinal
            if ordinal - last_entity >= batch_size:
                checkpoint(db, source_key, phase, ordinal, False)
                last_entity = ordinal
                print(f"Wikidata {phase}: checkpoint entity {ordinal:,}", flush=True)
    checkpoint(db, source_key, phase, processed, True)
    print(f"Wikidata {phase} scan complete at entity {processed:,}", flush=True)


def seed_wikidata_hashes(db) -> None:
    """Seed from normalized records once, enabling hash diffs on later dumps."""
    if db.execute("SELECT 1 FROM wikidata_artist_entity_hashes LIMIT 1").fetchone():
        return
    cursor = db.execute("SELECT qid,artist_mbid,name,aliases FROM wikidata_artists ORDER BY qid")
    total = 0
    while True:
        artists = cursor.fetchmany(5000)
        if not artists:
            break
        qids = [row[0] for row in artists]
        marks = ",".join("?" for _ in qids)
        claims = db.execute(
            f"SELECT qid,property_id,target_qid FROM wikidata_artist_claims WHERE qid IN ({marks})", qids
        ).fetchall()
        claims_by_qid: dict[str, list[tuple[str, str]]] = {}
        for qid, prop, target in claims:
            claims_by_qid.setdefault(qid, []).append((prop, target))
        values = []
        for qid, mbid, name, aliases in artists:
            alias_values = json.loads(aliases) if isinstance(aliases, str) else (aliases or [])
            values.append(("wikidata-artist", qid,
                           content_hash([mbid, name, sorted(alias_values),
                                         sorted(claims_by_qid.get(qid, []))])))
        db.executemany("INSERT INTO wikidata_artist_entity_hashes(source,entity_id,content_hash) VALUES (?,?,?)", values)
        total += len(values)
    if total:
        print(f"Seeded hashes for {total:,} existing Wikidata artists", flush=True)


def checkpoint(db, source_key: str, phase: str, last_entity: int, completed: bool) -> None:
    db.execute("BEGIN TRANSACTION")
    db.execute("""
      INSERT OR REPLACE INTO wikidata_progress(source_key,phase,last_entity,completed,updated_at)
      VALUES (?, ?, ?, ?, current_timestamp)
    """, [source_key, phase, last_entity, completed])
    db.execute("COMMIT")


if __name__ == "__main__":
    main()
