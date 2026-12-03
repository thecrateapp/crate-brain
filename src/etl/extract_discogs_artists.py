"""Extract Discogs artist IDs, names and MusicBrainz back-links into Parquet."""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import pyarrow as pa
from lxml import etree

from src.etl.discogs_xml import iter_xml_records, latest_dump
from src.etl.snapshot import SnapshotWriter, run_extraction

SOURCE = "discogs_artist"
MBID_URL = re.compile(r"musicbrainz\.org/artist/([0-9a-f-]{36})", re.IGNORECASE)
SCHEMAS = {"artists": pa.schema([
    ("discogs_id", pa.int64()), ("name", pa.string()), ("mbid_url", pa.string())])}


def convert(element: etree._Element) -> dict[str, list[dict]] | None:
    discogs_id = (element.findtext("id") or "").strip()
    if not discogs_id.isdigit():
        return None
    mbid = None
    for url in element.iterfind("urls/url"):
        match = MBID_URL.search(url.text or "")
        if match:
            mbid = match.group(1).lower()
            break
    return {"artists": [{"discogs_id": int(discogs_id),
                         "name": (element.findtext("name") or "").strip() or None,
                         "mbid_url": mbid}]}


def run(dump: Path, root: Path, batch_records: int = 50_000) -> dict:
    writer = SnapshotWriter(root, SOURCE, dump, SCHEMAS, batch_records=batch_records)
    return run_extraction(
        writer,
        lambda start_after, _on_error: iter_xml_records(dump, "artist", "artists", start_after),
        convert)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", type=Path)
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-records", type=int, default=50_000)
    args = parser.parse_args()
    run(args.dump or latest_dump("*_artists.xml.gz"), args.snapshot_dir, args.batch_records)


if __name__ == "__main__":
    main()
