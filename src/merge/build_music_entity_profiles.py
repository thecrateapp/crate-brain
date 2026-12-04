"""Build structured genre, album, and track profiles from the local library.

PostgreSQL rows are streamed in bounded batches. MBIDs are preferred as entity
keys; local IDs are explicit fallbacks. Profile JSONL is intended for indexed
lookup and later SFT construction, not as a substitute for source provenance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

import psycopg
import duckdb

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.dataset.schema import (AlbumProfile, GenreCatalogEntry,
                                TrackAudioFeatures, TrackProfile)
from src.merge.genre_normalizer import (GENRES, PARENTS, analyze_tag,
                                        normalize_text, unique_genres)


ARTIST_MBIID_SQL = """
SELECT lower(btrim(name)) AS norm_name, min(mbid) AS mbid, count(*) AS n
FROM library_artists WHERE mbid IS NOT NULL AND btrim(mbid) <> ''
GROUP BY lower(btrim(name))
"""

ALBUMS_SQL = f"""
WITH artist_ids AS ({ARTIST_MBIID_SQL})
SELECT al.id, al.name, al.artist, a.mbid, al.musicbrainz_releasegroupid,
       al.musicbrainz_albumid, al.discogs_master_id, al.release_date, al.year,
       al.release_group_primary_type, al.release_group_secondary_types,
       al.track_count, al.genre
FROM library_albums al
LEFT JOIN artist_ids a ON a.norm_name=lower(btrim(al.artist)) AND a.n=1
ORDER BY al.id
"""

TRACKS_SQL = f"""
WITH artist_ids AS ({ARTIST_MBIID_SQL}), ranked AS (
 SELECT t.id,t.title,t.musicbrainz_trackid,t.musicbrainz_albumid,t.track_number,
        t.disc_number,t.duration,COALESCE(NULLIF(t.genre,''),NULLIF(al.genre,'')) AS genre,
        t.bpm,t.audio_key,t.audio_scale,t.energy,
        t.mood_json,t.danceability,t.valence,t.acousticness,t.instrumentalness,
        t.loudness,t.dynamic_range,t.audio_fingerprint,t.analysis_completed_at,
        al.name AS album_name,al.musicbrainz_releasegroupid,
        COALESCE(NULLIF(t.albumartist,''),NULLIF(al.artist,''),t.artist) AS artist_name,
        a.mbid AS artist_mbid,
        row_number() OVER (
          PARTITION BY COALESCE(NULLIF(btrim(t.musicbrainz_trackid),''),
            CASE WHEN NULLIF(btrim(t.audio_fingerprint),'') IS NOT NULL
                 THEN 'fp:'||btrim(t.audio_fingerprint) END,'local:'||t.id::text)
          ORDER BY t.analysis_completed_at DESC NULLS LAST,t.id
        ) AS duplicate_rank
 FROM library_tracks t
 LEFT JOIN library_albums al ON al.id=t.album_id
 LEFT JOIN artist_ids a ON a.norm_name=lower(btrim(COALESCE(NULLIF(t.albumartist,''),NULLIF(al.artist,''),t.artist))) AND a.n=1
)
SELECT id,title,musicbrainz_trackid,musicbrainz_albumid,track_number,disc_number,
       duration,genre,bpm,audio_key,audio_scale,energy,mood_json,danceability,
       valence,acousticness,instrumentalness,loudness,dynamic_range,audio_fingerprint,
       album_name,musicbrainz_releasegroupid,artist_name,artist_mbid
