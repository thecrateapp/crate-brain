"""Prometheus metrics of the service, served by a listener apart from the API.

The names, types and label values are a contract that Crate reads
(``METRIC_NAMES``). Labels are closed sets: a route is the FastAPI template or
``other``, never the requested path, so an identifier or a query never becomes a
series. The registry is private and has no process collectors, and ``_created``
series are off.

Nothing here may change an answer: ``guarded`` calls an observer and swallows its
failure, and a scrape that cannot read the catalog reports it unavailable.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Literal

from prometheus_client import (CollectorRegistry, Counter, Histogram,
                               disable_created_metrics)
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

LOGGER = logging.getLogger(__name__)

METRIC_NAMES = frozenset({
    "crate_brain_http_requests_total",
    "crate_brain_http_request_duration_seconds",
    "crate_brain_batch_items",
    "crate_brain_lookups_total",
    "crate_brain_batch_mismatches_total",
    "crate_brain_catalog_available",
    "crate_brain_catalog_info",
    "crate_brain_catalog_version_timestamp_seconds",
    "crate_brain_catalog_loaded_timestamp_seconds",
    "crate_brain_catalog_entities",
    "crate_brain_activation_state",
    "crate_brain_activation_timestamp_seconds",
    "crate_brain_miss_log_bytes",
    "crate_brain_miss_log_write_errors_total",
})
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
LOOKUP_KINDS = frozenset({"batch_artist", "batch_album", "name", "id", "album_id",
                          "album_title", "artist_albums", "track", "batch_track",
                          "track_title"})
BATCH_KINDS = ("artist", "album", "track")
MISMATCH_FIELDS = (("artist", "name"), ("album", "title"), ("album", "artist"),
                   ("track", "title"), ("track", "artist"))
ENTITIES = ("artists", "with_genres", "albums", "tracks")
STATES = frozenset({"active", "rejected", "rolled_back"})
OTHER_ROUTE = "other"
_DATED = re.compile(r"(\d{4}-\d{2}-\d{2})(?:-\d+)?")
BATCH_BUCKETS = (1, 2, 5, 10, 25, 50, 100, 200)

# Process-wide, and must come before any metric is created.
disable_created_metrics()


def guarded(observe: Callable[..., None], *arguments: Any) -> None:
    """Call an observer; whatever it raises must never reach the request."""
    try:
        observe(*arguments)
    except Exception as error:  # noqa: BLE001 - metrics are best effort by contract.
        LOGGER.warning("cannot record a metric: %s", error)


def status_class(status: int) -> str:
    return "5xx" if status >= 500 else "4xx" if status >= 400 else "2xx"


def _date_timestamp(version: str) -> float | None:
    """Midnight UTC of a dated version (``2026-12-03``, ``2026-12-03-2``), else ``None``."""
    found = _DATED.fullmatch(version)
    if not found:
        return None
    try:
        day = datetime.strptime(found.group(1), "%Y-%m-%d")
    except ValueError:
        return None
    return day.replace(tzinfo=timezone.utc).timestamp()


class _Catalog:
    """What the catalog says about itself, reread only when the served file changes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._key: tuple[int, int, int] | None = None
        self._meta: dict[str, str] = {}
        self.mtime = 0.0

    def read(self) -> dict[str, str] | None:
        try:
            stat = self.path.stat()
        except OSError:
            return None
        key = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        with self._lock:
            if key != self._key:
                try:
                    db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
                    try:
                        meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
                    finally:
                        db.close()
                    meta["catalog_version"]
                except (sqlite3.Error, OSError, KeyError) as error:
                    LOGGER.warning("cannot read the catalog metadata: %s", error)
                    return None
                self._key, self._meta, self.mtime = key, meta, stat.st_mtime
            return self._meta


