"""Extract MusicBrainz labels and their Discogs links into Parquet."""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import msgspec
import pyarrow as pa

from src.etl.discogs_xml import parse_id
from src.etl.extract_mb_artists import Relation
from src.etl.snapshot import SnapshotWriter, run_extraction
from src.etl.streaming_tar import iter_jsonl_member

SOURCE = "mb_label"
MEMBER = "mbdump/label"
DISCOGS_LABEL = re.compile(r"discogs\.com/label/(\d+)")
SCHEMAS = {
    "labels": pa.schema([("mbid", pa.string()), ("name", pa.string())]),
    "links": pa.schema([("mbid", pa.string()), ("discogs_label_id", pa.int64())]),
}


class Label(msgspec.Struct):
    id: str | None = None
    name: str | None = None
    relations: list[Relation] | None = None


DECODER = msgspec.json.Decoder(Label)


def convert(label: Label) -> dict[str, list[dict]] | None:
    if not label.id:
        return None
    matches = (DISCOGS_LABEL.search(relation.url.resource or "")
               for relation in label.relations or [] if relation.url)
    linked = dict.fromkeys(parse_id(match.group(1)) for match in matches if match)
    return {
        "labels": [{"mbid": label.id, "name": label.name or None}],
        "links": [{"mbid": label.id, "discogs_label_id": discogs_id}
                  for discogs_id in linked if discogs_id is not None],
    }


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
    parser.add_argument("--dump", type=Path, default=Path("data/label.tar.xz"))
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-records", type=int, default=50_000)
    parser.add_argument("--xz-threads", type=int, default=0)
    args = parser.parse_args()
    run(args.dump, args.snapshot_dir, args.batch_records, args.xz_threads)


if __name__ == "__main__":
    main()
