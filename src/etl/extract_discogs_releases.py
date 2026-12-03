"""Extract Discogs releases, their credits, labels, styles and genres into Parquet."""
from __future__ import annotations

import argparse
import re
from datetime import date
from pathlib import Path

import pyarrow as pa
from lxml import etree

from src.etl.discogs_xml import iter_xml_records, latest_dump, parse_id
from src.etl.extract_discogs_masters import KINDS
from src.etl.snapshot import SnapshotWriter, run_extraction

SOURCE = "discogs_release"
YEAR = re.compile(r"\s*([0-9]{4})")
EARLIEST_YEAR = 1860  # no sound recording is older
# How Discogs marks a bootleg: one of the descriptions of any of its formats.
UNOFFICIAL = "Unofficial Release"
FORMAT_DESCRIPTIONS = "formats/format/descriptions/description"
SCHEMAS = {
    "releases": pa.schema([
        ("release_id", pa.int64()), ("master_id", pa.int64()), ("year", pa.int32()),
        ("country", pa.string()), ("unofficial", pa.bool_())]),
    "artists": pa.schema([("release_id", pa.int64()), ("discogs_id", pa.int64())]),
    "labels": pa.schema([
        ("release_id", pa.int64()), ("discogs_label_id", pa.int64()), ("name", pa.string()),
        ("catalog_number", pa.string())]),
    "styles": pa.schema([("release_id", pa.int64()), ("value", pa.string()), ("kind", pa.string())]),
}


def _year(released: str | None) -> int | None:
    """Leading four digits of a release date, if they can be a year (next year: preorders)."""
    match = YEAR.match(released or "")
    year = int(match.group(1)) if match else 0
    return year if EARLIEST_YEAR <= year <= date.today().year + 1 else None


def _text(value: str | None) -> str | None:
    return (value or "").strip() or None


def convert(element: etree._Element) -> dict[str, list[dict]] | None:
    release_id = parse_id(element.get("id"))
    if release_id is None:
        return None
    # Only the release's own credits: extraartists and track artists are other paths.
    artists = dict.fromkeys(parse_id(node.text) for node in element.iterfind("artists/artist/id"))
    labels = dict.fromkeys(
        (parse_id(node.get("id")), _text(node.get("name")), _text(node.get("catno")))
        for node in element.iterfind("labels/label"))
    styles = dict.fromkeys(
        (kind, node.text.strip()) for kind, path in KINDS for node in element.iterfind(path)
        if node.text and node.text.strip())
    return {
        "releases": [{
            "release_id": release_id, "master_id": parse_id(element.findtext("master_id")),
            "year": _year(element.findtext("released")),
            "country": _text(element.findtext("country")),
            "unofficial": any(_text(node.text) == UNOFFICIAL
                              for node in element.iterfind(FORMAT_DESCRIPTIONS))}],
        "artists": [{"release_id": release_id, "discogs_id": artist}
                    for artist in artists if artist is not None],
        "labels": [{"release_id": release_id, "discogs_label_id": label_id, "name": name,
                    "catalog_number": number}
                   for label_id, name, number in labels if label_id is not None or name],
        "styles": [{"release_id": release_id, "value": value, "kind": kind}
                   for kind, value in styles],
    }


def run(dump: Path, root: Path, batch_records: int = 50_000) -> dict:
    writer = SnapshotWriter(root, SOURCE, dump, SCHEMAS, batch_records=batch_records)
    return run_extraction(
        writer,
        lambda start_after, _on_error: iter_xml_records(dump, "release", "releases", start_after),
        convert)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", type=Path)
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-records", type=int, default=50_000)
    args = parser.parse_args()
    run(args.dump or latest_dump("*_releases.xml.gz"), args.snapshot_dir, args.batch_records)


if __name__ == "__main__":
    main()
