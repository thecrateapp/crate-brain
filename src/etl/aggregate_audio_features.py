"""Aggregate local track analysis into one acoustic profile per library artist.

Reads only the required fields from the local Crate PostgreSQL copy and writes
``artist_audio_profiles`` to the MusicBrainz DuckDB workspace.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from pathlib import Path

import duckdb
import numpy as np
import psycopg


STATS_SQL = """
WITH assigned AS (
  SELECT t.*, COALESCE(direct.id, album_artist.id) AS artist_id
  FROM library_tracks t
  LEFT JOIN library_albums al ON al.id=t.album_id
  LEFT JOIN library_artists direct ON direct.name=t.artist
  LEFT JOIN library_artists album_artist ON album_artist.name=al.artist
), ranked AS (
  SELECT assigned.*,
    row_number() OVER (
      PARTITION BY artist_id,
        COALESCE(NULLIF(btrim(musicbrainz_trackid), ''),
                 CASE WHEN NULLIF(btrim(audio_fingerprint), '') IS NOT NULL
                      THEN 'fp:' || btrim(audio_fingerprint) END,
                 'track:' || id::text)
      ORDER BY analysis_completed_at DESC NULLS LAST, id
    ) AS dedupe_rank
  FROM assigned WHERE artist_id IS NOT NULL
), dedup AS (
  SELECT * FROM ranked WHERE dedupe_rank=1
)
SELECT a.id AS artist_id, a.name AS artist_name, a.mbid AS artist_mbid,
       count(*) AS track_count,
       percentile_cont(0.50) WITHIN GROUP (ORDER BY d.bpm) AS bpm_p50,
       percentile_cont(0.25) WITHIN GROUP (ORDER BY d.bpm) AS bpm_p25,
       percentile_cont(0.75) WITHIN GROUP (ORDER BY d.bpm) AS bpm_p75,
       percentile_cont(0.50) WITHIN GROUP (ORDER BY d.energy) AS energy_p50,
       var_pop(d.energy) AS energy_variance,
       percentile_cont(0.50) WITHIN GROUP (ORDER BY d.danceability) AS danceability_p50,
       var_pop(d.danceability) AS danceability_variance,
       percentile_cont(0.50) WITHIN GROUP (ORDER BY d.dynamic_range) AS dynamic_range_p50