class _Collector(Collector):
    """Gauges read at scrape time: the catalog, the last activation and the miss log."""

    def __init__(self, catalog: Path, miss_log: Path, status_file: Path | None) -> None:
        self._catalog = _Catalog(catalog)
        self._miss_log = miss_log
        self._status_file = status_file

    def _activation(self) -> tuple[str, float | None] | None:
        if self._status_file is None:
            return None
        try:
            status = json.loads(self._status_file.read_text(encoding="utf-8"))
            state = status["state"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if state not in STATES:
            return None
        try:
            at = datetime.fromisoformat(status["at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            at = None
        return state, at

    def _miss_log_bytes(self) -> int:
        try:
            return self._miss_log.stat().st_size
        except OSError:
            return 0

    def collect(self) -> Iterable[GaugeMetricFamily]:
        meta = self._catalog.read()
        available = GaugeMetricFamily("crate_brain_catalog_available",
                                      "1 if the published catalog can be read.")
        available.add_metric([], 1 if meta is not None else 0)
        info = GaugeMetricFamily("crate_brain_catalog_info", "The version being served.",
                                 labels=["version"])
        version_time = GaugeMetricFamily("crate_brain_catalog_version_timestamp_seconds",
                                         "Date of the served version, at 00:00 UTC.")
        loaded = GaugeMetricFamily("crate_brain_catalog_loaded_timestamp_seconds",
                                   "Modification time of the served catalog file.")
        entities = GaugeMetricFamily("crate_brain_catalog_entities",
                                     "Entities counted by the served catalog.", labels=["kind"])
        if meta is not None:
            version = meta["catalog_version"]
            info.add_metric([version], 1)
            stamp = _date_timestamp(version)
            if stamp is not None:
                version_time.add_metric([], stamp)
            loaded.add_metric([], self._catalog.mtime)
            for kind in ENTITIES:
                try:
                    entities.add_metric([kind], int(meta.get(kind, 0)))
                except ValueError:
                    continue
        state = GaugeMetricFamily("crate_brain_activation_state",
                                  "Outcome of the last activation.", labels=["state"])
        activated = GaugeMetricFamily("crate_brain_activation_timestamp_seconds",
                                      "When the last activation was reported.")
        last = self._activation()
        if last is not None:
            state.add_metric([last[0]], 1)
            if last[1] is not None:
                activated.add_metric([], last[1])
        size = GaugeMetricFamily("crate_brain_miss_log_bytes", "Size of the miss log.")
        size.add_metric([], self._miss_log_bytes())
        yield from (available, info, version_time, loaded, entities, state, activated, size)


class ServiceMetrics:
    def __init__(self, catalog: Path, miss_log: Path, status_file: Path | None = None) -> None:
        self.registry = CollectorRegistry(auto_describe=False)
        self._requests = Counter(
            "crate_brain_http_requests", "Requests answered.",
            ["route", "method", "status_class"], registry=self.registry)
        self._duration = Histogram(
            "crate_brain_http_request_duration_seconds", "Time to answer a request.",
            ["route"], registry=self.registry)
        self._items = Histogram(
            "crate_brain_batch_items", "Items in a batch request.", ["kind"],
            buckets=BATCH_BUCKETS, registry=self.registry)
        self._lookups = Counter(
            "crate_brain_lookups", "Lookups by what they found.", ["kind", "outcome"],
            registry=self.registry)
        self._mismatches = Counter(
            "crate_brain_batch_mismatches",
            "Batch items whose name or title disagrees with the catalog.",
            ["kind", "field"], registry=self.registry)
        self._miss_errors = Counter(
            "crate_brain_miss_log_write_errors", "Failed writes to the miss log.",
            registry=self.registry)
        # The label sets below are closed. Creating them now makes every series exist at
        # zero: a series born at its first increment is invisible to increase(), so the
        # first burst after a restart would read as nothing.
        for kind in LOOKUP_KINDS:
            for outcome in ("found", "not_found"):
                self._lookups.labels(kind, outcome)
        for kind, field in MISMATCH_FIELDS:
            self._mismatches.labels(kind, field)
        for kind in BATCH_KINDS:
            self._items.labels(kind)
        self.registry.register(_Collector(Path(catalog), Path(miss_log),
                                          None if status_file is None else Path(status_file)))

    def observe_request(self, route: str, method: str, status: int, seconds: float) -> None:
        method = method if method in METHODS else "OTHER"
        self._requests.labels(route, method, status_class(status)).inc()
        self._duration.labels(route).observe(seconds)

    def observe_lookup(self, kind: str, found: bool) -> None:
        if kind in LOOKUP_KINDS:
            self._lookups.labels(kind, "found" if found else "not_found").inc()

    def observe_batch(self, kind: Literal["artist", "album", "track"], body: dict) -> None:
        results = body["results"]
        self._items.labels(kind).observe(len(results))
        for result in results:
            self.observe_lookup(f"batch_{kind}", result["status"] == "found")
        fields = (("name", "name_match"),) if kind == "artist" else (
            ("title", "title_match"), ("artist", "artist_match"))
        for field, key in fields:
            wrong = sum(1 for result in results if result.get(key) is False)
            if wrong:
                self._mismatches.labels(kind, field).inc(wrong)

    def observe_miss_log_error(self) -> None:
        self._miss_errors.inc()


class RouteMetricsMiddleware:
    """Pure ASGI, so a request costs one clock read and one counter, not a task."""

    def __init__(self, app: Any, metrics: ServiceMetrics) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = 500

        async def capture(message: dict) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            # The router sets ``route`` on the shared scope when a path matches.
            route = getattr(scope.get("route"), "path", None) or OTHER_ROUTE
            guarded(self.metrics.observe_request, route, scope["method"], status,
                    time.perf_counter() - started)