FROM ranked WHERE duplicate_rank=1 ORDER BY id
"""

# TRACKS_SQL's columns, in order, under the names track_profile reads.
TRACK_COLUMNS = (
    "local_id", "title", "recording_mbid", "release_mbid", "track_number", "disc_number",
    "duration", "genre", "bpm", "audio_key", "audio_scale", "energy", "mood_json",
    "danceability", "valence", "acousticness", "instrumentalness", "loudness",
    "dynamic_range", "audio_fingerprint", "album", "release_group_mbid", "artist",
    "artist_mbid")


def as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    result = []
    for item in value:
        if isinstance(item, dict):
            item = item.get("name") or item.get("value") or item.get("tag")
        if item is not None and str(item).strip():
            result.append(str(item).strip())
    return list(dict.fromkeys(result))


def as_moods(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return [value]
    if isinstance(value, dict):
        pairs = []
        for key, score in value.items():
            try:
                strength = float(score)
            except (TypeError, ValueError):
                strength = 1.0 if score else 0.0
            if strength > 0:
                pairs.append((strength, str(key)))
        return [key for _, key in sorted(pairs, reverse=True)[:4]]
    return as_list(value)[:4]


def genre_values(*raw_values: Any) -> list[str]:
    tags = []
    for value in raw_values:
        tags.extend(as_list(value))
    return list(dict.fromkeys(tags))


def canonical_moods(values: list[str]) -> list[str]:
    result = []
    for mood in values:
        facets = analyze_tag(mood).moods
        for facet in facets or [mood.casefold().strip()]:
            if facet and facet not in result:
                result.append(facet)
    return result


def write_jsonl(path: Path, rows) -> int:
    temp = path.with_suffix(path.suffix + ".tmp")
    count = 0
    with temp.open("w", encoding="utf-8") as handle:
        for row in rows:
            if hasattr(row, "model_dump"):
                row = row.model_dump(mode="json")
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            count += 1
    temp.replace(path)
    return count


def load_album_groups(pg) -> tuple[list[AlbumProfile], set[str]]:
    groups: dict[str, dict[str, Any]] = {}
    tag_set: set[str] = set()
    with pg.cursor(name="album_profile_source") as cur:
        cur.execute(ALBUMS_SQL)
        while batch := cur.fetchmany(2000):
            for (local_id, title, artist, artist_mbid, group_mbid, release_mbid,
                 discogs_master_id, release_date, year, primary_type, secondary,
                 track_count, genre) in batch:
                if not title or not artist:
                    continue
                raw = genre_values(genre)
                tag_set.update(raw)
                key = group_mbid or release_mbid or f"local-album:{local_id}"
                item = groups.setdefault(key, {
                    "entity_id": key, "album": title, "artist": artist,
                    "artist_mbid": artist_mbid, "release_group_mbid": group_mbid,
                    "primary_type": primary_type, "secondary_types": as_list(secondary),
                    "track_count": 0, "raw_genres": [], "editions": [],
                    "confidence": "high" if group_mbid and artist_mbid else
                                  "medium" if group_mbid or release_mbid else "low",
                })
                item["track_count"] = max(item["track_count"], track_count or 0)
                item["raw_genres"] = list(dict.fromkeys(item["raw_genres"] + raw))
                edition = {
                    "release_mbid": release_mbid,
                    "discogs_master_id": discogs_master_id,
                    "release_date": release_date or (str(year) if year else None),
                    "country": None,
                    "labels": [],
                }
                if edition not in item["editions"]:
                    item["editions"].append(edition)
    profiles = []
    for item in groups.values():
        raw_genres = list(dict.fromkeys(item["raw_genres"]))
        item["genres"] = unique_genres(raw_genres)
        item["raw_genres"] = raw_genres
        profiles.append(AlbumProfile.model_validate(item))
    return profiles, tag_set


def track_confidence(recording_mbid: str | None, artist_mbid: str | None) -> str:
    if not recording_mbid:
        return "low"
    return "high" if artist_mbid else "medium"


def track_profile(row: Mapping[str, Any], *, artist_mbid: str | None,
                  release_group_mbid: str | None, genres: list[str], raw_genres: list[str],
                  moods: list[str], confidence: str) -> TrackProfile:
    """One validated profile from a library row keyed like :data:`TRACK_COLUMNS`.

    Identity, release group, genres, moods and confidence are the caller's decisions.
    """
    recording_mbid, fingerprint = row["recording_mbid"], row["audio_fingerprint"]
    entity_id = recording_mbid or (
        f"fp:sha256:{hashlib.sha256(fingerprint.encode()).hexdigest()}"
        if fingerprint else f"local-track:{row.get('entity_uid') or row['local_id']}")
    features = TrackAudioFeatures(
        bpm=row["bpm"], key=row["audio_key"], scale=row["audio_scale"], energy=row["energy"],
        danceability=row["danceability"], valence=row["valence"],
        acousticness=row["acousticness"], instrumentalness=row["instrumentalness"],
        loudness=row["loudness"], dynamic_range=row["dynamic_range"], moods=moods,
    )
    return TrackProfile.model_validate({
        "entity_id": entity_id, "track": row["title"],
        "recording_mbid": recording_mbid, "release_mbid": row["release_mbid"],
        "release_group_mbid": release_group_mbid, "album": row["album"],
        "artist": row["artist"], "artist_mbid": artist_mbid,
        "track_number": row["track_number"], "disc_number": row["disc_number"],
        "duration_seconds": row["duration"], "genres": genres,
        "raw_genres": raw_genres, "audio": features.model_dump(mode="python"),
        "confidence": confidence,
    })


def iter_track_profiles(pg, tag_set: set[str]):
    with pg.cursor(name="track_profile_source") as cur:
        cur.execute(TRACKS_SQL)
        while batch := cur.fetchmany(2500):
            for values in batch:
                row = dict(zip(TRACK_COLUMNS, values, strict=True))
                if not row["title"] or not row["artist"]:
                    continue
                raw_genres = genre_values(row["genre"])
                tag_set.update(raw_genres)
                yield track_profile(
                    row, artist_mbid=row["artist_mbid"],
                    release_group_mbid=row["release_group_mbid"],
                    genres=unique_genres(raw_genres), raw_genres=raw_genres,
                    moods=canonical_moods(as_moods(row["mood_json"])),
                    confidence=track_confidence(row["recording_mbid"], row["artist_mbid"]))


def library_artist_tags(pg) -> set[str]:
    result: set[str] = set()
    with pg.cursor(name="artist_tag_source") as cur:
        cur.execute("SELECT tags_json FROM library_artists WHERE tags_json IS NOT NULL")
        while batch := cur.fetchmany(1000):
            for (tags,) in batch:
                result.update(as_list(tags))
    return result


def collect_vocab(vocab: dict[str, dict[str, Any]], source: str, terms) -> None:
    for raw in terms:
        value = str(raw or "").strip()
        key = normalize_text(value)
        if not key:
            continue
        record = vocab.setdefault(key, {"raw_tag": value, "sources": set()})
        record["sources"].add(source)


def musicbrainz_tags(path: Path) -> set[str]:
    if not path.exists():
        return set()
    db = duckdb.connect(str(path), read_only=True)
    try:
        cursor = db.execute("SELECT DISTINCT tag FROM mb_artist_tags WHERE tag IS NOT NULL")
        values = set()
        while batch := cursor.fetchmany(5000):
            values.update(str(row[0]).strip() for row in batch if row[0] and str(row[0]).strip())
        return values
    finally:
        db.close()


def lastfm_tags(path: Path, limit: int = 20000) -> set[str]:
    if not path.exists():
        return set()
    db = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    try:
        rows = db.execute("""
          SELECT t.tag FROM tid_tag x JOIN tags t ON t.rowid=x.tag
          GROUP BY t.rowid,t.tag ORDER BY count(*) DESC LIMIT ?
        """, [limit]).fetchall()
        return {str(row[0]).strip() for row in rows if row[0] and str(row[0]).strip()}
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=os.environ.get(
        "CRATE_DATABASE_URL", "postgresql://crate_local:crate_local_dev_only@127.0.0.1:55439/crate"))
    parser.add_argument("--out-dir", type=Path, default=Path("data/processed/entities"))
    parser.add_argument("--music-kb", type=Path, default=Path("data/processed/music_kb.duckdb"))
    parser.add_argument("--lastfm-db", type=Path, default=Path("data/lastfm_tags.db"))
    parser.add_argument("--lastfm-tag-limit", type=int, default=20000)
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    with psycopg.connect(args.dsn) as pg:
        albums, album_tags = load_album_groups(pg)
        album_n = write_jsonl(args.out_dir / "albums.jsonl", albums)
        track_tags: set[str] = set()
        track_n = write_jsonl(args.out_dir / "tracks.jsonl", iter_track_profiles(pg, track_tags))
        artist_tags = library_artist_tags(pg)
    vocab: dict[str, dict[str, Any]] = {}
    collect_vocab(vocab, "local_album", album_tags)
    collect_vocab(vocab, "local_track", track_tags)
    collect_vocab(vocab, "local_artist", artist_tags)
    collect_vocab(vocab, "musicbrainz_artist", musicbrainz_tags(args.music_kb))
    collect_vocab(vocab, "lastfm_top_tags", lastfm_tags(args.lastfm_db, args.lastfm_tag_limit))

    def tag_analyses():
        for key in sorted(vocab):
            value = vocab[key]
            result = analyze_tag(value["raw_tag"])
            yield result.model_copy(update={"sources": sorted(value["sources"])})

    tag_n = write_jsonl(args.out_dir / "tag_facets.jsonl", tag_analyses())
    catalog = [GenreCatalogEntry(
        canonical_id=key, name=key.replace("_", " "), aliases=list(aliases),
        parent_genres=list(PARENTS.get(key, ()))
    ).model_dump(mode="json") for key, aliases in sorted(GENRES.items())]
    (args.out_dir / "genre_catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest = {
        "created_at": datetime.now().astimezone().isoformat(),
        "source": ["local PostgreSQL library tables", str(args.music_kb), str(args.lastfm_db)],
        "entity_key_policy": "MBID first, then Chromaprint fingerprint, then local ID",
        "counts": {"albums": album_n, "tracks": track_n, "unique_raw_tags": tag_n,
                   "lastfm_tag_limit": args.lastfm_tag_limit},
        "files": ["albums.jsonl", "tracks.jsonl", "tag_facets.jsonl", "genre_catalog.json"],
    }
    (args.out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {album_n:,} albums, {track_n:,} tracks, and {tag_n:,} unique tag analyses to {args.out_dir}")


if __name__ == "__main__":
    main()