FROM dedup d JOIN library_artists a ON a.id=d.artist_id
GROUP BY a.id,a.name,a.mbid
ORDER BY a.name
"""

DEDUP_CTE = STATS_SQL[:STATS_SQL.index("SELECT a.id AS artist_id")]
MOODS_SQL = DEDUP_CTE + """
SELECT artist_id, mood_key, avg(mood_value::double precision) AS score
FROM dedup d CROSS JOIN LATERAL jsonb_each_text(COALESCE(d.mood_json, '{}'::jsonb)) m(mood_key,mood_value)
WHERE mood_value ~ '^-?[0-9]+(\\.[0-9]+)?$'
GROUP BY artist_id,mood_key ORDER BY artist_id,score DESC
"""
KEYS_SQL = DEDUP_CTE + """
SELECT artist_id,audio_key,audio_scale,count(*) AS n
FROM dedup WHERE audio_key IS NOT NULL
GROUP BY artist_id,audio_key,audio_scale ORDER BY artist_id,n DESC,audio_key
"""


def tempo_profile(bpm):
    if bpm is None:
        return None
    if bpm < 95:
        return "Slow (<95 BPM)"
    if bpm < 125:
        return "Mid-tempo (95-125 BPM)"
    if bpm <= 150:
        return "Fast (125-150 BPM)"
    return "High-speed (>150 BPM)"


def compute_profiles(pg) -> list[dict]:
    """Return one acoustic profile per library artist from an open connection."""
    with pg.cursor() as cur:
        cur.execute(STATS_SQL)
        stats = cur.fetchall()
        cur.execute(MOODS_SQL)
        moods: dict[int, list[tuple[str, float]]] = defaultdict(list)
        for artist_id, mood, score in cur.fetchall():
            moods[artist_id].append((mood, score))
        cur.execute(KEYS_SQL)
        keys: dict[int, list[tuple[str, str | None, int]]] = defaultdict(list)
        for artist_id, key, scale, n in cur.fetchall():
            keys[artist_id].append((key, scale, n))
        cur.execute("""
          SELECT c.artist_id,c.artist_name,c.track_count,c.bliss_vector,a.mbid
          FROM artist_bliss_centroids c JOIN library_artists a ON a.id=c.artist_id
          WHERE c.bliss_vector IS NOT NULL ORDER BY c.artist_id
        """)
        centroid_rows = cur.fetchall()

    peer_map = build_peers(centroid_rows)
    mbid_counts: dict[str, int] = defaultdict(int)
    for row in stats:
        if row[2]:
            mbid_counts[row[2]] += 1

    profiles = []
    for row in stats:
        (artist_id, name, mbid, count, bpm50, bpm25, bpm75, energy50, energyvar,
         dance50, dancevar, dynamic50) = row
        scored = sorted(moods[artist_id], key=lambda x: x[1], reverse=True)
        key_modes = keys[artist_id]
        dominant_key, dominant_scale = (key_modes[0][0], key_modes[0][1]) if key_modes else (None, None)
        feel = []
        if energy50 is not None and energy50 >= .7:
            feel.append("High energy")
        if dance50 is not None and dance50 >= .7:
            feel.append("Club-oriented")
        if dynamic50 is not None and dynamic50 >= 10:
            feel.append("High dynamic range")
        if bpm25 is not None and bpm75 is not None and bpm75-bpm25 <= 8:
            feel.append("Steady tempo")
        elif bpm25 is not None and bpm75 is not None and bpm75-bpm25 >= 25:
            feel.append("Variable tempo")
        traits = []
        if energy50 is not None and energy50 >= .7:
            traits.append("High energy")
        if dance50 is not None and dance50 >= .7:
            traits.append("Danceable")
        if dynamic50 is not None and dynamic50 >= 10:
            traits.append("High dynamic range")
        collision = bool(mbid) and mbid_counts[mbid] > 1
        profiles.append({
            "artist_id": artist_id, "artist_mbid": mbid, "artist": name, "track_count": count,
            "bpm_p50": bpm50, "bpm_p25": bpm25, "bpm_p75": bpm75,
            "tempo_profile": tempo_profile(bpm50), "energy_p50": energy50,
            "energy_variance": energyvar, "danceability_p50": dance50,
            "danceability_variance": dancevar,
            "mood_scores": {mood: float(score) for mood, score in scored},
            "dominant_moods": [mood for mood, _ in scored[:4]],
            "dominant_key": dominant_key, "dominant_scale": dominant_scale,
            "rhythm_feel": feel, "sonic_traits": traits,
            "sonic_peers": peer_map.get(artist_id, []),
            "confidence": "low" if count < 3 or not mbid or collision else "high",
            "mbid_collision": collision,
        })
    return profiles


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=os.environ.get(
        "CRATE_DATABASE_URL", "postgresql://crate_local:crate_local_dev_only@127.0.0.1:55439/crate"))
    parser.add_argument("--duckdb", type=Path, default=Path("data/processed/music_kb.duckdb"))
    args = parser.parse_args()
    args.duckdb.parent.mkdir(parents=True, exist_ok=True)

    with psycopg.connect(args.dsn) as pg:
        profiles = compute_profiles(pg)

    output = [(
        p["artist_id"], p["artist_mbid"], p["artist"], p["track_count"], p["bpm_p50"],
        p["bpm_p25"], p["bpm_p75"], p["tempo_profile"], p["energy_p50"], p["energy_variance"],
        p["danceability_p50"], p["danceability_variance"], json.dumps(p["dominant_moods"]),
        p["dominant_key"], p["dominant_scale"], json.dumps(p["rhythm_feel"]),
        json.dumps(p["sonic_traits"]), json.dumps(p["sonic_peers"]), p["confidence"],
        p["mbid_collision"],
    ) for p in profiles]

    db = duckdb.connect(str(args.duckdb))
    db.execute("BEGIN TRANSACTION")
    db.execute("""
      CREATE OR REPLACE TABLE artist_audio_profiles (
        artist_id BIGINT, artist_mbid VARCHAR, artist VARCHAR, track_count BIGINT,
        bpm_p50 DOUBLE, bpm_p25 DOUBLE, bpm_p75 DOUBLE, tempo_profile VARCHAR,
        energy_p50 DOUBLE, energy_variance DOUBLE, danceability_p50 DOUBLE,
        danceability_variance DOUBLE, dominant_moods JSON, dominant_key VARCHAR,
        dominant_scale VARCHAR, rhythm_feel JSON, sonic_traits JSON,
        sonic_peers JSON, confidence VARCHAR, mbid_collision BOOLEAN
      )
    """)
    if output:
        db.executemany("INSERT INTO artist_audio_profiles VALUES (" + ",".join("?" for _ in output[0]) + ")", output)
    db.execute("COMMIT")
    db.close()
    print(f"Wrote {len(output):,} artist audio profiles to {args.duckdb}")


def build_peers(rows) -> dict[int, list[str]]:
    valid = []
    for artist_id, name, _, raw_vector, mbid in rows:
        vector = np.asarray(raw_vector, dtype=np.float64)
        norm = np.linalg.norm(vector)
        if vector.ndim == 1 and norm > 0:
            valid.append((artist_id, name, mbid, vector / norm))
    peers = {}
    for artist_id, name, mbid, vector in valid:
        scores = []
        for other_id, other_name, other_mbid, other_vector in valid:
            if other_id == artist_id or (mbid and other_mbid == mbid):
                continue
            if vector.shape == other_vector.shape:
                scores.append((float(np.dot(vector, other_vector)), other_name))
        peers[artist_id] = [n for _, n in sorted(scores, reverse=True)[:5]]
    return peers


if __name__ == "__main__":
    main()
