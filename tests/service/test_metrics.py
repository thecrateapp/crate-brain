"""Prometheus metrics of the service: a separate listener, a closed set of labels."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from prometheus_client import generate_latest

from src.service import app as service
from src.service.app import create_app, parser
from src.service.metrics import LOOKUP_KINDS, METRIC_NAMES, ServiceMetrics
from tests.service.test_api import MBID, miss_log, out  # noqa: F401  (fixtures)

PREFIX = "crate_brain_"


def make_catalog(path: Path, version: str, **meta: int) -> Path:
    """A catalog with only the ``meta`` table: all the collector reads."""
    values = {"artists": 10, "with_genres": 7, "albums": 5, "tracks": 3, **meta}
    temporary = path.with_name(path.name + ".tmp")
    temporary.unlink(missing_ok=True)
    db = sqlite3.connect(temporary)
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    db.executemany("INSERT INTO meta VALUES (?,?)",
                   [("catalog_version", version), ("missing_sources", "[]"),
                    *((key, str(value)) for key, value in values.items())])
    db.commit()
    db.close()
    os.replace(temporary, path)
    return path


def value(metrics: ServiceMetrics, name: str, **labels: str) -> float | None:
    return metrics.registry.get_sample_value(name, labels)


def family_names(metrics: ServiceMetrics) -> set[str]:
    """Metric names as the contract writes them: counters keep their ``_total``."""
    return {family.name + ("_total" if family.type == "counter" else "")
            for family in metrics.registry.collect()}


def test_closed_label_sets_exist_at_zero_before_the_first_lookup(tmp_path):
    # A series born at its first increment makes increase() read 0 for the first burst
    # after a restart, so every closed combination has to exist from the start.
    metrics = ServiceMetrics(tmp_path / "none.sqlite", tmp_path / "misses.jsonl")
    for kind in LOOKUP_KINDS:
        for outcome in ("found", "not_found"):
            assert value(metrics, "crate_brain_lookups_total",
                         kind=kind, outcome=outcome) == 0.0
    for kind, field in (("artist", "name"), ("album", "title"), ("album", "artist"),
                        ("track", "title"), ("track", "artist")):
        assert value(metrics, "crate_brain_batch_mismatches_total",
                     kind=kind, field=field) == 0.0
    for kind in ("artist", "album", "track"):
        assert value(metrics, "crate_brain_batch_items_count", kind=kind) == 0.0


@pytest.fixture
def served(out, miss_log):  # noqa: F811
    metrics = ServiceMetrics(out / "catalog.sqlite", miss_log)
    return TestClient(create_app(out / "catalog.sqlite", miss_log, metrics)), metrics


def run_main(monkeypatch, tmp_path, *extra: str) -> list[tuple]:
    started: list[tuple] = []
    monkeypatch.setattr(service.uvicorn, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(service, "start_http_server",
                        lambda *args, **kwargs: started.append((args, kwargs)))
    monkeypatch.setattr(sys, "argv", ["service", "--catalog", str(tmp_path / "c.sqlite"),
                                      "--miss-log", str(tmp_path / "m.jsonl"), *extra])
    service.main()
    return started


def test_metrics_listener_is_off_by_default(monkeypatch, tmp_path):
    assert parser().parse_args([]).metrics_port == 0
    assert parser().parse_args([]).metrics_host == "127.0.0.1"
    assert run_main(monkeypatch, tmp_path) == []


def test_the_listener_starts_on_the_requested_port(monkeypatch, tmp_path):
    (args, kwargs), = run_main(monkeypatch, tmp_path, "--metrics-port", "9108",
                               "--metrics-host", "0.0.0.0")
    assert args == (9108,) and kwargs["addr"] == "0.0.0.0" and "registry" in kwargs


def test_routes_are_labelled_by_template_not_by_path(served):
    client, metrics = served
    assert client.get(f"/v1/artists/{MBID}").status_code == 200
    assert value(metrics, "crate_brain_http_requests_total", route="/v1/artists/{artist_id}",
                 method="GET", status_class="2xx") == 1
    assert MBID not in generate_latest(metrics.registry).decode()


def test_unknown_paths_collapse_to_other(served):
    client, metrics = served
    for number in range(3):
        assert client.get(f"/nothing/here/{number}").status_code == 404
    assert value(metrics, "crate_brain_http_requests_total", route="other", method="GET",
                 status_class="4xx") == 3
    assert "/nothing" not in generate_latest(metrics.registry).decode()


def test_request_duration_is_observed_per_route(served):
    client, metrics = served
    client.get("/v1/health")
    assert value(metrics, "crate_brain_http_request_duration_seconds_count",
                 route="/v1/health") == 1


def test_batch_counts_found_not_found_and_mismatches(served):
    client, metrics = served
    body = {"items": [{"id": MBID, "name": "Nirvana"}, {"id": MBID, "name": "Someone else"},
                      {"id": "00000000-0000-4000-8000-000000000000", "name": "Ghost"}]}
    assert client.post("/v1/artists/batch", json=body).status_code == 200
    assert value(metrics, "crate_brain_lookups_total", kind="batch_artist",
                 outcome="found") == 2
    assert value(metrics, "crate_brain_lookups_total", kind="batch_artist",
                 outcome="not_found") == 1
    assert value(metrics, "crate_brain_batch_mismatches_total", kind="artist",
                 field="name") == 1
    assert value(metrics, "crate_brain_batch_items_sum", kind="artist") == 3
    assert value(metrics, "crate_brain_batch_items_count", kind="artist") == 1


def test_single_lookups_count_found_and_not_found(served):
    client, metrics = served
    client.get(f"/v1/artists/{MBID}")
    client.get("/v1/artists/not-an-mbid")
    assert value(metrics, "crate_brain_lookups_total", kind="id", outcome="found") == 1
    assert value(metrics, "crate_brain_lookups_total", kind="id", outcome="not_found") == 1


def test_catalog_gauges_follow_the_published_version(tmp_path):
    catalog = make_catalog(tmp_path / "catalog.sqlite", "2026-12-01", artists=10)
    metrics = ServiceMetrics(catalog, tmp_path / "misses.jsonl")
    assert value(metrics, "crate_brain_catalog_available") == 1
    assert value(metrics, "crate_brain_catalog_info", version="2026-12-01") == 1
    assert value(metrics, "crate_brain_catalog_entities", kind="artists") == 10
    assert value(metrics, "crate_brain_catalog_loaded_timestamp_seconds") == pytest.approx(
        catalog.stat().st_mtime)
    make_catalog(catalog, "2026-12-02", artists=99)
    os.utime(catalog, (1_900_000_000, 1_900_000_000))
    assert value(metrics, "crate_brain_catalog_info", version="2026-12-02") == 1
    # The old version no longer reports: one series, never a history of them.
    assert value(metrics, "crate_brain_catalog_info", version="2026-12-01") is None
    assert value(metrics, "crate_brain_catalog_entities", kind="artists") == 99
    assert value(metrics, "crate_brain_catalog_loaded_timestamp_seconds") == 1_900_000_000


@pytest.mark.parametrize("version", ["2026-12-03", "2026-12-03-2"])
def test_version_date_becomes_a_timestamp(tmp_path, version):
    metrics = ServiceMetrics(make_catalog(tmp_path / "catalog.sqlite", version),
                             tmp_path / "misses.jsonl")
    expected = datetime(2026, 12, 3, tzinfo=timezone.utc).timestamp()
    assert value(metrics, "crate_brain_catalog_version_timestamp_seconds") == expected


def test_a_version_without_a_date_has_no_timestamp(tmp_path):
    metrics = ServiceMetrics(make_catalog(tmp_path / "catalog.sqlite", "first"),
                             tmp_path / "misses.jsonl")
    assert value(metrics, "crate_brain_catalog_available") == 1
    assert value(metrics, "crate_brain_catalog_version_timestamp_seconds") is None


def test_without_catalog_metrics_report_unavailable_and_still_render(tmp_path):
    metrics = ServiceMetrics(tmp_path / "none.sqlite", tmp_path / "misses.jsonl")
    assert value(metrics, "crate_brain_catalog_available") == 0
    assert value(metrics, "crate_brain_catalog_loaded_timestamp_seconds") is None
    assert b"crate_brain_catalog_available 0.0" in generate_latest(metrics.registry)


def test_an_unreadable_catalog_reports_unavailable(tmp_path):
    broken = tmp_path / "catalog.sqlite"
    broken.write_text("not a database")
    metrics = ServiceMetrics(broken, tmp_path / "misses.jsonl")
    assert value(metrics, "crate_brain_catalog_available") == 0
    assert generate_latest(metrics.registry)


def test_activation_status_is_exported(tmp_path):
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"version": "2026-12-03", "state": "rolled_back",
                                  "detail": "unhealthy", "at": "2026-12-03T10:00:00+00:00"}))
    metrics = ServiceMetrics(tmp_path / "none.sqlite", tmp_path / "m.jsonl", status)
    assert value(metrics, "crate_brain_activation_state", state="rolled_back") == 1
    assert value(metrics, "crate_brain_activation_state", state="active") is None
    assert value(metrics, "crate_brain_activation_timestamp_seconds") == datetime(
        2026, 12, 3, 10, tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize("content", [None, "{", json.dumps({"state": "bogus", "at": "x"})])
def test_a_missing_or_garbled_status_file_reports_nothing(tmp_path, content):
    status = tmp_path / "status.json"
    if content is not None:
        status.write_text(content)
    metrics = ServiceMetrics(tmp_path / "none.sqlite", tmp_path / "m.jsonl", status)
    assert value(metrics, "crate_brain_activation_timestamp_seconds") is None
    assert value(metrics, "crate_brain_activation_state", state="bogus") is None
    assert generate_latest(metrics.registry)


def test_miss_log_size_is_exported(tmp_path):
    log = tmp_path / "misses.jsonl"
    metrics = ServiceMetrics(tmp_path / "none.sqlite", log)
    assert value(metrics, "crate_brain_miss_log_bytes") == 0
    log.write_text("x" * 123)
    assert value(metrics, "crate_brain_miss_log_bytes") == 123


def test_exposed_names_are_the_contract(tmp_path):
    metrics = ServiceMetrics(tmp_path / "none.sqlite", tmp_path / "m.jsonl")
    assert family_names(metrics) == METRIC_NAMES
    assert all(name.startswith(PREFIX) for name in METRIC_NAMES)
    # No ``_created`` series and no process collectors in the private registry.
    assert not re.search(rb"_created|process_|python_gc", generate_latest(metrics.registry))


def test_label_values_stay_closed(served):
    client, metrics = served
    client.get("/v1/artists", params={"q": "Nobody"})
    client.request("PROPFIND", "/v1/health")
    exposition = generate_latest(metrics.registry).decode()
    assert 'method="OTHER"' in exposition and "PROPFIND" not in exposition
    assert "Nobody" not in exposition


def test_metrics_never_change_an_answer(out, miss_log, monkeypatch):  # noqa: F811
    metrics = ServiceMetrics(out / "catalog.sqlite", miss_log)

    def fail(*args, **kwargs):
        raise RuntimeError("collector is broken")

    for name in ("observe_request", "observe_batch", "observe_lookup",
                 "observe_miss_log_error"):
        monkeypatch.setattr(metrics, name, fail)
    client = TestClient(create_app(out / "catalog.sqlite", miss_log, metrics))
    assert client.get(f"/v1/artists/{MBID}").status_code == 200
    assert client.get("/v1/artists/not-an-mbid").status_code == 404
    body = {"items": [{"id": MBID, "name": "Nirvana"}]}
    assert client.post("/v1/artists/batch", json=body).json()["results"][0]["status"] == "found"


def test_a_locked_database_reports_unavailable_instead_of_failing(out, miss_log, monkeypatch):  # noqa: F811
    metrics = ServiceMetrics(out / "catalog.sqlite", miss_log)

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sqlite3, "connect", locked)
    assert value(metrics, "crate_brain_catalog_available") == 0
