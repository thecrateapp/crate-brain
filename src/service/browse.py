"""Browsing featured labels and scenes: what exists beyond the caller's collection.

Albums and artists run to millions, so every page starts from the label's or the
scene's own rows. A catalog published before the featured labels has neither
labels nor scenes.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Callable, ContextManager, Literal

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from src.common.album_order import ALBUM_ORDER
from src.common.names import normalize_name
from src.merge.facet_values import RANK
from src.service import facets
from src.service.db import _key, _marks, _rows
from src.service.resolve import ALBUM_COLUMNS, _albums, _version

MAX_QUERY = 200
MAX_PAGE = 500
# Far beyond any discography, and well within what SQLite accepts.
MAX_OFFSET = 10_000_000
Role = Literal["original", "reissue", "undated"]
Confidence = Literal["low", "medium", "high"]
LABEL_COLUMNS = ("slug, name, aliases_json, mbids_json, discogs_ids_json, albums_original, "
                 "albums_reissue, albums_undated, artists")
SCENE_COLUMNS = "slug, name, first_year, last_year, artists"
# The year an album was first released, within the years of a scene.
IN_YEARS = ("CAST(substr(first_date, 1, 4) AS INTEGER) >= ? "
            "AND (? IS NULL OR CAST(substr(first_date, 1, 4) AS INTEGER) <= ?)")


def _find(db: sqlite3.Connection, table: str, columns: str, slug: str) -> sqlite3.Row | None:
    if not facets.available(db):
        return None
    rows = _rows(db, f"SELECT {columns} FROM {table} WHERE slug=?", [_key(slug)])
    return rows[0] if rows else None


def _listed(db: sqlite3.Connection, table: str, columns: str) -> list[sqlite3.Row]:
    if not facets.available(db):
        return []
    return _rows(db, f"SELECT {columns} FROM {table} ORDER BY name, slug", [])


def _matches(query: str, names: list[str]) -> bool:
    wanted = normalize_name(query)
    return any(wanted in normalize_name(name) for name in names)


def _label_summary(row: sqlite3.Row) -> dict:
    return {"slug": row["slug"], "name": row["name"], "aliases": json.loads(row["aliases_json"]),
            "albums": {role: row[f"albums_{role}"] for role in ("original", "reissue", "undated")},
            "artists": row["artists"]}


def labels(db: sqlite3.Connection, query: str) -> dict:
    found = [_label_summary(row) for row in _listed(db, "featured_labels", LABEL_COLUMNS)]
    return {"catalog_version": _version(db),
            "labels": [label for label in found
                       if _matches(query, [label["name"], *label["aliases"]])]}


def label(db: sqlite3.Connection, slug: str) -> dict | None:
    row = _find(db, "featured_labels", LABEL_COLUMNS, slug)
    if row is None:
        return None
    return {"catalog_version": _version(db),
            "label": {**_label_summary(row), "mbids": json.loads(row["mbids_json"]),
                      "discogs_ids": json.loads(row["discogs_ids_json"])}}


def _page(db: sqlite3.Connection, limit: int, offset: int, total: int, key: str,
          items: list) -> dict:
    return {"catalog_version": _version(db), "total": total, "limit": limit, "offset": offset,
            key: items}


def _album_page(db: sqlite3.Connection, condition: str, parameters: list, limit: int,
                offset: int) -> dict:
    """One page of the albums that meet ``condition``, by first date."""
    total = db.execute(f"SELECT count(*) FROM albums WHERE {condition}", parameters).fetchone()[0]
    rows = _rows(db, f"""
      SELECT {ALBUM_COLUMNS} FROM albums WHERE {condition}
      ORDER BY {ALBUM_ORDER} LIMIT ? OFFSET ?
    """, [*parameters, limit, offset])
    return _page(db, limit, offset, total, "albums", _albums(db, rows, _version(db)))


def _confident(minimum: str) -> tuple[str, list[str]]:
    """The condition on a relation's confidence, and its parameters; none for the lowest."""
    wanted = [name for name, rank in RANK.items() if rank >= RANK[minimum]]
    if len(wanted) == len(RANK):
        return "", []
    return f" AND confidence IN ({_marks(wanted)})", wanted


def label_albums(db: sqlite3.Connection, slug: str, roles: list[str], limit: int,
                 offset: int, minimum: str = "low") -> dict | None:
    row = _find(db, "featured_labels", "slug", slug)
    if row is None:
        return None
    confident, wanted = _confident(minimum)
    # A subquery rather than a join, in which ``rg_mbid`` would be ambiguous.
    condition = ("rg_mbid IN (SELECT rg_mbid FROM album_labels "
                 f"WHERE slug=? AND role IN ({_marks(roles)}){confident})")
    return _album_page(db, condition, [row["slug"], *roles, *wanted], limit, offset)


def _artist_entry(row: sqlite3.Row, albums: int) -> dict:
    return {"id": row["mbid"], "name": row["name"], "country": row["country"], "albums": albums}


