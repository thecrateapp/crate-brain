"""Extract how many recordings each MusicBrainz work has into Parquet.

Only the count is kept: it becomes the ``recordings_of_work`` signal of a recording, a
measure of how often its composition has been recorded.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import msgspec
import pyarrow as pa

from src.etl.snapshot import SnapshotWriter, run_extraction
from src.etl.streaming_tar import iter_jsonl_member

SOURCE = "mb_work"
MEMBER = "mbdump/work"
SCHEMAS = {"works": pa.schema([("work_mbid", pa.string()), ("recording_count", pa.int64())])}


class Reference(msgspec.Struct):
    id: str | None = None


class Relation(msgspec.Struct):
    type: str | None = None
    target_type: str | None = msgspec.field(name="target-type", default=None)
    recording: Reference | None = None


class Work(msgspec.Struct):
    id: str | None = None
    relations: list[Relation] | None = None


DECODER = msgspec.json.Decoder(Work)


def convert(work: Work) -> dict[str, list[dict]] | None:
    """One row per work somebody recorded; a work without recordings has no signal."""
    if not work.id:
        return None
    recordings = {relation.recording.id for relation in work.relations or []
                  if relation.type == "performance" and relation.target_type == "recording"
                  and relation.recording and relation.recording.id}
    if not recordings:
        return {}
    return {"works": [{"work_mbid": work.id, "recording_count": len(recordings)}]}


def run(dump: Path, root: Path, batch_records: int = 50_000, xz_threads: int = 0) -> dict:
    writer = SnapshotWriter(root, SOURCE, dump, SCHEMAS, batch_records=batch_records)
    return run_extraction(
        writer,
        lambda start_after, on_error: iter_jsonl_member(
            dump, MEMBER, start_after=start_after, xz_threads=xz_threads,
            on_error=on_error, decode=DECODER.decode),
        convert)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", type=Path, default=Path("data/work.tar.xz"))
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-records", type=int, default=50_000)
    parser.add_argument("--xz-threads", type=int, default=0)
    args = parser.parse_args()
    run(args.dump, args.snapshot_dir, args.batch_records, args.xz_threads)


if __name__ == "__main__":
    main()
