"""Prepare paired source-evidence/baseline examples; makes no Gemini calls."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import pyarrow.parquet as pq
import psycopg
import duckdb


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--profiles", type=Path, default=Path("data/processed/artists_master_pilot.parquet"))
    ap.add_argument("--out", type=Path, default=Path("data/processed/gemini_pilot_manifest.jsonl"))
    ap.add_argument("--dsn", default="postgresql://crate_local:crate_local_dev_only@127.0.0.1:55439/crate")
    ap.add_argument("--music-kb", type=Path, default=Path("data/processed/music_kb.duckdb"))
    ap.add_argument("--discogs-db", type=Path, default=Path("data/processed/discogs_staging.duckdb"))
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--seed", default="gemini-facets-pilot-v1")
    args = ap.parse_args()
    rows = pq.read_table(args.profiles).to_pylist()
    scene_rows = [r for r in rows if r["profile"]["scene"]]
    general_rows = [r for r in rows if not r["profile"]["scene"]]
    scene_rows.sort(key=lambda r: hashlib.sha256(f"{args.seed}:{r['artist_mbid']}".encode()).hexdigest())
    general_rows.sort(key=lambda r: hashlib.sha256(f"{args.seed}:{r['artist_mbid']}".encode()).hexdigest())
    # Preserve all rare scene examples up to 20, then sample the rest deterministically.
    chosen = scene_rows[:min(20, args.limit)]
    chosen += general_rows[:max(0, args.limit-len(chosen))]
    ids = [r["artist_id"] for r in chosen]
    placeholders = ",".join("%s" for _ in ids)
    with psycopg.connect(args.dsn) as conn, conn.cursor() as cur:
        cur.execute(f"""
          SELECT id,name,mbid,country,area,formed,ended,artist_type,tags_json,bio
          FROM library_artists WHERE id IN ({placeholders})
        """, ids)
        local = {r[0]: r[1:] for r in cur.fetchall()}
    external = {"musicbrainz": {}, "discogs": {}}
    mbids = [r["artist_mbid"] for r in chosen]
    for source_name, source_path in (("musicbrainz", args.music_kb), ("discogs", args.discogs_db)):
        if not source_path.exists():
            continue
        try:
            source_db = duckdb.connect(str(source_path), read_only=True)
            slots = ",".join("?" for _ in mbids)
            if source_name == "musicbrainz":
                names = {r[0] for r in source_db.execute("SELECT table_name FROM information_schema.tables").fetchall()}
                if "mb_artists" in names:
                    for row in source_db.execute(f"""
                      SELECT mbid,name,artist_type,area,country,begin_area,life_begin,life_end,tags_json,genres_json,aliases_json
                      FROM mb_artists WHERE mbid IN ({slots})
                    """, mbids).fetchall():
                        external[source_name][row[0]] = {
                            "name": row[1], "type": row[2], "area": row[3], "country": row[4],
                            "begin_area": row[5], "life_begin": row[6], "life_end": row[7],
                            "tags": row[8], "genres": row[9], "aliases": row[10],
                        }
            else:
                names = {r[0] for r in source_db.execute("SELECT table_name FROM information_schema.tables").fetchall()}
                if "discogs_artists" in names:
                    for row in source_db.execute(f"""
                      SELECT discogs_artist_id,name,realname,profile,name_variations,aliases,urls,musicbrainz_mbid
                      FROM discogs_artists WHERE musicbrainz_mbid IN ({slots})
                    """, mbids).fetchall():
                        external[source_name].setdefault(row[7], []).append({
                            "discogs_artist_id": row[0], "name": row[1], "realname": row[2],
                            "profile": row[3], "name_variations": row[4], "aliases": row[5], "urls": row[6],
                        })
                    if {"discogs_release_artists", "discogs_release_labels"} <= names:
                        for mbid, discogs_rows in external[source_name].items():
                            dids = [x["discogs_artist_id"] for x in discogs_rows]
                            idslots = ",".join("?" for _ in dids)
                            if dids:
                                labels = source_db.execute(f"""
                                  SELECT l.label_name,count(DISTINCT l.release_id) AS releases
                                  FROM discogs_release_artists a
                                  JOIN discogs_release_labels l USING(release_id)
                                  WHERE a.discogs_artist_id IN ({idslots}) AND l.label_name IS NOT NULL
                                  GROUP BY l.label_name ORDER BY releases DESC LIMIT 10
                                """, dids).fetchall()
                                for discogs_row in discogs_rows:
                                    discogs_row["top_labels"] = [{"name": n, "release_count": count} for n,count in labels]
            source_db.close()
        except Exception as exc:
            print(f"External source {source_name} not read (possibly still being written): {exc}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as out:
        for row in chosen:
            (name, mbid, country, area, formed, ended, artist_type, tags, bio) = local[row["artist_id"]]
            evidence = {
                "library_artist": {
                    "mbid": mbid, "name": name, "country_code": country, "area": area,
                    "formed": formed, "ended": ended, "type": artist_type,
                    "tags": tags or [],
                },
                "audio_profile": {
                    "track_count": row["track_count"], "bpm_p50": row["bpm_p50"],
                    "bpm_iqr": row["bpm_iqr"], "energy_p50": row["energy_p50"],
                    "energy_variance": row["energy_variance"],
                    "danceability_p50": row["danceability_p50"],
                    "danceability_variance": row["danceability_variance"],
                    "sonic_peers": row["profile"]["sonic_peers"],
                },
                "musicbrainz": external["musicbrainz"].get(mbid),
                "discogs": external["discogs"].get(mbid),
            }
            sample_id = hashlib.sha256(f"{args.seed}:{mbid}".encode()).hexdigest()[:16]
            out.write(json.dumps({
                "sample_id": sample_id, "artist_mbid": mbid, "artist": name,
                "baseline_profile": row["profile"],
                "source_evidence": evidence,
                "review": {"status": "pending", "notes": None},
            }, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(f"Prepared {len(chosen)} paired examples at {args.out}; no Gemini requests made")


if __name__ == "__main__":
    main()