def label_artists(db: sqlite3.Connection, slug: str, limit: int, offset: int,
                  minimum: str = "low") -> dict | None:
    """The artists with original discs on a label, the one with most first.

    Only discs of at least ``minimum`` confidence count, and each artist has the best
    confidence among them.
    """
    row = _find(db, "featured_labels", "slug, artists", slug)
    if row is None:
        return None
    confident, wanted = _confident(minimum)
    originals = f"FROM album_labels WHERE slug=? AND role='original'{confident}"
    parameters = [row["slug"], *wanted]
    total = row["artists"] if not wanted else db.execute(
        f"SELECT count(DISTINCT artist_mbid) {originals}", parameters).fetchone()[0]
    rank = " ".join(f"WHEN '{name}' THEN {value}" for name, value in RANK.items())
    # CROSS JOIN: the label's rows lead, never the millions of artists.
    rows = _rows(db, f"""
      SELECT a.mbid, a.name, a.country, n.albums, n.best
      FROM (SELECT artist_mbid, count(*) AS albums, max(CASE confidence {rank} END) AS best
            {originals} GROUP BY artist_mbid) n
      CROSS JOIN artists a ON a.mbid = n.artist_mbid
      ORDER BY n.albums DESC, a.mbid LIMIT ? OFFSET ?
    """, [*parameters, limit, offset])
    names = {value: name for name, value in RANK.items()}
    return _page(db, limit, offset, total, "artists",
                 [{**_artist_entry(found, found["albums"]), "confidence": names[found["best"]]}
                  for found in rows])


def _scene_summary(row: sqlite3.Row) -> dict:
    return {name: row[name] for name in SCENE_COLUMNS.split(", ")}


def scenes(db: sqlite3.Connection, query: str) -> dict:
    return {"catalog_version": _version(db),
            "scenes": [_scene_summary(row) for row in _listed(db, "scenes", SCENE_COLUMNS)
                       if _matches(query, [row["name"]])]}


def scene(db: sqlite3.Connection, slug: str) -> dict | None:
    row = _find(db, "scenes", SCENE_COLUMNS, slug)
    return None if row is None else {"catalog_version": _version(db),
                                     "scene": _scene_summary(row)}


def _years(row: sqlite3.Row) -> list:
    return [row["first_year"], row["last_year"], row["last_year"]]


def scene_albums(db: sqlite3.Connection, slug: str, limit: int, offset: int) -> dict | None:
    """The albums its artists first released within its years; none without years."""
    row = _find(db, "scenes", SCENE_COLUMNS, slug)
    if row is None:
        return None
    if row["first_year"] is None:
        return _page(db, limit, offset, 0, "albums", [])
    condition = f"artist_mbid IN (SELECT mbid FROM scene_artists WHERE slug=?) AND {IN_YEARS}"
    return _album_page(db, condition, [row["slug"], *_years(row)], limit, offset)


def scene_artist_page(db: sqlite3.Connection, slug: str, limit: int,
                      offset: int) -> dict | None:
    """The scene's artists, the most prolific first, each with its albums of the scene."""
    row = _find(db, "scenes", SCENE_COLUMNS, slug)
    if row is None:
        return None
    rows = _rows(db, """
      SELECT a.mbid, a.name, a.country FROM scene_artists s
      CROSS JOIN artists a ON a.mbid = s.mbid
      WHERE s.slug=? ORDER BY a.rg_count DESC, a.mbid LIMIT ? OFFSET ?
    """, [row["slug"], limit, offset])
    counts: dict[str, int] = {}
    if row["first_year"] is not None and rows:
        mbids = [found["mbid"] for found in rows]
        counts = {found["artist_mbid"]: found["albums"] for found in _rows(db, f"""
          SELECT artist_mbid, count(*) AS albums FROM albums
          WHERE artist_mbid IN ({_marks(mbids)}) AND {IN_YEARS} GROUP BY artist_mbid
        """, [*mbids, *_years(row)])}
    return _page(db, limit, offset, row["artists"], "artists",
                 [_artist_entry(found, counts.get(found["mbid"], 0)) for found in rows])


def router(open_catalog: Callable[[], ContextManager[sqlite3.Connection]],
           miss: Callable[..., JSONResponse]) -> APIRouter:
    routes = APIRouter()

    def answer(kind: str, slug: str, lookup: Callable[..., dict | None], *arguments: object):
        with open_catalog() as db:
            body = lookup(db, slug, *arguments)
        # Plain JSON, and a page is large: answering directly skips re-encoding it.
        return JSONResponse(body) if body else miss(kind, slug[:MAX_QUERY])

    def listing(lookup: Callable[[sqlite3.Connection, str], dict], query: str):
        with open_catalog() as db:
            return JSONResponse(lookup(db, query))

    query = Query("", max_length=MAX_QUERY)
    limit = Query(100, ge=1, le=MAX_PAGE)
    offset = Query(0, ge=0, le=MAX_OFFSET)

    @routes.get("/v1/labels")
    def label_list(q: str = query):
        return listing(labels, q)

    @routes.get("/v1/labels/{slug}")
    def label_detail(slug: str):
        return answer("label", slug, label)

    @routes.get("/v1/labels/{slug}/albums")
    def albums_of_label(slug: str, role: list[Role] = Query(["original"]),
                        limit: int = limit, offset: int = offset,
                        min_confidence: Confidence = "low"):
        return answer("label", slug, label_albums, list(dict.fromkeys(role)), limit, offset,
                      min_confidence)

    @routes.get("/v1/labels/{slug}/artists")
    def artists_of_label(slug: str, limit: int = limit, offset: int = offset,
                         min_confidence: Confidence = "low"):
        return answer("label", slug, label_artists, limit, offset, min_confidence)

    @routes.get("/v1/scenes")
    def scene_list(q: str = query):
        return listing(scenes, q)

    @routes.get("/v1/scenes/{slug}")
    def scene_detail(slug: str):
        return answer("scene", slug, scene)

    @routes.get("/v1/scenes/{slug}/albums")
    def albums_of_scene(slug: str, limit: int = limit, offset: int = offset):
        return answer("scene", slug, scene_albums, limit, offset)

    @routes.get("/v1/scenes/{slug}/artists")
    def artists_of_scene(slug: str, limit: int = limit, offset: int = offset):
        return answer("scene", slug, scene_artist_page, limit, offset)

    return routes
