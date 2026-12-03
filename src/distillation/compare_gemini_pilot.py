"""Compare Gemini predictions against current profiles and source evidence."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import pycountry

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src.dataset.schema import ArtistProfile

FIELDS = ("origin", "era", "genres", "scene", "labels", "language", "mood", "rhythm", "sonic_traits", "sonic_peers")


def load_jsonl(path: Path, key: str) -> dict:
    if not path.exists():
        return {}
    return {row[key]: row for row in (json.loads(line) for line in path.open(encoding="utf-8") if line.strip())}


def country_label(code):
    if not code:
        return None
    value = str(code).strip()
    found = pycountry.countries.get(alpha_2=value.upper())
    if not found:
        try:
            found = pycountry.countries.lookup(value)
        except LookupError:
            pass
    return found.name if found else str(code)


def country_key(value):
    if not value:
        return None
    try:
        return pycountry.countries.lookup(str(value)).alpha_2
    except LookupError:
        return str(value).strip().casefold()


def expected_decades(start, end):
    def year(value):
        match = re.match(r"\s*(\d{4})", str(value or ""))
        return int(match.group(1)) if match else None
    first, last = year(start), year(end)
    if first is None:
        return None
    last = last or 2026
    return [f"{n}s" for n in range(first//10*10, last//10*10+1, 10)]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", type=Path, default=Path("data/processed/gemini_pilot_manifest.jsonl"))
    ap.add_argument("--predictions", type=Path, default=Path("data/processed/gemini_pilot_predictions.jsonl"))
    ap.add_argument("--out", type=Path, default=Path("data/processed/gemini_pilot_comparison.jsonl"))
    args = ap.parse_args()
    samples = load_jsonl(args.manifest, "sample_id")
    predictions = load_jsonl(args.predictions, "sample_id")
    if not predictions:
        print("No Gemini predictions found; comparison not produced.")
        return
    results = []
    for sample_id, pred_row in predictions.items():
        sample = samples[sample_id]
        baseline = sample["baseline_profile"]
        evidence = sample["source_evidence"]
        profile = ArtistProfile.model_validate(pred_row["profile"]).model_dump(mode="json")
        differences = {field: profile[field] != baseline[field] for field in FIELDS}
        lib = evidence["library_artist"]
        audio = evidence["audio_profile"]
        decades = expected_decades(lib.get("formed"), lib.get("ended"))
        source_checks = {
            "artist_name": profile["artist"].casefold() == sample["artist"].casefold(),
            "country": country_key(profile["origin"]["country"]) == country_key(country_label(lib.get("country_code"))),
            "active_decades": decades is None or profile["era"]["active_decades"] == decades,
            "tempo_profile": profile["rhythm"]["tempo_profile"] == baseline["rhythm"]["tempo_profile"],
            "sonic_peers": profile["sonic_peers"] == audio["sonic_peers"],
            "city_requires_review": True,
            "genres_scene_labels_mood_language_require_review": True,
        }
        results.append({
            "sample_id": sample_id, "artist_mbid": sample["artist_mbid"], "artist": sample["artist"],
            "schema_valid": True, "baseline_differences": differences,
            "fields_changed": [k for k,v in differences.items() if v],
            "source_checks": source_checks, "predicted_profile": profile,
            "baseline_profile": baseline, "manual_review": "pending",
        })
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as out:
        for result in results:
            out.write(json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n")
    changed = {field: sum(r["baseline_differences"][field] for r in results) for field in FIELDS}
    hard_checks = ["artist_name", "country", "active_decades", "tempo_profile", "sonic_peers"]
    passed = {key: sum(bool(r["source_checks"][key]) for r in results) for key in hard_checks}
    print(f"Compared {len(results)} predictions; baseline differences={changed}; source checks={passed}")
    print(f"Review file: {args.out}")


if __name__ == "__main__":
    main()
