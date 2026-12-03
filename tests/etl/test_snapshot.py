from __future__ import annotations

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.etl.snapshot import (SnapshotWriter, SourceError, part_paths, read_manifest,
                              replacing_writer)

SCHEMAS = {"t": pa.schema([("id", pa.int64())])}


def make_dump(tmp_path, name="dump.bin", size=8):
    path = tmp_path / name
    path.write_bytes(b"x" * size)
    return path


def open_writer(tmp_path, dump, **kwargs):
    kwargs.setdefault("batch_records", 2)
    return SnapshotWriter(tmp_path, "s", dump, SCHEMAS, **kwargs)


def add(writer, *positions):
    for position in positions:
        writer.add(position, {"t": [{"id": position}]})


def read_ids(tmp_path):
    return [row for path in part_paths(tmp_path, "s", "t")
            for row in pq.read_table(path).column("id").to_pylist()]


def test_resume_equals_single_pass(tmp_path):
    dump = make_dump(tmp_path)
    add(open_writer(tmp_path, dump), 1, 2, 3)  # dropped without finish()

    second = open_writer(tmp_path, dump)
    assert second.resume_after == 2
    add(second, 3, 4, 5)
    second.finish(5)

    assert read_ids(tmp_path) == [1, 2, 3, 4, 5]


def test_unlisted_part_is_ignored(tmp_path):
    writer = open_writer(tmp_path, make_dump(tmp_path))
    add(writer, 1, 2)
    (tmp_path / "s" / "t-00099.parquet").write_bytes(b"garbage")

    assert all(p.name != "t-00099.parquet" for p in part_paths(tmp_path, "s", "t"))


def test_replacing_writer_publishes_only_a_finished_source(tmp_path):
    with replacing_writer(tmp_path, "s", SCHEMAS, batch_records=2) as writer:
        add(writer, 1, 2)
        writer.finish(2)
    assert read_ids(tmp_path) == [1, 2]

    with pytest.raises(SourceError, match="not finished"):
        with replacing_writer(tmp_path, "s", SCHEMAS, batch_records=2) as writer:
            add(writer, 7, 8, 9)
            # Parts are already flushed, but the published source has not moved.
            assert read_ids(tmp_path) == [1, 2]
    assert read_ids(tmp_path) == [1, 2]
    assert read_manifest(tmp_path, "s")["completed"] is True


def test_changed_dump_is_rejected(tmp_path):
    add(open_writer(tmp_path, make_dump(tmp_path)), 1, 2)
    other = make_dump(tmp_path, size=9)

    with pytest.raises(SourceError):
        open_writer(tmp_path, other)


def test_error_ratio_over_limit_leaves_source_incomplete(tmp_path):
    writer = open_writer(tmp_path, make_dump(tmp_path))
    writer.error(5)

    with pytest.raises(SourceError):
        writer.finish(10)
    assert read_manifest(tmp_path, "s")["completed"] is False


def test_one_error_in_two_thousand_is_accepted(tmp_path):
    writer = open_writer(tmp_path, make_dump(tmp_path))
    writer.error(5)

    assert writer.finish(2000)["completed"] is True


def test_errors_resumed_without_a_decoded_count_fail(tmp_path):
    dump = make_dump(tmp_path)
    old = open_writer(tmp_path, dump)  # its manifest does not count decoded records
    old.error(1)
    add(old, 2)

    with pytest.raises(SourceError):
        open_writer(tmp_path, dump, errors_over_decoded=True).finish(5000)
    assert read_manifest(tmp_path, "s")["completed"] is False


def test_completed_source_reports_completed(tmp_path):
    dump = make_dump(tmp_path)
    open_writer(tmp_path, dump).finish(0)

    assert open_writer(tmp_path, dump).completed is True
    assert read_ids(tmp_path) == []
    assert len(part_paths(tmp_path, "s", "t")) == 1
