"""Local HTTP API over the published catalog.

Each request opens the catalog read-only, so a newly published version is
served without a restart. Unanswered lookups are appended to a miss log, on a
best effort basis: failing to write it never changes the answer.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from prometheus_client import start_http_server

from src.merge.featured_labels import FeaturedLabel, from_record
from src.merge.taxonomy import Taxonomy
from src.service import batch, browse
from src.service.browse import MAX_OFFSET, MAX_PAGE, MAX_QUERY
from src.service.metrics import RouteMetricsMiddleware, ServiceMetrics, guarded
from src.service.resolve import (_has_table, artist_albums, find_album, find_track, get_album,
                                 get_by_id, get_track, not_found, resolve)

LOGGER = logging.getLogger(__name__)
# The log is rotated once, to ``<name>.1``, when it is over this size.
MISS_LOG_MAX_BYTES = 64 * 1024 * 1024


def _meta(db: sqlite3.Connection) -> dict[str, str]:
    return dict(db.execute("SELECT key, value FROM meta").fetchall())


def _featured_labels(db: sqlite3.Connection) -> list[FeaturedLabel]:
    """The registry the catalog was built with; one built before it names no label."""
    if not _has_table(db, "featured_labels"):
        return []
    rows = db.execute("SELECT name, aliases_json, mbids_json, discogs_ids_json, tag_match, "
                      "takes_genre FROM featured_labels ORDER BY slug")
    return [from_record({"facet": name, "aliases": json.loads(aliases),
                         "mbids": json.loads(mbids), "discogs_ids": json.loads(discogs_ids),
                         "tag_match": tag_match, "takes_genre": bool(takes_genre),
                         "reviewed": True})
            for name, aliases, mbids, discogs_ids, tag_match, takes_genre in rows]


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def create_app(catalog: Path, miss_log: Path, metrics: ServiceMetrics | None = None,
               miss_log_max_bytes: int = MISS_LOG_MAX_BYTES) -> FastAPI:
    """``miss_log_max_bytes`` of 0 lets the miss log grow without bound."""
    catalog, miss_log = Path(catalog), Path(miss_log)
    metrics = metrics or ServiceMetrics(catalog, miss_log)
    app = FastAPI(title="crate-brain")
    app.add_middleware(RouteMetricsMiddleware, metrics=metrics)
    taxonomies: dict[str, Taxonomy] = {}
    miss_log_lock = threading.Lock()

    def seen(kind: str, found: bool) -> None:
        guarded(metrics.observe_lookup, kind, found)

    @contextmanager
    def open_catalog() -> Iterator[sqlite3.Connection]:
        if not catalog.exists():
            raise HTTPException(503, "catalog not published")
        db = sqlite3.connect(catalog.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            yield db
        finally:
            db.close()

    def record(entries: list[dict]) -> None:
        stamp = datetime.now().astimezone().isoformat()
        lines = "".join(json.dumps({"ts": stamp, **entry}, ensure_ascii=False) + "\n"
                        for entry in entries)
        try:
            # One writer at a time: two threads must not both rotate the same full log.
            with miss_log_lock:
                miss_log.parent.mkdir(parents=True, exist_ok=True)
                if miss_log_max_bytes and _size(miss_log) > miss_log_max_bytes:
                    os.replace(miss_log, miss_log.with_name(miss_log.name + ".1"))
                with miss_log.open("a", encoding="utf-8") as handle:
                    handle.write(lines)
        except OSError as error:
            LOGGER.warning("cannot write the miss log %s: %s", miss_log, error)
            guarded(metrics.observe_miss_log_error)

    def miss(kind: str, query: str, **context: str) -> JSONResponse:
        record([{"kind": kind, "q": query, **context}])
        return JSONResponse(not_found(), status_code=404)

    def answered(kind: str, body: dict, queries: list[str] | None = None) -> JSONResponse:
        """A batch answer; what the catalog lacks goes to the miss log.

        ``queries`` names each item for the log when its result has no id of its own.
        """
        queries = queries or [result["id"] for result in body["results"]]
        missing = [{"kind": kind, "q": query} for query, result in zip(queries, body["results"])
                   if result["status"] == "not_found"]
        if missing:
            record(missing)
        # Already plain JSON, and large: answering directly skips re-encoding it.
        return JSONResponse(body)

    app.include_router(browse.router(open_catalog, miss))

    @app.post("/v1/artists/batch")
    def artist_batch(request: batch.ArtistBatch):
        with open_catalog() as db:
            body = batch.artists(db, request.items)
        guarded(metrics.observe_batch, "artist", body)
        return answered("batch_artist", body)

    @app.post("/v1/albums/batch")
    def album_batch(request: batch.AlbumBatch):
        with open_catalog() as db:
            body = batch.albums(db, request.items)
        guarded(metrics.observe_batch, "album", body)
        return answered("batch_album", body)

    @app.post("/v1/tracks/batch")
    def track_batch(request: batch.TrackBatch):
        with open_catalog() as db:
            body = batch.tracks(db, request.items)
        guarded(metrics.observe_batch, "track", body)
        return answered("batch_track", body, [
            (item.id or f"{item.artist} / {item.title}")[:MAX_QUERY] for item in request.items])

    def checked(query: str, name: str = "q") -> str:
        if not query.strip():
            raise HTTPException(422, f"{name} must not be blank")
        return query

    @app.get("/v1/artists/{artist_id}")
    def artist_by_id(artist_id: str):
        with open_catalog() as db:
            body = get_by_id(db, artist_id)
        seen("id", bool(body))
        return body or miss("id", artist_id[:MAX_QUERY])

    @app.get("/v1/artists")
    def artist_by_name(q: str = Query(min_length=1, max_length=MAX_QUERY)):
        checked(q)
        with open_catalog() as db:
            body = resolve(db, q)
        seen("name", body["status"] != "not_found")
        return miss("name", q) if body["status"] == "not_found" else body

    @app.get("/v1/artists/{artist_id}/albums")
    def albums_of_artist(artist_id: str, limit: int = Query(100, ge=1, le=MAX_PAGE),
                         offset: int = Query(0, ge=0, le=MAX_OFFSET)):
        with open_catalog() as db:
            body = artist_albums(db, artist_id, limit, offset)
        seen("artist_albums", bool(body))
        # A page is large and already plain JSON: answering directly skips re-encoding it.
        return JSONResponse(body) if body else miss("artist_albums", artist_id[:MAX_QUERY])

    @app.get("/v1/albums/{rg_mbid}")
    def album_by_id(rg_mbid: str):
        with open_catalog() as db:
            body = get_album(db, rg_mbid)
        seen("album_id", bool(body))
        return body or miss("album_id", rg_mbid[:MAX_QUERY])

    @app.get("/v1/albums")
    def album_by_title(artist: str = Query(min_length=1, max_length=MAX_QUERY),
                       q: str = Query(min_length=1, max_length=MAX_QUERY)):
        checked(artist, "artist")
        checked(q)
        with open_catalog() as db:
            body = find_album(db, artist, q)
        seen("album_title", body["status"] != "not_found")
        return miss("album_title", q, artist=artist) if body["status"] == "not_found" else body

    @app.get("/v1/tracks")
    def track_by_title(artist: str = Query(min_length=1, max_length=MAX_QUERY),
                       q: str = Query(min_length=1, max_length=MAX_QUERY)):
        checked(artist, "artist")
        checked(q)
        with open_catalog() as db:
            body = find_track(db, artist, q)
        seen("track_title", body["status"] != "not_found")
        return miss("track_title", q, artist=artist) if body["status"] == "not_found" else body

    @app.get("/v1/tracks/{track_key}")
    def track_by_key(track_key: str):
        with open_catalog() as db:
            body = get_track(db, track_key)
        seen("track", bool(body))
        return body or miss("track", track_key[:MAX_QUERY])

    @app.get("/v1/tags/normalize")
    def normalize_tag(q: str = Query(min_length=1, max_length=MAX_QUERY)):
        checked(q)
        with open_catalog() as db:
            version = _meta(db)["catalog_version"]
            taxonomy = taxonomies.get(version)
            if taxonomy is None:
                terms = [row[0] for row in db.execute("SELECT term FROM vocabulary ORDER BY rowid")]
                taxonomy = Taxonomy(terms, labels=_featured_labels(db))
                taxonomies.clear()
                taxonomies[version] = taxonomy
        return taxonomy.analyze(q).model_dump(mode="json")

    @app.get("/v1/health")
    def health():
        with open_catalog() as db:
            meta = _meta(db)
        return {"catalog_version": meta["catalog_version"], "artists": int(meta["artists"]),
                "with_genres": int(meta["with_genres"]),
                # Catalogs published before albums and tracks do not count them.
                "albums": int(meta.get("albums", 0)), "tracks": int(meta.get("tracks", 0)),
                "recordings": int(meta.get("recordings", 0)),
                "missing_sources": json.loads(meta["missing_sources"])}

    return app


def parser() -> argparse.ArgumentParser:
    arguments = argparse.ArgumentParser(description=__doc__)
    arguments.add_argument("--catalog", type=Path,
                           default=Path("data/processed/catalog/catalog.sqlite"))
    arguments.add_argument("--miss-log", type=Path,
                           default=Path("data/processed/service/misses.jsonl"))
    arguments.add_argument("--miss-log-max-bytes", type=int, default=MISS_LOG_MAX_BYTES,
                           help="rotate the miss log to <name>.1 beyond this size; 0 = never")
    # The API has no authentication: listen beyond loopback only on a private network.
    arguments.add_argument("--host", default="127.0.0.1")
    arguments.add_argument("--port", type=int, default=8077)
    # Metrics have their own listener, off unless a port is given; also unauthenticated.
    arguments.add_argument("--metrics-host", default="127.0.0.1")
    arguments.add_argument("--metrics-port", type=int, default=0,
                           help="serve Prometheus metrics on this port; 0 turns them off")
    arguments.add_argument("--status-file", type=Path, default=None,
                           help="status/status.json of the activator, exported as metrics")
    return arguments


def main() -> None:
    args = parser().parse_args()
    metrics = ServiceMetrics(args.catalog, args.miss_log, args.status_file)
    if args.metrics_port > 0:
        start_http_server(args.metrics_port, addr=args.metrics_host, registry=metrics.registry)
    app = create_app(args.catalog, args.miss_log, metrics, args.miss_log_max_bytes)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
