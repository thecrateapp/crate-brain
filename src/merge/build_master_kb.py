"""Build a first artist master table from the local library and audio profiles."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import duckdb
import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
import pycountry

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src.dataset.schema import ArtistProfile

GENRE_RULES = {
    "rock": ("rock",), "classic rock": ("classic rock",), "hard rock": ("hard rock",),
    "alternative rock": ("alternative rock", "alt rock"), "indie rock": ("indie rock",),
    "punk rock": ("punk rock", "punk"), "post-punk": ("post-punk", "post punk"),
    "metal": ("metal",), "heavy metal": ("heavy metal",), "death metal": ("death metal",),
    "black metal": ("black metal",), "pop": ("pop",), "synth-pop": ("synthpop", "synth-pop"),
    "electronic": ("electronic", "electronica"), "techno": ("techno",), "house": ("house",),
    "disco": ("disco",), "hip hop": ("hip hop", "hip-hop", "rap"), "jazz": ("jazz",),
    "blues": ("blues",), "soul": ("soul",), "funk": ("funk",), "reggae": ("reggae",),
    "country": ("country",), "folk": ("folk",), "classical": ("classical",),
    "ambient": ("ambient",), "trip hop": ("trip hop", "trip-hop"),
    "drum and bass": ("drum and bass", "dnb", "jungle"), "new wave": ("new wave",),
    "shoegaze": ("shoegaze",), "progressive rock": ("progressive rock", "prog rock"),
}
SCENES = ("madchester", "detroit techno", "seattle grunge", "east bay punk", "bristol trip hop",
          "motown", "krautrock", "riot grrrl", "new york punk", "c86")
MOOD_MAP = {"sad": "melancholic", "dark": "dark", "happy": "upbeat", "party": "energetic",
            "relaxed": "relaxed", "aggressive": "aggressive", "melancholic": "melancholic", "atmospheric": "atmospheric",
            "hypnotic": "hypnotic", "romantic": "romantic", "angry": "aggressive"}
TRAIT_TERMS = ("lo-fi", "lo fi", "instrumental", "female vocal", "male vocal", "experimental",
               "heavy", "acoustic", "distorted", "psychedelic", "orchestral", "minimalist")


def as_json(value, fallback):
    if value is None:
        return fallback
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return fallback
    return value


def decades(start, end):
    def year(v):
        m = re.match(r"\s*(\d{4})", str(v or ""))
        return int(m.group(1)) if m else None
    first = year(start)
    last = year(end) or datetime.now().year
    if first is None or last < first or last-first > 120:
        return []
    return [f"{d}s" for d in range(first//10*10, last//10*10+1, 10)]


def country_name(code):
    if not code:
        return None
    country = pycountry.countries.get(alpha_2=str(code).upper())
    return country.name if country else str(code)


def classify_tags(tags):
    lowered = [str(t).casefold().strip() for t in tags if t]
    genres = []
    for genre, aliases in GENRE_RULES.items():
        if any(any(alias in tag for alias in aliases) for tag in lowered):
            genres.append(genre)
    scenes = [scene for scene in SCENES if any(scene in tag for tag in lowered)]
    moods = [canonical for term, canonical in MOOD_MAP.items() if any(term in tag for tag in lowered)]
    traits = [term.replace("lo fi", "lo-fi") for term in TRAIT_TERMS if any(term in tag for tag in lowered)]
    return list(dict.fromkeys(genres)), list(dict.fromkeys(scenes)), list(dict.fromkeys(moods)), list(dict.fromkeys(traits))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dsn", default="postgresql://crate_local:crate_local_dev_only@127.0.0.1:55439/crate")
    ap.add_argument("--audio-db", type=Path, default=Path("data/processed/audio_profiles_pilot.duckdb"))
    ap.add_argument("--out-dir", type=Path, default=Path("data/processed"))
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument("--seed", default="crate-brain-v1")
    ap.add_argument("--output-prefix", default="pilot",
                    help="suffix for master, train/val JSONL, and manifest outputs")
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    with psycopg.connect(args.dsn) as pg, pg.cursor() as cur:
        cur.execute("""
          SELECT id,name,mbid,country,area,formed,ended,tags_json,track_count
          FROM library_artists WHERE mbid IS NOT NULL AND btrim(mbid)<>''
        """)
        artists = cur.fetchall()
        cur.execute("SELECT mbid FROM library_artists WHERE mbid IS NOT NULL GROUP BY mbid HAVING count(*)>1")
        collision_mbids = {r[0] for r in cur.fetchall()}

    audio = duckdb.connect(str(args.audio_db), read_only=True)
    profiles = {r[0]: r[1:] for r in audio.execute("""
        SELECT artist_id,track_count,bpm_p50,bpm_p25,bpm_p75,tempo_profile,energy_p50,
               energy_variance,danceability_p50,danceability_variance,dominant_moods,
               dominant_key,dominant_scale,rhythm_feel,sonic_traits,sonic_peers,confidence,mbid_collision
        FROM artist_audio_profiles
    """).fetchall()}
    audio.close()

    candidates = []
    for artist_id,name,mbid,country,area,formed,ended,tags_raw,library_tracks in artists:
        audio_row = profiles.get(artist_id)
        if not audio_row or mbid in collision_mbids:
            continue
        (track_count,bpm50,bpm25,bpm75,tempo,energy50,energyvar,dance50,dancevar,
         mood_raw,key,scale,feel_raw,traits_raw,peers_raw,audio_confidence,audio_collision) = audio_row
        if track_count < 3 or audio_collision:
            continue
        tags = as_json(tags_raw, [])
        genres, scenes, tag_moods, tag_traits = classify_tags(tags)
        audio_moods = [MOOD_MAP[str(m).casefold()] for m in as_json(mood_raw, [])
                       if str(m).casefold() in MOOD_MAP]
        moods = list(dict.fromkeys(audio_moods + tag_moods))[:4]
        traits = list(dict.fromkeys(as_json(traits_raw, []) + tag_traits))
        profile = ArtistProfile.model_validate({
            "artist": name,
            "origin": {"city": None, "country": country_name(country)},
            "era": {"active_decades": decades(formed, ended), "peak_era": None},
            "genres": genres, "scene": scenes, "labels": [], "language": None,
            "mood": moods,
            "rhythm": {"tempo_profile": tempo, "feel": as_json(feel_raw, [])},
            "sonic_traits": traits,
            "sonic_peers": as_json(peers_raw, []),
        })
        profile_data = profile.model_dump(mode="json")
        completeness = sum((bool(profile_data["origin"]["country"]),
            bool(profile_data["era"]["active_decades"]), bool(profile_data["genres"]),
            bool(profile_data["scene"]), bool(profile_data["labels"]), bool(profile_data["language"]),
            bool(profile_data["mood"]), bool(profile_data["rhythm"]["tempo_profile"]),
            bool(profile_data["rhythm"]["feel"]), bool(profile_data["sonic_traits"]),
            bool(profile_data["sonic_peers"])))
        candidates.append({
            "artist_id": artist_id, "artist_mbid": mbid, "artist": name,
            "profile": profile_data, "profile_json": profile.model_dump_json(),
            "completeness_score": completeness, "track_count": track_count,
            "bpm_p50": bpm50, "bpm_iqr": (bpm75-bpm25) if bpm75 is not None and bpm25 is not None else None,
            "energy_p50": energy50, "energy_variance": energyvar,
            "danceability_p50": dance50, "danceability_variance": dancevar,
            "confidence": audio_confidence,
        })

    candidates.sort(key=lambda r: (-r["completeness_score"], -r["track_count"], r["artist_mbid"]))
    candidates = candidates[:args.limit]
    master_path = args.out_dir / f"artists_master_{args.output_prefix}.parquet"
    pq.write_table(pa.Table.from_pylist(candidates), master_path)

    system = ("Return only one valid JSON object matching the artist profile schema. "
              "Use null for unknown scalar values and empty arrays for unknown lists; do not guess.")
    records = {"train": [], "val": []}
    for item in candidates:
        profile = ArtistProfile.model_validate(item["profile"])
        record = {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": f"Profile the artist: {profile.artist}"},
                {"role": "assistant", "content": profile.model_dump_json()},
            ]
        }
        from src.dataset.schema import SFTRecord
        record = SFTRecord.model_validate(record).model_dump(mode="json")
        digest = hashlib.sha256(f"{args.seed}:{item['artist_mbid']}".encode()).hexdigest()
        records["val" if int(digest[:8], 16) % 100 < 5 else "train"].append(record)
    for split, rows in records.items():
        path = args.out_dir / f"{split}_{args.output_prefix}.jsonl"
        with path.open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    manifest = {
        "created_at": datetime.now().astimezone().isoformat(),
        "status": "incremental_snapshot",
        "source": {"artists": "local Postgres library_artists", "audio": str(args.audio_db),
                   "musicbrainz_dump": "not merged yet; artist import is in progress",
                   "discogs_dump": "not merged yet; artist import is in progress"},
        "output_prefix": args.output_prefix,
        "candidate_count": len(candidates),
        "train_count": len(records["train"]),
        "validation_count": len(records["val"]),
        "limit": args.limit,
        "split": "deterministic 95/5 by artist MBID",
        "files": [master_path.name, f"train_{args.output_prefix}.jsonl",
                  f"val_{args.output_prefix}.jsonl"],
    }
    (args.out_dir / f"dataset_manifest_{args.output_prefix}.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Dataset {args.output_prefix}: {len(candidates)} artists; "
          f"train={len(records['train'])}, val={len(records['val'])}")


if __name__ == "__main__":
    main()
