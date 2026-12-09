"""A catalogue that loses facet coverage is not published."""
from __future__ import annotations

import json
import shutil
import sqlite3
import sys

import pytest

from src.catalog import build as catalog_build
from src.catalog import coverage
from src.catalog.build import CatalogError, build
from tests.catalog.test_build import (canonical, catalogs, make_canonical, out,
                                      recording_canonical)
from tests.merge.test_tracks import track_tables


def test_drop_over_two_percent_is_a_regression():
    assert coverage.regressions({"artists.genres": 10_000}, {"artists.genres": 9_799}) == [
        "artists.genres"]
    assert coverage.regressions({"artists.genres": 10_000}, {"artists.genres": 9_800}) == []


def test_small_facets_and_allowed_ones_are_ignored():
    old = {"artists.mood": 999, "artists.scene": 5000}
    new = {"artists.mood": 0, "artists.scene": 100}
    assert coverage.regressions(old, new, allow=("artists.scene",)) == []


def test_vanished_facet_is_a_regression():
    assert coverage.regressions({"albums.labels": 5000}, {}) == ["albums.labels"]


def test_published_catalog_records_its_coverage(tmp_path):
    published = build(make_canonical(tmp_path / "2026-12-03", track_tables()),
                      tmp_path / "catalog", 1, [])
    db = sqlite3.connect(published)
    stored = json.loads(db.execute("SELECT value FROM meta WHERE key='coverage'").fetchone()[0])
    assert stored == coverage.measure(db)
    assert stored["artists.genres"] >= 1 and stored["tracks.genres"] == 1
    assert all(count > 0 for count in stored.values())
    db.close()


@pytest.fixture
def served(canonical, out):
    """The catalogue in service, claiming far more genres than the canonical gives."""
    build(canonical, out, 1, [])
    db = sqlite3.connect(out / "catalog.sqlite")
    db.execute("UPDATE meta SET value=? WHERE key='coverage'",
               [json.dumps({"artists.genres": 100_000})])
    db.commit()
    db.close()
    return out / "catalog.sqlite"


def test_regressing_candidate_is_not_published_and_nothing_is_pruned(canonical, served, out):
    before = catalogs(out)
    with pytest.raises(CatalogError, match="artists.genres"):
        build(canonical, out, 1, [], baseline=served, keep_previous=0)
    assert catalogs(out) == before and served.exists()


def test_an_allowed_drop_is_published(canonical, served, out):
    build(canonical, out, 1, [], baseline=served, allow_drop=("artists.genres",))
    assert len(catalogs(out)) == 2


def test_baseline_without_stored_coverage_is_measured(canonical, served, out, tmp_path):
    old = tmp_path / "old.sqlite"
    shutil.copy(served.resolve(), old)
    db = sqlite3.connect(old)
    db.execute("DELETE FROM meta WHERE key='coverage'")
    db.commit()
    db.close()
    build(canonical, out, 1, [], baseline=old)
    assert len(catalogs(out)) == 2


def test_unreadable_baseline_publishes_nothing(canonical, out, tmp_path):
    broken = tmp_path / "broken.sqlite"
    broken.write_bytes(b"")
    with pytest.raises(CatalogError, match="baseline"):
        build(canonical, out, 1, [], baseline=broken)
    assert catalogs(out) == []


def run_cli(monkeypatch, canonical, out, *extra):
    monkeypatch.setattr(sys, "argv", ["build", "--canonical", str(canonical), "--out-dir",
                                      str(out), "--min-artists", "1", "--min-albums", "0",
                                      "--min-recordings", "0", *extra])
    monkeypatch.setattr(catalog_build, "DEFAULT_CONTROLS", ())
    catalog_build.main()


def test_command_line_compares_with_the_served_catalog(monkeypatch, canonical, served, out):
    with pytest.raises(CatalogError, match="artists.genres"):
        run_cli(monkeypatch, canonical, out)
    run_cli(monkeypatch, canonical, out, "--allow-drop", "artists.genres")
    assert len(catalogs(out)) == 2


def test_command_line_can_skip_the_comparison(monkeypatch, canonical, served, out):
    run_cli(monkeypatch, canonical, out, "--no-baseline")
    assert len(catalogs(out)) == 2


def test_first_publication_has_nothing_to_compare_with(monkeypatch, canonical, out):
    run_cli(monkeypatch, canonical, out)
    assert len(catalogs(out)) == 1


def test_published_catalog_records_its_recording_coverage(tmp_path):
    published = build(recording_canonical(tmp_path / "2026-12-07"), tmp_path / "catalog", 1, [])
    db = sqlite3.connect(published)
    stored = json.loads(db.execute("SELECT value FROM meta WHERE key='coverage'").fetchone()[0])
    assert stored == coverage.measure(db)
    assert {key: stored[key] for key in
            ("recordings", "recordings_with_album", "recordings_with_duration")} == {
        "recordings": 2, "recordings_with_album": 2, "recordings_with_duration": 1}
    db.close()


def test_coverage_regression_on_recordings_refuses_publication(tmp_path, out):
    canonical = recording_canonical(tmp_path / "2026-12-07")
    build(canonical, out, 1, [])
    served = out / "catalog.sqlite"
    db = sqlite3.connect(served)
    db.execute("UPDATE meta SET value=? WHERE key='coverage'",
               [json.dumps({"recordings": 30_000_000})])
    db.commit()
    db.close()
    before = catalogs(out)
    with pytest.raises(CatalogError, match="recordings"):
        build(canonical, out, 1, [], baseline=served, keep_previous=0)
    assert catalogs(out) == before
