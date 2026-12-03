"""Measure a published catalog: coverage, local resolution, latency and precision.

Precision only counts hand-verified rows of the reference set; until someone
verifies them it is reported as unmeasured (null).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import time
from pathlib import Path
from urllib.parse import quote

import httpx
import psycopg

STRATA = ("popular", "long_tail", "homonym", "person", "local")
DEFAULT_DSN = "postgresql://crate_local:crate_local_dev_only@127.0.0.1:55439/crate"


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def _ratio(hits: int, total: int) -> float | None:
    return hits / total if total else None


def score_gold(rows: list[dict], profiles: dict[str, dict]) -> dict:
    verified = [row for row in rows if row["verified"]]
    countries = countries_right = predicted = correct = expecting = covered = 0
    for row in verified:
        profile = profiles.get(row["mbid"]) or {"origin": {"country": None}, "genres": []}
        expected = row["expected"]
        if expected.get("country"):
            countries += 1
            countries_right += profile["origin"]["country"] == expected["country"]
        if expected.get("genres"):
            expecting += 1
            covered += bool(profile["genres"])
            predicted += len(profile["genres"])
            correct += len(set(profile["genres"]) & set(expected["genres"]))
    return {"verified": len(verified), "country_accuracy": _ratio(countries_right, countries),
            "genre_precision": _ratio(correct, predicted),
            "genre_coverage": _ratio(covered, expecting)}


def facet_coverage(db: sqlite3.Connection) -> dict[str, int]:
    """Artists with each non-empty facet."""
    return dict(db.execute("""
      SELECT facet.key, count(*) FROM artists, json_each(artists.facets_json) AS facet
      GROUP BY facet.key ORDER BY facet.key
    """).fetchall())


def _has_table(db: sqlite3.Connection, table: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      [table]).fetchone() is not None


def label_coverage(db: sqlite3.Connection) -> dict[str, dict[str, int]]:
    """Artists and albums, and how many of them have labels."""
    coverage = {}
    for table in ("artists", "albums"):
        total = labelled = 0
        if _has_table(db, table):
            total, labelled = db.execute(
                f"SELECT count(*), count(json_extract(facets_json, '$.labels')) FROM {table}"
            ).fetchone()
        coverage[table] = {"total": total, "with_labels": labelled}
    return coverage


def _sample(db: sqlite3.Connection, table: str, columns: str, count: int) -> list[tuple]:
    """Random rows; only the chosen ones are read, however large the table."""
    if not _has_table(db, table):
        return []
    return db.execute(f"""SELECT {columns} FROM {table} WHERE rowid IN
                            (SELECT rowid FROM {table} ORDER BY random() LIMIT ?)""",
                      [count]).fetchall()


def _track_path(key: str) -> str:
    # Library identifiers are free text; "?" or "#" must not cut the path short.
    return f"/v1/tracks/{quote(key, safe=':')}"


def draft_rows(db: sqlite3.Connection, count: int, person_mbids: list[str]) -> list[dict]:
    """Candidates for the reference set, spread over the strata.

    Expected values are left blank on purpose, so that whoever verifies them is
    not anchored on what the catalog already says.
    """
    share = math.ceil(count / len(STRATA))
    marks = ",".join("?" for _ in person_mbids) or "NULL"
    queries = {
        "person": (f"SELECT mbid, name FROM artists WHERE mbid IN ({marks}) ORDER BY random()",
                   person_mbids),
        "local": ("SELECT mbid, name FROM artists WHERE local_priority=1 ORDER BY random()", []),
        "homonym": ("""SELECT mbid, name FROM artists WHERE has_genres=1 AND mbid IN (
                         SELECT mbid FROM names WHERE kind='name' AND name_norm IN (
                           SELECT name_norm FROM names WHERE kind='name'
                           GROUP BY name_norm HAVING count(*) > 1))
                       ORDER BY rg_count DESC""", []),
        "popular": ("SELECT mbid, name FROM artists ORDER BY rg_count DESC, mbid", []),
        "long_tail": ("""SELECT mbid, name FROM artists WHERE has_genres=1 AND rg_count<=2
                         ORDER BY random()""", []),
    }
    chosen: dict[str, dict] = {}
    for stratum, (sql, parameters) in queries.items():
        taken = 0
        for mbid, name in db.execute(sql, parameters):
            if taken == share or len(chosen) == count:
                break
            if mbid not in chosen:
                chosen[mbid] = {"mbid": mbid, "name": name, "stratum": stratum,
                                "expected": {"country": None, "genres": []}, "verified": False}
                taken += 1
    return list(chosen.values())


def _timed(client: httpx.Client, path: str, params: dict | None = None) -> tuple[float, httpx.Response]:
    started = time.perf_counter()
    response = client.get(path, params=params)
    elapsed = (time.perf_counter() - started) * 1000
    if response.status_code not in (200, 404):
        response.raise_for_status()
    return elapsed, response


def _latency(client: httpx.Client, requests: list[tuple[str, dict | None]]) -> dict:
    times = [_timed(client, path, params)[0] for path, params in requests]
    if not times:
        return {"count": 0, "p50": None, "p95": None}
    return {"count": len(times), "p50": round(percentile(times, 50), 2),
            "p95": round(percentile(times, 95), 2)}


def _resolution(client: httpx.Client, paths: list[str]) -> dict[str, int]:
    resolved = [client.get(path).status_code == 200 for path in paths]
    return {"total": len(resolved), "resolved": sum(resolved)}


def evaluate(db: sqlite3.Connection, client: httpx.Client, local_mbids: list[str],
             gold: list[dict], sample: int, local_recordings: list[str]) -> dict:
    picked = db.execute("SELECT mbid, name FROM artists ORDER BY random() LIMIT ?",
                        [sample]).fetchall()
    albums = [(rg_mbid, artist_mbid, json.loads(profile)["album"])
              for rg_mbid, artist_mbid, profile
              in _sample(db, "albums", "rg_mbid, artist_mbid, profile_json", sample)]
    tracks = [recording or entity for entity, recording
              in _sample(db, "tracks", "entity_id, recording_mbid", sample)]
    wanted = {row["mbid"] for row in gold}
    profiles = {}
    for mbid in wanted:
        found = db.execute("SELECT profile_json FROM artists WHERE mbid=?", [mbid]).fetchone()
        if found:
            profiles[mbid] = json.loads(found[0])
    return {
        "health": client.get("/v1/health").json(),
        "artists_with_genres": db.execute(
            "SELECT count(*) FROM artists WHERE has_genres=1").fetchone()[0],
        "facet_coverage": facet_coverage(db),
        "label_coverage": label_coverage(db),
        "local_mbid_resolution": _resolution(
            client, [f"/v1/artists/{mbid}" for mbid in local_mbids]),
        "local_recording_resolution": _resolution(
            client, [_track_path(recording) for recording in local_recordings]),
        "latency_ms": {
            "id": _latency(client, [(f"/v1/artists/{mbid}", None) for mbid, _ in picked]),
            "name": _latency(client, [("/v1/artists", {"q": name[:200]})
                                      for _, name in picked if name.strip()]),
            "partial": _latency(client, [("/v1/artists", {"q": name.split()[0][:200]})
                                         for _, name in picked if len(name.split()) > 1]),
            "album_id": _latency(client, [(f"/v1/albums/{rg}", None) for rg, _, _ in albums]),
            "album_title": _latency(client, [
                ("/v1/albums", {"artist": artist, "q": title[:200]})
                for _, artist, title in albums if title.strip()]),
            "artist_albums": _latency(client, [
                (f"/v1/artists/{artist}/albums", None) for _, artist, _ in albums]),
            "track": _latency(client, [(_track_path(key), None) for key in tracks]),
        },
        "gold": score_gold(gold, profiles),
    }


def _library(dsn: str) -> tuple[list[str], list[str], list[str]]:
    """Distinct local artist MBIDs, those typed as persons, and local recording MBIDs."""
    with psycopg.connect(dsn) as pg, pg.cursor() as cur:
        cur.execute("""SELECT DISTINCT lower(btrim(mbid)), artist_type='Person'
                       FROM library_artists WHERE btrim(coalesce(mbid,''))<>''""")
        rows = cur.fetchall()
        cur.execute("""SELECT DISTINCT lower(btrim(musicbrainz_trackid)) FROM library_tracks
                       WHERE btrim(coalesce(musicbrainz_trackid,''))<>'' ORDER BY 1""")
        recordings = [recording for recording, in cur.fetchall()]
    return (sorted({mbid for mbid, _ in rows}),
            sorted({mbid for mbid, person in rows if person}), recordings)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path,
                        default=Path("data/processed/catalog/catalog.sqlite"))
    parser.add_argument("--url", default="http://127.0.0.1:8077")
    parser.add_argument("--dsn", default=os.environ.get("CRATE_DATABASE_URL", DEFAULT_DSN))
    parser.add_argument("--gold", type=Path, default=Path("eval/gold_artists.jsonl"))
    parser.add_argument("--sample", type=int, default=2000)
    parser.add_argument("--draft", type=int, help="write N unverified reference candidates")
    args = parser.parse_args()
    gold = []
    if args.gold.exists():
        gold = [json.loads(line) for line in args.gold.read_text(encoding="utf-8").splitlines()
                if line.strip()]
    local_mbids, persons, recordings = _library(args.dsn)
    db = sqlite3.connect(args.catalog.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if args.draft:
            if any(row["verified"] for row in gold):
                raise SystemExit(f"{args.gold} holds verified rows; not overwriting it")
            rows = draft_rows(db, args.draft, persons)
            args.gold.parent.mkdir(parents=True, exist_ok=True)
            args.gold.write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                encoding="utf-8")
            print(f"Wrote {len(rows)} unverified candidates to {args.gold}")
            return
        with httpx.Client(base_url=args.url, timeout=30) as client:
            report = evaluate(db, client, local_mbids, gold, args.sample, recordings)
    finally:
        db.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
