"""An estimated prominence, from 0 to 100, for artists, albums and recordings.

Prominence is an estimate, never a measurement: it travels with ``basis`` (the signals
that entered) and ``coverage`` (the share of its kind's signals the entity has), under
``"source": "estimated"``. No page views and no request to any service enter it; it is
computed from the signals of :mod:`src.merge.signals` alone.

Method, the same for the three kinds:

1. Each signal becomes its percentile rank among the entities of the kind that have it.
   The rank is the mid-rank ``(below + equal / 2) / n``: tied values share it, it never
   reaches 0 or 1, and only the order counts, so a heavy tail (an artist with millions of
   listens) weighs no more than the next value up would.
2. The score is the weighted mean of the available percentiles, times 100, rounded half
   up. Weights live in ``prominence_weights.toml``; they start equal and
   ``src.eval.prominence_report --fit`` tunes them on the owner's reference pairs.
3. With fewer than two independent signals there is no score (no key, not 0).

**Independence.** Signals of the same upstream family count once for rule 3:

* ``listenbrainz``: ``listens`` and ``listeners`` (the same scrobbles, counted two ways).
* ``wikidata``: ``sitelinks``.
* ``discogs``: ``discogs_versions``.
* ``musicbrainz``: ``rating``, ``events``, ``editions``, ``countries``, ``appearances``
  and ``recordings_of_work``. They describe different things (votes, concerts, releases,
  covers) but are all entered by the same editors into the same database, so how much
  MusicBrainz knows about an entity moves them together.
* ``inherited``: an album's ``artist_prominence``, a recording's ``album_prominence``
  and ``artist_prominence``. An album's score already contains its artist's, so the two
  are one family; inheritance alone never makes a score, the entity needs evidence of its
  own from another family.

``rating`` enters as its number of votes (attention), not its value: a 5.0 from one vote
says nothing about prominence. A signal weighted 0 is left out of the score, the basis
and rule 3, but still counts in ``coverage``.

Artists are scored first, then albums (which inherit their artist's score), then
recordings (their album's and artist's). Ranks are computed in DuckDB over distinct
values; Python only scores one streamed row at a time, so memory does not grow with the
36.8M recordings.
"""
from __future__ import annotations

import json
import math
import tempfile
import tomllib
from collections import Counter
from pathlib import Path
from typing import Iterator, Mapping

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from src.merge.evidence import MEMORY_LIMIT, THREADS
from src.merge.signals import SIGNALS, _write

KIND_SIGNALS: dict[str, tuple[str, ...]] = {
    "artist": ("listens", "listeners", "sitelinks", "rating", "events"),
    "album": ("listens", "listeners", "sitelinks", "editions", "countries", "discogs_versions",
              "rating", "artist_prominence"),
    "recording": ("listens", "listeners", "sitelinks", "appearances", "recordings_of_work",
                  "album_prominence", "artist_prominence"),
}
FAMILIES: dict[str, str] = {
    "listens": "listenbrainz", "listeners": "listenbrainz",
    "sitelinks": "wikidata",
    "discogs_versions": "discogs",
    "rating": "musicbrainz", "events": "musicbrainz", "editions": "musicbrainz",
    "countries": "musicbrainz", "appearances": "musicbrainz", "recordings_of_work": "musicbrainz",
    "artist_prominence": "inherited", "album_prominence": "inherited",
}
# Signals read from another table than the entity's own ``signals`` row.
INHERITED = {"artist_prominence", "album_prominence"}
MIN_FAMILIES = 2
SOURCE = "estimated"
WEIGHTS_PATH = Path(__file__).with_name("prominence_weights.toml")
BATCH = 50_000
SCORES = pa.schema([("mbid", pa.string()), ("value", pa.int32()),
                    ("basis", pa.list_(pa.string())), ("coverage", pa.float64())])
RECORDING_PROMINENCE = pa.schema([("recording_mbid", pa.string()),
                                  ("prominence", pa.int32())])
Weights = Mapping[str, Mapping[str, float]]


def value_ranks(values: Mapping[str, float]) -> dict[float, float]:
    """The mid-rank percentile of each distinct value among ``values`` (entity -> value)."""
    counts, ranks, below = Counter(values.values()), {}, 0
    for value in sorted(counts):
        ranks[value] = (below + 0.5 * counts[value]) / len(values)
        below += counts[value]
    return ranks


