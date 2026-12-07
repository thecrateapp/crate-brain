"""Extract the main performers of each MusicBrainz event into Parquet.

Only who played is kept: it becomes the ``events`` signal of an artist, the number of
distinct events that list it as a main performer. Support acts and guests do not count.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import msgspec
import pyarrow as pa

from src.etl.snapshot import SnapshotWriter, run_extraction
from src.etl.streaming_tar import iter_jsonl_member

SOURCE = "mb_event"
MEMBER = "mbdump/event"
MAIN_PERFORMER = "main performer"
SCHEMAS = {"event_performers": pa.schema([("event_mbid", pa.string()),
                                          ("artist_mbid", pa.string())])}


class Reference(msgspec.Struct):
    id: str | None = None


class Relation(msgspec.Struct):
    type: str | None = None
    target_type: str | None = msgspec.field(name="target-type", default=None)
    artist: Reference | None = None


class Event(msgspec.Struct):
    id: str | None = None
    relations: list[Relation] | None = None


DECODER = msgspec.json.Decoder(Event)


def convert(event: Event) -> dict[str, list[dict]] | None:
    if not event.id:
        return None
    performers = dict.fromkeys(
        relation.artist.id for relation in event.relations or []
        if relation.type == MAIN_PERFORMER and relation.target_type == "artist"
        and relation.artist and relation.artist.id)
    if not performers:
        return {}
    return {"event_performers": [{"event_mbid": event.id, "artist_mbid": artist}
                                 for artist in performers]}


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
    parser.add_argument("--dump", type=Path, default=Path("data/event.tar.xz"))
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-records", type=int, default=50_000)
    parser.add_argument("--xz-threads", type=int, default=0)
    args = parser.parse_args()
    run(args.dump, args.snapshot_dir, args.batch_records, args.xz_threads)


if __name__ == "__main__":
    main()
