from __future__ import annotations

import pyarrow.parquet as pq
import pytest

from src.etl.extract_mb_works import run
from src.etl.snapshot import part_paths


@pytest.fixture
def extract(tmp_path, make_tar_xz):
    def run_on(lines):
        dump = make_tar_xz(tmp_path / "work.tar.xz", "mbdump/work", lines)
        root = tmp_path / "snap"
        run(dump, root)
        return [row for path in part_paths(root, "mb_work", "works")
                for row in pq.read_table(path).to_pylist()]

    return run_on


def performance(recording):
    return {"type": "performance", "target-type": "recording", "recording": {"id": recording}}


def test_a_work_counts_its_recordings(extract):
    rows = extract([{"id": "w1", "relations": [performance("r1"), performance("r2")]}])
    assert rows == [{"work_mbid": "w1", "recording_count": 2}]


def test_a_recording_is_counted_once_per_work(extract):
    rows = extract([{"id": "w1", "relations": [performance("r1"), performance("r1")]}])
    assert rows == [{"work_mbid": "w1", "recording_count": 1}]


def test_only_performances_of_recordings_count(extract):
    rows = extract([{"id": "w1", "relations": [
        performance("r1"),
        {"type": "arranger", "target-type": "artist", "artist": {"id": "a1"}},
        {"type": "performance", "target-type": "release", "release": {"id": "x"}},
        {"type": "performance", "target-type": "recording"},
        {"type": "parts", "target-type": "work", "work": {"id": "w2"}}]}])
    assert rows == [{"work_mbid": "w1", "recording_count": 1}]


def test_a_work_nobody_recorded_is_not_a_row(extract):
    assert extract([{"id": "w1", "relations": []}, {"id": "w2"}]) == []