def percentile_ranks(values: Mapping[str, float]) -> dict[str, float]:
    """Each entity's percentile rank (0..1) among ``values``; tied values share a rank."""
    ranks = value_ranks(values)
    return {key: ranks[value] for key, value in values.items()}


def score(percentiles: Mapping[str, float],
          weights: Mapping[str, float]) -> tuple[int, list[str]] | None:
    """Weighted mean of ``percentiles`` (signal -> 0..1) as 0-100, with its basis.

    ``None`` when the signals with a positive weight come from fewer than two families.
    """
    basis = sorted(name for name in percentiles if weights.get(name, 0.0) > 0)
    if len({FAMILIES[name] for name in basis}) < MIN_FAMILIES:
        return None
    mean = (sum(weights[name] * percentiles[name] for name in basis)
            / sum(weights[name] for name in basis))
    return min(100, max(0, math.floor(100 * mean + 0.5))), basis


def prominence(signals: Mapping[str, float], weights: Mapping[str, float],
               ranks: Mapping[str, Mapping[float, float]]) -> tuple[int, list[str]] | None:
    """The score of one entity and the names of the signals it used.

    ``signals`` maps a signal name to the entity's raw value, ``ranks`` a signal name to
    the percentile of each value of the kind's population (:func:`value_ranks`): a tied
    value shares its rank, so the percentile depends on the value alone. ``None`` below
    two independent signals.
    """
    return score({name: ranks[name][value] for name, value in signals.items()
                  if value is not None}, weights)


def load_weights(path: Path = WEIGHTS_PATH) -> dict[str, dict[str, float]]:
    """Read the weights, requiring every kind and exactly its signals, none negative."""
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    weights: dict[str, dict[str, float]] = {}
    for kind, names in data.items():
        if kind not in KIND_SIGNALS or not isinstance(names, dict):
            raise ValueError(f"{path}: unknown kind [{kind}]")
        unknown = sorted(set(names) - set(KIND_SIGNALS[kind]))
        missing = sorted(set(KIND_SIGNALS[kind]) - set(names))
        if unknown or missing:
            raise ValueError(f"{path}: [{kind}] unknown signals {unknown}, missing {missing}")
        for name, value in names.items():
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value < 0):
                raise ValueError(f"{path}: [{kind}] {name} must be a number >= 0, not {value!r}")
        weights[kind] = {name: float(names[name]) for name in KIND_SIGNALS[kind]}
    if missing_kinds := sorted(set(KIND_SIGNALS) - set(weights)):
        raise ValueError(f"{path}: missing kinds {missing_kinds}")
    return weights


def format_weights(weights: Weights) -> str:
    """``weights`` as the TOML :func:`load_weights` reads."""
    lines = ["# Weights of the estimated prominence (src/merge/prominence.py), per kind and",
             "# signal. Written by src.eval.prominence_report --fit; a weight of 0 leaves a",
             "# signal out of the score and its basis."]
    for kind in KIND_SIGNALS:
        lines += ["", f"[{kind}]",
                  *(f"{name} = {float(weights[kind][name])!r}" for name in sorted(weights[kind]))]
    return "\n".join(lines) + "\n"


def _connect(work: Path) -> duckdb.DuckDBPyConnection:
    work.unlink(missing_ok=True)
    return duckdb.connect(str(work), config={
        "memory_limit": MEMORY_LIMIT, "preserve_insertion_order": False, "threads": THREADS,
        "temp_directory": f"{work}.tmp"})


def _load_signals(db: duckdb.DuckDBPyConnection, out: Path) -> None:
    """``sig``: a copy of ``signals.parquet``, so the file can be rewritten afterwards."""
    path = out / "signals.parquet"
    if path.exists():
        db.execute("CREATE TABLE sig AS SELECT kind, mbid, signals_json FROM read_parquet(?)",
                   [str(path)])
    else:
        db.execute("CREATE TABLE sig (kind VARCHAR, mbid VARCHAR, signals_json VARCHAR)")


def _own(name: str) -> str:
    """The raw value of signal ``name`` in a ``signals`` row ``s``; NULL when absent."""
    field = "votes" if name == "rating" else "value"
    return (f"NULLIF(TRY_CAST(json_extract_string(s.signals_json, '$.{name}.{field}') "
            f"AS DOUBLE), 0) AS {name}")


