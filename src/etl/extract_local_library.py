"""Export the local library artists, their audio profiles and tracks into Parquet.

Tracks are deduplicated by recording, fingerprint and local ID with the query of
the entity profile builder, and streamed in batches. Each one points at the
library artist carrying its artist name: the exact name, else the only artist with
that name ignoring case and outer spaces, which the snapshot records. Its release
MBID is its own, else its album's, and the snapshot records which. Artists and
tracks carry their entity UID, the identifier that survives a copy of the library
database. A new extraction replaces the previous one only once complete.
"""
from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter
from pathlib import Path

import psycopg
import pyarrow as pa
from psycopg.rows import dict_row

from src.etl.aggregate_audio_features import compute_profiles
from src.etl.snapshot import read_manifest, replacing_writer
from src.merge.build_music_entity_profiles import TRACKS_SQL

SOURCE = "local_library"
DEFAULT_DSN = "postgresql://crate_local:crate_local_dev_only@127.0.0.1:55439/crate"
# Tracks fetched from Postgres at a time, and per Parquet part.
TRACK_BATCH = 20_000
LIBRARY_TRACKS_SQL = f"""
SELECT base.*, coalesce(exact.id, single.id) AS artist_local_id,
       exact.id IS NULL AND single.id IS NOT NULL AS artist_by_normalised_name,
       album.musicbrainz_albumid AS album_release_mbid,
       track.entity_uid::text AS track_entity_uid
FROM ({TRACKS_SQL}) AS base
JOIN library_tracks track ON track.id=base.id
LEFT JOIN library_albums album ON album.id=track.album_id
LEFT JOIN library_artists exact ON exact.name=base.artist_name
LEFT JOIN (SELECT lower(btrim(name)) AS norm_name, min(id) AS id FROM library_artists
           GROUP BY lower(btrim(name)) HAVING count(*)=1) single
  ON single.norm_name=lower(btrim(base.artist_name))
ORDER BY base.id
"""
# Columns copied from the query under the same name.
_AUDIO_COLUMNS = ("bpm", "audio_key", "audio_scale", "energy", "danceability", "valence",
                  "acousticness", "instrumentalness", "loudness", "dynamic_range")
