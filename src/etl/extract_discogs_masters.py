"""Extract Discogs master credits, styles and genres into Parquet."""
from __future__ import annotations

import argparse
from pathlib import Path

import pyarrow as pa
from lxml import etree

from src.etl.discogs_xml import iter_xml_records, latest_dump
from src.etl.snapshot import SnapshotWriter, run_extraction

SOURCE = "discogs_master"
KINDS = (("style", "styles/style"), ("genre", "genres/genre"))
SCHEMAS = {
    "master_artists": pa.schema([("master_id", pa.int64()), ("discogs_id", pa.int64())]),
    "styles": pa.schema([("master_id", pa.int64()), ("value", pa.string()), ("kind", pa.string())]),
}


def convert(element: etree._Element) -> dict[str, list[dict]] | None:
    raw_id = element.get("id", "")
    if not raw_id.isdigit():
        return None
    master_id = int(raw_id)
    artists = dict.fromkeys(
        int(node.text) for node in element.iterfind("artists/artist/id")
        if node.text and node.text.isdigit())
    styles = dict.fromkeys(
        (kind, node.text.strip()) for kind, path in KINDS for node in element.iterfind(path)
        if node.text and node.text.strip())
    return {
        "master_artists": [{"master_id": master_id, "discogs_id": artist} for artist in artists],
        "styles": [{"master_id": master_id, "value": value, "kind": kind} for kind, value in styles],
    }


def run(dump: Path, root: Path, batch_records: int = 50_000) -> dict:
    writer = SnapshotWriter(root, SOURCE, dump, SCHEMAS, batch_records=batch_records)
    return run_extraction(
        writer,
        lambda start_after, _on_error: iter_xml_records(dump, "master", "masters", start_after),
        convert)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", type=Path)
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-records", type=int, default=50_000)
    args = parser.parse_args()
    run(args.dump or latest_dump("*_masters.xml.gz"), args.snapshot_dir, args.batch_records)


if __name__ == "__main__":
    main()
