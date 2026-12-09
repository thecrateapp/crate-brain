"""Check the estimated prominence against the owner's reference pairs, and fit its weights.

A reference pair names a well known entity and an obscure one of the same kind
(``eval/prominence_pairs.toml``). The report reads a built catalog and prints the share
of pairs whose well known side scores strictly above the other; a pair with a side
without an estimate, or a tie, is not ordered. It exits non-zero below ``--threshold``
(0.90, a proposed value), or when there are no pairs: until the owner supplies them the
estimate is not accepted.

``--fit`` grid-searches the weights of each kind with pairs on the canonical directory
and writes them as TOML. Each kind is fitted on its own, with the inherited estimates the
canonical already holds; kinds without pairs, and signals no paired entity has, keep their
current weights. Among equally good weights the closest to the current ones wins.
"""
from __future__ import annotations

import argparse
import itertools
import json
import sqlite3
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from src.common.mbid import mbid_key, mbid_text
from src.eval.scene_report import write_atomic
from src.merge.prominence import (KIND_SIGNALS, WEIGHTS_PATH, format_weights, load_weights,
                                  pair_percentiles, score)

DEFAULT_PAIRS = Path(__file__).resolve().parents[2] / "eval" / "prominence_pairs.toml"
THRESHOLD = 0.90
GRID = (0.0, 0.5, 1.0, 2.0)


@dataclass(frozen=True)
class Pair:
    kind: str
    higher: str
    lower: str
    note: str = ""


@dataclass(frozen=True)
class Result:
    ordered: int
    total: int
    # Pairs with at least one side without an estimate.
    unscored: int

    @property
    def share(self) -> float:
        return self.ordered / self.total if self.total else 0.0


def load_pairs(path: Path) -> list[Pair]:
    """The ``[[pair]]`` entries of ``path``; an entry of an unknown kind is refused."""
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    pairs = []
    for number, entry in enumerate(data.get("pair", []), start=1):
        kind, higher, lower = entry.get("kind"), entry.get("higher"), entry.get("lower")
        if kind not in KIND_SIGNALS:
            raise ValueError(f"{path}: pair {number}: unknown kind {kind!r}")
        if not (isinstance(higher, str) and isinstance(lower, str) and higher and lower
                and higher != lower):
            raise ValueError(f"{path}: pair {number}: needs two different MBIDs")
        pairs.append(Pair(kind, mbid_text(mbid_key(higher)), mbid_text(mbid_key(lower)),
                          str(entry.get("note", ""))))
    return pairs


def _ordered(higher: int | None, lower: int | None) -> bool:
    return higher is not None and lower is not None and higher > lower


def _estimate(db: sqlite3.Connection, kind: str, mbid: str) -> int | None:
    if kind == "recording":
        columns = {row[1] for row in db.execute("PRAGMA table_info(recordings)")}
        if "prominence" not in columns:
            return None
        row = db.execute("SELECT prominence FROM recordings WHERE recording_mbid=?",
                         [mbid_key(mbid)]).fetchone()
        return None if row is None else row[0]
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='signals'"
                      ).fetchone():
        return None
    row = db.execute("SELECT signals_json FROM signals WHERE kind=? AND mbid=?",
                     [kind, mbid_key(mbid)]).fetchone()
    found = json.loads(row[0]).get("prominence") if row else None
    return None if found is None else found["value"]


def evaluate(pairs: Sequence[Pair], catalog: Path, verbose: bool = False) -> Result:
    """How many ``pairs`` the estimates of ``catalog`` order correctly."""
    db = sqlite3.connect(f"{Path(catalog).resolve().as_uri()}?mode=ro", uri=True)
    ordered = unscored = 0
    try:
        for pair in pairs:
            higher = _estimate(db, pair.kind, pair.higher)
            lower = _estimate(db, pair.kind, pair.lower)
            ok = _ordered(higher, lower)
            ordered += ok
            unscored += higher is None or lower is None
            if verbose:
                state = ("ordered" if ok else "unscored" if None in (higher, lower)
                         else "tied" if higher == lower else "inverted")
                print(f"{state:9} {pair.kind:9} {pair.higher} ({higher}) > "
                      f"{pair.lower} ({lower}) {pair.note}".rstrip())
    finally:
        db.close()
    return Result(ordered, len(pairs), unscored)


