"""Samples to measure the accuracy of label relations and of title marks by hand.

``sample`` writes two CSV files with an empty ``correct`` column: label relations of
library albums and version marks read from library track titles. Fill the column with
``yes`` or ``no`` and ``score`` counts them. The snapshot is only read, and a sample is
never overwritten.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import tempfile
from pathlib import Path
from typing import Sequence

import duckdb

from src.common.names import facet_slug
from src.merge.evidence import MEMORY_LIMIT, THREADS
from src.merge.facet_values import title_marks

LABEL_COLUMNS = ("artist", "album", "label", "role", "confidence", "first_year", "url",
                 "correct")
TITLE_COLUMNS = ("artist", "title", "mark", "correct")
RELEASE_GROUP_URL = "https://musicbrainz.org/release-group/"
SIZE, SEED, BATCH = 200, 7, 50_000


def _rows(snapshot: Path, work: Path) -> tuple[list[tuple], list[tuple]]:
    """Every library label relation and title mark, in a stable order."""
    canonical = snapshot / "canonical"
    names = ("album_labels.parquet", "albums.parquet", "tracks.parquet", "featured_labels.json")
    if missing := [name for name in names if not (canonical / name).exists()]:
        raise SystemExit(f"{canonical} lacks {', '.join(missing)}")
    registry = json.loads((canonical / "featured_labels.json").read_text(encoding="utf-8"))
    labels = {facet_slug(entry["facet"]): entry["facet"] for entry in registry}
    db = duckdb.connect(str(work / "sample.duckdb"), config={
        "memory_limit": MEMORY_LIMIT, "preserve_insertion_order": False, "threads": THREADS,
        "temp_directory": str(work / "spill")})
    try:
        for table in ("album_labels", "albums", "tracks"):
            db.read_parquet(str(canonical / f"{table}.parquet")).create_view(table)
        relations = [
            (artist, album, labels.get(slug, slug), role, confidence, first_year,
             f"{RELEASE_GROUP_URL}{rg}", "")
            for artist, album, slug, role, confidence, first_year, rg in db.execute("""
              SELECT json_extract_string(a.profile_json, '$.artist'),
                     json_extract_string(a.profile_json, '$.album'),
                     r.slug, r.role, r.confidence, r.first_year, r.rg_mbid
              FROM album_labels r JOIN albums a USING (rg_mbid)
              WHERE r.rg_mbid IN (
                SELECT json_extract_string(profile_json, '$.release_group_mbid') FROM tracks)
              ORDER BY r.rg_mbid, r.slug""").fetchall()]
        marks = []
        cursor = db.execute("""
          SELECT json_extract_string(profile_json, '$.artist'),
                 json_extract_string(profile_json, '$.track')
          FROM tracks ORDER BY entity_id""")
        while batch := cursor.fetchmany(BATCH):
            marks += [(artist, title, mark.name, "")
                      for artist, title in batch for mark in title_marks(title)]
    finally:
        db.close()
    return relations, marks


def _write(path: Path, columns: Sequence[str], rows: Sequence[tuple]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(rows)
    os.replace(temporary, path)


def sample(snapshot: Path, out_dir: Path, size: int = SIZE,
           seed: int = SEED) -> dict[str, int]:
    """Write ``labels.csv`` and ``titles.csv``; return the rows of each."""
    out_dir = Path(out_dir)
    targets = {"labels": (out_dir / "labels.csv", LABEL_COLUMNS),
               "titles": (out_dir / "titles.csv", TITLE_COLUMNS)}
    for path, _ in targets.values():
        if path.exists():
            raise FileExistsError(f"{path} exists: a sample is never overwritten")
    with tempfile.TemporaryDirectory(prefix="accuracy-") as work:
        relations, marks = _rows(Path(snapshot), Path(work))
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {}
    for (name, (path, columns)), rows in zip(targets.items(), (relations, marks)):
        picked = random.Random(seed).sample(rows, min(size, len(rows)))
        _write(path, columns, picked)
        counts[name] = len(picked)
    return counts


def score(path: Path) -> tuple[int, int]:
    """``(judged, correct)`` of a filled sample; rows left empty are not judged."""
    judged = correct = 0
    with Path(path).open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if "correct" not in (reader.fieldnames or ()):
            raise ValueError(f"{path} has no 'correct' column")
        for row in reader:
            answer = (row["correct"] or "").strip().lower()
            if answer not in ("", "yes", "no"):
                raise ValueError(f"{path}, line {reader.line_num}: correct must be yes, no or "
                                 f"empty, got {answer!r}")
            judged += bool(answer)
            correct += answer == "yes"
    return judged, correct


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    drawing = commands.add_parser("sample", help="write the CSV files to judge")
    drawing.add_argument("--snapshot-dir", type=Path, required=True,
                         help="snapshot with its canonical tables")
    drawing.add_argument("--out-dir", type=Path, required=True)
    drawing.add_argument("--size", type=int, default=SIZE, help="rows of each file")
    drawing.add_argument("--seed", type=int, default=SEED)
    scoring = commands.add_parser("score", help="count a filled CSV file")
    scoring.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.command == "sample":
        counts = sample(args.snapshot_dir, args.out_dir, args.size, args.seed)
        print(f"wrote {counts['labels']} labels and {counts['titles']} titles to {args.out_dir}")
        return
    judged, correct = score(args.path)
    share = f" ({correct / judged:.1%})" if judged else ""
    print(f"judged {judged}, correct {correct}{share}")


if __name__ == "__main__":
    main()
