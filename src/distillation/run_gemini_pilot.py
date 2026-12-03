"""Run the Gemini pilot only with an explicit --execute flag.

Default behavior is a local dry-run preview. This script has not been run
against Gemini during pilot preparation.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src.dataset.schema import ArtistProfile

SYSTEM = """You are creating a factual music-artist profile from the supplied source evidence.
Use only facts supported by the evidence. Do not fill gaps from memory or guess.
If a scalar fact is unsupported, return null. If a list facet has no supported items, return [].
For sonic_peers, copy the supplied audio_profile.sonic_peers exactly and in order.
Map only supported tags into genre, scene, mood, and sonic_traits. Return the requested JSON schema only."""


def build_prompt(sample: dict) -> str:
    return (SYSTEM + "\n\nSOURCE EVIDENCE (JSON):\n" +
            json.dumps(sample["source_evidence"], ensure_ascii=False, separators=(",", ":")) +
            f"\n\nCreate the profile for artist {json.dumps(sample['artist'], ensure_ascii=False)}.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", type=Path, default=Path("data/processed/gemini_pilot_manifest.jsonl"))
    ap.add_argument("--out", type=Path, default=Path("data/processed/gemini_pilot_predictions.jsonl"))
    ap.add_argument("--model", default="gemini-3.8-flash")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--execute", action="store_true", help="Send paid requests to Gemini; omitted means dry run")
    ap.add_argument("--delay", type=float, default=0.25)
    args = ap.parse_args()
    samples = [json.loads(line) for line in args.manifest.open(encoding="utf-8") if line.strip()]
    if args.limit:
        samples = samples[:args.limit]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    existing = set()
    if args.out.exists():
        existing = {json.loads(line)["sample_id"] for line in args.out.open(encoding="utf-8") if line.strip()}
    pending = [s for s in samples if s["sample_id"] not in existing]
    if not args.execute:
        print(f"DRY RUN: {len(pending)} Gemini requests would be sent; model={args.model}; no network calls made")
        for sample in pending[:3]:
            print(f"{sample['sample_id']} {sample['artist']}: prompt chars={len(build_prompt(sample))}")
        return

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise SystemExit("GEMINI_API_KEY is required with --execute")
    from google import genai
    client = genai.Client(api_key=api_key)
    schema = ArtistProfile.model_json_schema()
    with args.out.open("a", encoding="utf-8") as out:
        for sample in pending:
            response = client.interactions.create(
                model=args.model,
                input=build_prompt(sample),
                response_format={"type": "text", "mime_type": "application/json", "schema": schema},
            )
            profile = ArtistProfile.model_validate_json(response.output_text)
            out.write(json.dumps({
                "sample_id": sample["sample_id"], "artist_mbid": sample["artist_mbid"],
                "model": args.model, "profile": profile.model_dump(mode="json"),
            }, ensure_ascii=False, separators=(",", ":")) + "\n")
            out.flush()
            os.fsync(out.fileno())
            print(f"Saved prediction for {sample['artist']}", flush=True)
            if args.delay:
                time.sleep(args.delay)


if __name__ == "__main__":
    main()