SCHEMAS = {
    "artists": pa.schema([
        ("local_id", pa.int64()), ("entity_uid", pa.string()), ("name", pa.string()),
        ("mbid", pa.string()), ("country", pa.string()), ("area", pa.string())]),
    "audio": pa.schema([
        ("local_id", pa.int64()), ("mbid", pa.string()), ("track_count", pa.int64()),
        ("tempo_profile", pa.string()), ("mood_scores_json", pa.string()),
        ("rhythm_feel", pa.list_(pa.string())), ("sonic_traits", pa.list_(pa.string())),
        ("sonic_peers", pa.list_(pa.string())), ("mbid_collision", pa.bool_())]),
    "genres": pa.schema([("local_id", pa.int64()), ("tag", pa.string()), ("votes", pa.int64())]),
    # artist_local_id is the library artist of the track, if any, and
    # artist_by_normalised_name tells a link that needed ignoring case and outer spaces.
    # The release group is deliberately not exported: it comes from MusicBrainz through
    # release_mbid.
    "tracks": pa.schema([
        ("local_id", pa.int64()), ("entity_uid", pa.string()),
        ("artist_local_id", pa.int64()), ("artist_by_normalised_name", pa.bool_()),
        ("recording_mbid", pa.string()), ("release_mbid", pa.string()),
        ("release_mbid_from_album", pa.bool_()), ("title", pa.string()),
        ("album", pa.string()), ("artist", pa.string()),
        ("track_number", pa.int64()), ("disc_number", pa.int64()), ("duration", pa.float64()),
        ("genre", pa.string()), ("bpm", pa.float64()), ("audio_key", pa.string()),
        ("audio_scale", pa.string()), ("energy", pa.float64()), ("mood_json", pa.string()),
        ("danceability", pa.float64()), ("valence", pa.float64()),
        ("acousticness", pa.float64()), ("instrumentalness", pa.float64()),
        ("loudness", pa.float64()), ("dynamic_range", pa.float64()),
        ("audio_fingerprint", pa.string())]),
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


def track_rows(records: list[dict]) -> list[dict]:
    """Snapshot rows from :data:`LIBRARY_TRACKS_SQL` records."""
    return [{
        "local_id": r["id"],
        "entity_uid": _entity_uid(r["track_entity_uid"], "library track", r["id"]),
        "artist_local_id": r["artist_local_id"],
        "artist_by_normalised_name": r["artist_by_normalised_name"],
        "recording_mbid": _mbid(r["musicbrainz_trackid"]),
        **_release(r["musicbrainz_albumid"], r["album_release_mbid"]),
        "title": r["title"], "album": r["album_name"], "artist": r["artist_name"],
        "track_number": r["track_number"], "disc_number": r["disc_number"],
        "duration": r["duration"], "genre": r["genre"],
        "mood_json": None if r["mood_json"] is None else json.dumps(r["mood_json"]),
        "audio_fingerprint": (r["audio_fingerprint"] or "").strip() or None,
        **{column: r[column] for column in _AUDIO_COLUMNS},
    } for r in records]


def _mbid(value: str | None) -> str | None:
    return (value or "").strip().lower() or None


def _entity_uid(value: str | None, kind: str, local_id: int) -> str:
    uid = (value or "").strip().lower()
    if not uid:
        raise ValueError(f"{kind} {local_id} has no entity_uid")
    return uid


def _release(own: str | None, album: str | None) -> dict:
    """The track's release MBID, else its album's, and which of the two it is."""
    release = _mbid(own)
    fallback = None if release else _mbid(album)
    return {"release_mbid": release or fallback, "release_mbid_from_album": fallback is not None}


def run(dsn: str, root: Path) -> dict:
    with psycopg.connect(dsn) as pg:
        pg.read_only = True
        with pg.cursor() as cur:
            cur.execute("SELECT id,name,mbid,country,area,entity_uid::text "
                        "FROM library_artists ORDER BY id")
            artists = [{"local_id": local_id,
                        "entity_uid": _entity_uid(uid, "library artist", local_id),
                        "name": name, "mbid": _mbid(mbid),
                        "country": (country or "").strip() or None,
                        "area": (area or "").strip() or None}
                       for local_id, name, mbid, country, area, uid in cur.fetchall()]
            cur.execute("SELECT id,tags_json FROM library_artists WHERE tags_json IS NOT NULL")
            artist_tags = cur.fetchall()
            cur.execute("""SELECT a.id,al.genre FROM library_albums al
                           JOIN library_artists a ON a.name=al.artist
                           WHERE btrim(coalesce(al.genre,''))<>''""")
            genres = genre_rows(artist_tags, cur.fetchall())
        profiles = compute_profiles(pg)
        # A previous extraction stays in place until this one is complete.
        with replacing_writer(root, SOURCE, SCHEMAS, batch_records=TRACK_BATCH) as writer:
            writer.add(1, {"artists": artists, "audio": audio_rows(profiles), "genres": genres})
            tracks = 0
            with pg.cursor(name="library_tracks", row_factory=dict_row) as cur:
                cur.execute(LIBRARY_TRACKS_SQL)
                while batch := cur.fetchmany(TRACK_BATCH):
                    tracks += len(batch)
                    # Position 1 is the batch above; each track takes the next one.
                    writer.add(1 + tracks, {"tracks": track_rows(batch)})
            writer.finish(1 + tracks)
    print(f"{SOURCE}: {len(artists):,} artists, {len(profiles):,} audio profiles, "
          f"{len(genres):,} genre tags, {tracks:,} tracks", flush=True)
    return read_manifest(root, SOURCE)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=os.environ.get("CRATE_DATABASE_URL", DEFAULT_DSN))
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    args = parser.parse_args()
    run(args.dsn, args.snapshot_dir)


if __name__ == "__main__":
    main()
