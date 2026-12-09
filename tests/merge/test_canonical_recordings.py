from __future__ import annotations

from datetime import date

import pyarrow.parquet as pq

from src.merge import build_canonical
from tests.merge.conftest import build_root
from tests.merge.test_recordings import _release, _track, build, recording_tables

TODAY = date(2026, 12, 7)
COUNT_KEYS = ("recordings", "recordings_with_album", "recordings_with_duration",
              "recordings_dropped_no_artist", "recordings_dropped_no_title")


def tracks():
    return [_track("r1", "rec1"), _track("r1", "rec2", length=None, tags=[["rock", 3, True]]),
            _track("r1", "rec3", artist="ZZ")]


def run(root):
    manifest = build_canonical.run(root, TODAY, labels=(), scenes=())
    return root / "canonical", manifest


def test_canonical_writes_recordings_and_counts_them(tmp_path):
    canonical, manifest = run(build(tmp_path, tracks(), [_release("r1", "rg1")]))
    table = pq.read_table(canonical / "recordings.parquet")
    assert table.schema == build_canonical.RECORDINGS
    assert sorted(table.column("recording_mbid").to_pylist()) == ["rec1", "rec2"]
    assert not list(canonical.glob("*.tmp"))
    assert not list(canonical.glob("recordings.duckdb*"))
    assert {key: manifest[key] for key in COUNT_KEYS} == {
        "recordings": 2, "recordings_with_album": 2, "recordings_with_duration": 1,
        "recordings_dropped_no_artist": 1, "recordings_dropped_no_title": 0}


def test_manifest_declares_the_recordings(tmp_path):
    canonical, manifest = run(build(tmp_path, tracks(), [_release("r1", "rg1")]))
    assert all(key in manifest for key in COUNT_KEYS)
    assert "mb_release_recording_details" not in manifest["missing_sources"]
    assert (canonical / "manifest.json").exists()


def test_old_snapshot_writes_no_recordings_and_says_so(tmp_path):
    root = build(tmp_path, tracks(), [_release("r1", "rg1")], with_details=False)
    canonical = root / "canonical"
    canonical.mkdir()
    # A file left by an earlier build of the same directory must not outlive this one.
    (canonical / "recordings.parquet").write_bytes(b"stale")
    canonical, manifest = run(root)
    assert not (canonical / "recordings.parquet").exists()
    assert not any(key in manifest for key in COUNT_KEYS)
    assert "mb_release_recording_details" in manifest["missing_sources"]


def test_a_library_free_canonical_still_has_recordings(tmp_path):
    data = recording_tables(tracks(), [_release("r1", "rg1")])
    del data["local_library"]
    canonical, manifest = run(build_root(tmp_path / "snap", data))
    assert manifest["local"] == 0
    assert manifest["recordings"] == 2
    assert pq.read_table(canonical / "recordings.parquet").num_rows == 2
