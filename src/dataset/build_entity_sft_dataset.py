"""Convert album, track, and tag-facet JSONL profiles into validated ChatML."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Type

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.dataset.schema import (AlbumProfile, GenreTagAnalysis, SFTRecord,
                               TrackProfile)


SYSTEM = (
    "Return exactly one valid JSON object matching the requested music schema. "
    "Preserve canonical genre IDs and facet distinctions. Use null or empty arrays "
    "for unknown values; do not invent facts."
)


def examples(path: Path, model: Type[BaseModel], kind: str, seed: str):
    with path.open(encoding="utf-8") as source:
        for line in source:
            if not line.strip():
                continue
            data = json.loads(line)
            item = model.model_validate(data)
            if kind == "tag" and item.status == "unmapped":
                continue
            profile = item.model_dump_json()
            if kind == "tag":
                prompt = f"Normalize this music tag into era, canonical genre, scene, mood, and sonic facets: {item.raw_tag}"
                key = f"tag:{item.raw_tag.casefold()}"
            elif kind == "album":
                prompt = f"Return the structured profile for album {item.album} by {item.artist}."
                key = f"album:{item.entity_id}"
            else:
                prompt = f"Return the structured profile for track {item.track} by {item.artist}."
                key = f"track:{item.entity_id}"
            record = SFTRecord.model_validate({"messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": prompt},
                {"role": "assistant", "content": profile},
            ]}).model_dump(mode="json")
            digest = hashlib.sha256(f"{seed}:{key}".encode()).hexdigest()
            split = "val" if int(digest[:8], 16) % 100 < 5 else "train"
            yield split, record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=Path("data/processed/entities"))
    parser.add_argument("--out-dir", type=Path, default=Path("data/processed"))
    parser.add_argument("--prefix", default="music_entities")
    parser.add_argument("--seed", default="crate-music-entities-v1")
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "album": (args.input_dir / "albums.jsonl", AlbumProfile),
        "track": (args.input_dir / "tracks.jsonl", TrackProfile),
        "tag": (args.input_dir / "tag_facets.jsonl", GenreTagAnalysis),
    }
    handles = {split: (args.out_dir / f"{split}_{args.prefix}.jsonl").open("w", encoding="utf-8")
               for split in ("train", "val")}
    counts = {"train": 0, "val": 0}
    try:
        for kind, (path, model) in paths.items():
            if not path.exists():
                raise FileNotFoundError(path)
            for split, record in examples(path, model, kind, args.seed):
                handles[split].write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
                counts[split] += 1
    finally:
        for handle in handles.values():
            handle.close()
    print(f"Wrote {counts['train']:,} train and {counts['val']:,} validation music-entity examples")


if __name__ == "__main__":
    main()