def _values(db: duckdb.DuckDBPyConnection, kind: str, out: Path) -> bool:
    """``<kind>_values(mbid, <signal>...)``: raw values of every published entity.

    Needs ``artist_scores`` (albums, recordings) and ``album_scores`` (recordings).
    Returns whether the kind is published at all.
    """
    own = ", ".join(_own(name) for name in KIND_SIGNALS[kind]
                    if name not in INHERITED and name != "appearances")
    if kind == "artist":
        db.execute(f"""CREATE OR REPLACE TABLE artist_values AS
                       SELECT s.mbid, {own} FROM sig s WHERE s.kind = 'artist'""")
        return True
    if kind == "album":
        albums = out / "albums.parquet"
        if not albums.exists():
            return False
        db.execute(f"""
          CREATE OR REPLACE TABLE album_values AS
          SELECT a.rg_mbid AS mbid, {own}, CAST(p.value AS DOUBLE) AS artist_prominence
          FROM read_parquet(?) a
          LEFT JOIN sig s ON s.kind = 'album' AND s.mbid = a.rg_mbid
          LEFT JOIN artist_scores p ON p.mbid = a.artist_mbid""", [str(albums)])
        return True
    recordings = out / "recordings.parquet"
    if not recordings.exists():
        return False
    db.execute(f"""
      CREATE OR REPLACE TABLE recording_values AS
      SELECT r.recording_mbid AS mbid, {own},
             NULLIF(CAST(r.appearances AS DOUBLE), 0) AS appearances,
             CAST(al.value AS DOUBLE) AS album_prominence,
             CAST(ar.value AS DOUBLE) AS artist_prominence
      FROM read_parquet(?) r
      LEFT JOIN sig s ON s.kind = 'recording' AND s.mbid = r.recording_mbid
      LEFT JOIN album_scores al ON al.mbid = r.rg_mbid
      LEFT JOIN artist_scores ar ON ar.mbid = r.artist_mbid""", [str(recordings)])
    return True


def _ranks(db: duckdb.DuckDBPyConnection, kind: str) -> None:
    """``<kind>_<signal>_ranks(v, p)``: the mid-rank of each distinct value, as in
    :func:`value_ranks`."""
    for name in KIND_SIGNALS[kind]:
        db.execute(f"""
          CREATE OR REPLACE TABLE {kind}_{name}_ranks AS
          SELECT v, CAST((sum(n) OVER (ORDER BY v ROWS BETWEEN UNBOUNDED PRECEDING
                                       AND CURRENT ROW) - 0.5 * n)
                         / sum(n) OVER () AS DOUBLE) AS p
          FROM (SELECT {name} AS v, count(*) AS n FROM {kind}_values
                WHERE {name} IS NOT NULL GROUP BY {name})""")


def _percentile_rows(db: duckdb.DuckDBPyConnection, kind: str,
                     wanted: str = "") -> Iterator[tuple[str, dict[str, float]]]:
    """``(mbid, {signal: percentile})`` of each entity, streamed; ``wanted`` names a table
    of ``mbid`` to keep only those."""
    names = KIND_SIGNALS[kind]
    columns = ", ".join(f"r_{name}.p AS {name}" for name in names)
    joins = " ".join(f"LEFT JOIN {kind}_{name}_ranks r_{name} ON r_{name}.v = e.{name}"
                     for name in names)
    keep = f"WHERE e.mbid IN (SELECT mbid FROM {wanted})" if wanted else ""
    reader = db.execute(f"SELECT e.mbid, {columns} FROM {kind}_values e {joins} {keep}"
                        ).to_arrow_reader(BATCH)
    for batch in reader:
        for row in batch.to_pylist():
            yield row["mbid"], {name: row[name] for name in names if row[name] is not None}


def _scored(db: duckdb.DuckDBPyConnection, kind: str,
            weights: Mapping[str, float]) -> Iterator[dict]:
    total = len(KIND_SIGNALS[kind])
    for mbid, percentiles in _percentile_rows(db, kind):
        if found := score(percentiles, weights):
            yield {"mbid": mbid, "value": found[0], "basis": found[1],
                   "coverage": round(len(percentiles) / total, 2)}


def _score_kind(db: duckdb.DuckDBPyConnection, kind: str, out: Path, work: Path,
                weights: Mapping[str, float]) -> int:
    """Fill ``<kind>_scores(mbid, value, basis, coverage)``; returns how many scored."""
    path = work / f"prominence_{kind}_scores.parquet"
    written = 0
    if _values(db, kind, out):
        _ranks(db, kind)
        written = _write(path, SCORES, _scored(db, kind, weights))
    if not written:
        db.execute(f"""CREATE OR REPLACE TABLE {kind}_scores (mbid VARCHAR, value INTEGER,
                       basis VARCHAR[], coverage DOUBLE)""")
    else:
        db.execute(f"CREATE OR REPLACE TABLE {kind}_scores AS SELECT * FROM read_parquet(?)",
                   [str(path)])
    path.unlink(missing_ok=True)
    return written


