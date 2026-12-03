"""Local HTTP API over the published catalog.

Each request opens the catalog read-only, so a newly published version is
served without a restart. Unanswered lookups are appended to a miss log, on a
best effort basis: failing to write it never changes the answer.
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse

from src.merge.taxonomy import Taxonomy
from src.service.resolve import get_by_id, not_found, resolve

MAX_QUERY = 200
LOGGER = logging.getLogger(__name__)


def _meta(db: sqlite3.Connection) -> dict[str, str]:
    return dict(db.execute("SELECT key, value FROM meta").fetchall())


def create_app(catalog: Path, miss_log: Path) -> FastAPI:
    catalog, miss_log = Path(catalog), Path(miss_log)
    app = FastAPI(title="crate-brain")
    taxonomies: dict[str, Taxonomy] = {}

    @contextmanager
    def open_catalog() -> Iterator[sqlite3.Connection]:
        if not catalog.exists():
            raise HTTPException(503, "catalog not published")
        db = sqlite3.connect(catalog.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            yield db
        finally:
            db.close()

    def miss(kind: str, query: str) -> JSONResponse:
        line = json.dumps({"ts": datetime.now().astimezone().isoformat(), "kind": kind,
                           "q": query}, ensure_ascii=False)
        try:
            miss_log.parent.mkdir(parents=True, exist_ok=True)
            with miss_log.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError as error:
            LOGGER.warning("cannot write the miss log %s: %s", miss_log, error)
        return JSONResponse(not_found(), status_code=404)

    def checked(query: str) -> str:
        if not query.strip():
            raise HTTPException(422, "q must not be blank")
        return query

    @app.get("/v1/artists/{artist_id}")
    def artist_by_id(artist_id: str):
        with open_catalog() as db:
            body = get_by_id(db, artist_id)
        return body or miss("id", artist_id[:MAX_QUERY])

    @app.get("/v1/artists")
    def artist_by_name(q: str = Query(min_length=1, max_length=MAX_QUERY)):
        checked(q)
        with open_catalog() as db:
            body = resolve(db, q)
        return miss("name", q) if body["status"] == "not_found" else body

    @app.get("/v1/tags/normalize")
    def normalize_tag(q: str = Query(min_length=1, max_length=MAX_QUERY)):
        checked(q)
        with open_catalog() as db:
            version = _meta(db)["catalog_version"]
            taxonomy = taxonomies.get(version)
            if taxonomy is None:
                terms = [row[0] for row in db.execute("SELECT term FROM vocabulary ORDER BY rowid")]
                taxonomy = Taxonomy(terms)
                taxonomies.clear()
                taxonomies[version] = taxonomy
        return taxonomy.analyze(q).model_dump(mode="json")

    @app.get("/v1/health")
    def health():
        with open_catalog() as db:
            meta = _meta(db)
        return {"catalog_version": meta["catalog_version"], "artists": int(meta["artists"]),
                "with_genres": int(meta["with_genres"]),
                "missing_sources": json.loads(meta["missing_sources"])}

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path,
                        default=Path("data/processed/catalog/catalog.sqlite"))
    parser.add_argument("--miss-log", type=Path,
                        default=Path("data/processed/service/misses.jsonl"))
    parser.add_argument("--port", type=int, default=8077)
    args = parser.parse_args()
    uvicorn.run(create_app(args.catalog, args.miss_log), host="127.0.0.1", port=args.port,
                log_level="warning")


if __name__ == "__main__":
    main()
