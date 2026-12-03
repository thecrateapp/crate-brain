"""Export the local library artists and their audio profiles into Parquet."""
from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter
from pathlib import Path

import psycopg
import pyarrow as pa

from src.etl.aggregate_audio_features import compute_profiles
from src.etl.snapshot import SnapshotWriter

SOURCE = "local_library"
DEFAULT_DSN = "postgresql://crate_local:crate_local_dev_only@127.0.0.1:55439/crate"
SCHEMAS = {
    "artists": pa.schema([
        ("local_id", pa.int64()), ("name", pa.string()), ("mbid", pa.string()),
        ("country", pa.string()), ("area", pa.string())]),
    "audio": pa.schema([
        ("local_id", pa.int64()), ("mbid", pa.string()), ("track_count", pa.int64()),
        ("tempo_profile", pa.string()), ("mood_scores_json", pa.string()),
        ("rhythm_feel", pa.list_(pa.string())), ("sonic_traits", pa.list_(pa.string())),
        ("sonic_peers", pa.list_(pa.string())), ("mbid_collision", pa.bool_())]),
    "genres": pa.schema([("local_id", pa.int64()), ("tag", pa.string()), ("votes", pa.int64())]),
}
GENRE_SEPARATORS = re.compile(r"[,;/]")


def genre_rows(artist_tags: list[tuple[int, list | None]],
               album_genres: list[tuple[int, str]]) -> list[dict]:
    """Votes per tag: one for each artist tag, one for each album naming a genre."""
    votes: Counter[tuple[int, str]] = Counter()
    for local_id, tags in artist_tags:
        for tag in tags or []:
            if isinstance(tag, str) and tag.strip():
                votes[(local_id, tag.strip())] += 1
    for local_id, genre in album_genres:
        for part in GENRE_SEPARATORS.split(genre or ""):
            if part.strip():
                votes[(local_id, part.strip())] += 1
    return [{"local_id": local_id, "tag": tag, "votes": count}
            for (local_id, tag), count in votes.items()]


def audio_rows(profiles: list[dict]) -> list[dict]:
    return [{
        "local_id": p["artist_id"], "mbid": _mbid(p["artist_mbid"]),
        "track_count": p["track_count"], "tempo_profile": p["tempo_profile"],
        "mood_scores_json": json.dumps(p["mood_scores"]), "rhythm_feel": p["rhythm_feel"],
        "sonic_traits": p["sonic_traits"], "sonic_peers": p["sonic_peers"],
        "mbid_collision": p["mbid_collision"],
    } for p in profiles]


def _mbid(value: str | None) -> str | None:
    return (value or "").strip().lower() or None


def run(dsn: str, root: Path) -> dict:
    with psycopg.connect(dsn) as pg:
        pg.read_only = True
        with pg.cursor() as cur:
            cur.execute("SELECT id,name,mbid,country,area FROM library_artists ORDER BY id")
            artists = [{"local_id": local_id, "name": name, "mbid": _mbid(mbid),
                        "country": (country or "").strip() or None,
                        "area": (area or "").strip() or None}
                       for local_id, name, mbid, country, area in cur.fetchall()]
            cur.execute("SELECT id,tags_json FROM library_artists WHERE tags_json IS NOT NULL")
            artist_tags = cur.fetchall()
            cur.execute("""SELECT a.id,al.genre FROM library_albums al
                           JOIN library_artists a ON a.name=al.artist
                           WHERE btrim(coalesce(al.genre,''))<>''""")
            genres = genre_rows(artist_tags, cur.fetchall())
        profiles = compute_profiles(pg)
    writer = SnapshotWriter(root, SOURCE, None, SCHEMAS)
    writer.add(1, {"artists": artists, "audio": audio_rows(profiles), "genres": genres})
    manifest = writer.finish(1)
    print(f"{SOURCE}: {len(artists):,} artists, {len(profiles):,} audio profiles, "
          f"{len(genres):,} genre tags", flush=True)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=os.environ.get("CRATE_DATABASE_URL", DEFAULT_DSN))
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    args = parser.parse_args()
    run(args.dsn, args.snapshot_dir)


if __name__ == "__main__":
    main()
