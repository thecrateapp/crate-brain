from __future__ import annotations

import pyarrow.parquet as pq
import pytest

from src.etl.extract_mb_events import run
from src.etl.snapshot import part_paths


@pytest.fixture
def extract(tmp_path, make_tar_xz):
    def run_on(lines):
        dump = make_tar_xz(tmp_path / "event.tar.xz", "mbdump/event", lines)
        root = tmp_path / "snap"
        run(dump, root)
        return [row for path in part_paths(root, "mb_event", "event_performers")
                for row in pq.read_table(path).to_pylist()]

    return run_on


def relation(kind, artist, target="artist"):
    return {"type": kind, "target-type": target, target: {"id": artist}}


def test_an_event_lists_its_main_performers(extract):
    rows = extract([{"id": "e1", "relations": [
        relation("main performer", "a1"), relation("main performer", "a2"),
        relation("support act", "a3"), relation("guest performer", "a4"),
        relation("main performer", "p1", target="place"),
        {"type": "main performer", "target-type": "artist"}]}])
    assert rows == [{"event_mbid": "e1", "artist_mbid": "a1"},
                    {"event_mbid": "e1", "artist_mbid": "a2"}]


def test_a_performer_is_listed_once_per_event(extract):
    rows = extract([{"id": "e1", "relations": [
        relation("main performer", "a1"), relation("main performer", "a1")]},
        {"id": "e2", "relations": [relation("main performer", "a1")]}])
    assert rows == [{"event_mbid": "e1", "artist_mbid": "a1"},
                    {"event_mbid": "e2", "artist_mbid": "a1"}]


def test_an_event_without_performers_is_not_a_row(extract):
    assert extract([{"id": "e1"}, {"id": "e2", "relations": []}]) == []