def _fit_kind(pairs: Sequence[Pair], found: Mapping[str, Mapping[str, float]],
              current: Mapping[str, float], grid: Sequence[float]) -> tuple[dict, int]:
    """The best weights of one kind on its ``pairs``, and how many they order."""
    names = sorted({name for pair in pairs for mbid in (pair.higher, pair.lower)
                    for name in found.get(mbid, {})})

    def scored(mbid: str, weights: Mapping[str, float]) -> int | None:
        result = score(found.get(mbid, {}), weights)
        return None if result is None else result[0]

    best: tuple[tuple, dict] | None = None
    for combo in itertools.product(grid, repeat=len(names)):
        trial = {**current, **dict(zip(names, combo))}
        ordered = sum(_ordered(scored(pair.higher, trial), scored(pair.lower, trial))
                      for pair in pairs)
        distance = sum(abs(trial[name] - current[name]) for name in names)
        key = (-ordered, distance, combo)
        if best is None or key < best[0]:
            best = (key, trial)
    assert best is not None  # the grid always yields at least the empty combination
    return best[1], -best[0][0]


def fit(pairs: Sequence[Pair], canonical: Path, out: Path = WEIGHTS_PATH,
        grid: Sequence[float] = GRID) -> dict[str, dict[str, float]]:
    """Choose the weights that order the most ``pairs`` and write them to ``out``."""
    current = load_weights()
    wanted = {kind: {mbid for pair in pairs if pair.kind == kind
                     for mbid in (pair.higher, pair.lower)} for kind in KIND_SIGNALS}
    percentiles = pair_percentiles(canonical, wanted)
    weights = {kind: dict(values) for kind, values in current.items()}
    for kind in KIND_SIGNALS:
        kind_pairs = [pair for pair in pairs if pair.kind == kind]
        if kind_pairs:
            weights[kind], ordered = _fit_kind(kind_pairs, percentiles.get(kind, {}),
                                               current[kind], grid)
            print(f"fit {kind}: {ordered}/{len(kind_pairs)} pairs ordered", flush=True)
    write_atomic(Path(out), format_weights(weights))
    return weights


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS)
    parser.add_argument("--catalog", type=Path, help="the SQLite catalog to check")
    parser.add_argument("--threshold", type=float, default=THRESHOLD,
                        help="share of pairs that must be ordered (default: %(default)s)")
    parser.add_argument("--fit", action="store_true",
                        help="fit the weights on the pairs instead of checking a catalog")
    parser.add_argument("--canonical", type=Path, help="canonical directory, for --fit")
    parser.add_argument("--weights-out", type=Path, default=WEIGHTS_PATH)
    args = parser.parse_args(argv)
    if args.fit and args.canonical is None:
        parser.error("--fit needs --canonical")
    if not args.fit and args.catalog is None:
        parser.error("--catalog is required")
    pairs = load_pairs(args.pairs)
    if not pairs:
        print(f"{args.pairs}: no pairs; the estimate cannot be accepted without them")
        return 1
    if args.fit:
        fit(pairs, args.canonical, args.weights_out)
        print(f"weights written to {args.weights_out}; rebuild the canonical and check "
              "the catalog again")
        return 0
    result = evaluate(pairs, args.catalog, verbose=True)
    print(f"ordered {result.ordered}/{result.total} pairs ({result.share:.1%}); "
          f"{result.unscored} with a side unscored")
    if result.share < args.threshold:
        print(f"FAIL: {result.share:.2f} is below the threshold {args.threshold:.2f}")
        return 1
    print(f"PASS: at or above the threshold {args.threshold:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