def _merged(db: duckdb.DuckDBPyConnection) -> Iterator[dict]:
    """The ``signals`` rows with ``prominence`` set on the scored artists and albums."""
    reader = db.execute("""
      SELECT s.kind, s.mbid, s.signals_json, p.value, p.basis, p.coverage
      FROM sig s LEFT JOIN (
        SELECT 'artist' AS kind, mbid, value, basis, coverage FROM artist_scores
        UNION ALL SELECT 'album', mbid, value, basis, coverage FROM album_scores
      ) p ON p.kind = s.kind AND p.mbid = s.mbid
      ORDER BY s.kind, s.mbid""").to_arrow_reader(BATCH)
    for batch in reader:
        for row in batch.to_pylist():
            text = row["signals_json"]
            # Untouched unless it gets an estimate or carries one from an earlier run.
            if row["value"] is not None or '"prominence"' in text:
                found = json.loads(text)
                found.pop("prominence", None)
                if row["value"] is not None:
                    found["prominence"] = {"value": row["value"], "source": SOURCE,
                                           "basis": row["basis"], "coverage": row["coverage"]}
                text = json.dumps(found, sort_keys=True)
            yield {"kind": row["kind"], "mbid": row["mbid"], "signals_json": text}


def write_prominence(root: Path, out: Path,
                     weights: Weights | None = None) -> dict[str, int]:
    """Add ``prominence`` to the artist and album rows of ``out/signals.parquet`` and write
    ``out/recordings_prominence.parquet (recording_mbid, prominence)``.

    Everything read is under ``out`` (the canonical directory of the snapshot ``root``):
    ``signals.parquet`` and the published ``albums`` and ``recordings``. A canonical
    without recordings gets no recording file, and a stale one is removed. ``signals``
    keeps its rows and every other key; both files are written atomically.
    """
    out = Path(out)
    weights = load_weights() if weights is None else weights
    work = out / "prominence.duckdb"
    db = _connect(work)
    try:
        _load_signals(db, out)
        counts = {}
        for kind in ("artist", "album"):
            counts[f"prominence_{kind}s"] = _score_kind(db, kind, out, out, weights[kind])
        target = out / "recordings_prominence.parquet"
        if _values(db, "recording", out):
            _ranks(db, "recording")
            counts["prominence_recordings"] = _write(target, RECORDING_PROMINENCE, (
                {"recording_mbid": row["mbid"], "prominence": row["value"]}
                for row in _scored(db, "recording", weights["recording"])))
        else:
            target.unlink(missing_ok=True)
            counts["prominence_recordings"] = 0
        _write(out / "signals.parquet", SIGNALS, _merged(db))
    finally:
        db.close()
        work.unlink(missing_ok=True)
    return counts


def pair_percentiles(canonical: Path,
                     wanted: Mapping[str, set[str]]) -> dict[str, dict[str, dict[str, float]]]:
    """``kind -> mbid -> {signal: percentile}`` for the ``wanted`` entities of each kind.

    Percentiles are ranked over the whole kind of ``canonical``; the inherited signals are
    the estimates already stored there (from the weights it was built with).
    """
    canonical = Path(canonical)
    found: dict[str, dict[str, dict[str, float]]] = {}
    with tempfile.TemporaryDirectory(prefix="prominence-fit-") as scratch:
        db = _connect(Path(scratch) / "fit.duckdb")
        try:
            _load_signals(db, canonical)
            for kind in ("artist", "album"):
                db.execute(f"""
                  CREATE TABLE {kind}_scores AS
                  SELECT mbid, CAST(json_extract_string(signals_json, '$.prominence.value')
                                    AS INTEGER) AS value
                  FROM sig WHERE kind = '{kind}' AND signals_json LIKE '%"prominence"%'""")
            for kind, mbids in wanted.items():
                if not mbids or not _values(db, kind, canonical):
                    continue
                _ranks(db, kind)
                db.register("wanted", pa.table({"mbid": sorted(mbids)}))
                found[kind] = dict(_percentile_rows(db, kind, "wanted"))
                db.unregister("wanted")
        finally:
            db.close()
    return found
