"""Extract MusicBrainz releases, their labels and tracks into Parquet."""
from __future__ import annotations

import argparse
from pathlib import Path

import msgspec
import pyarrow as pa

from src.etl.snapshot import SnapshotWriter, run_extraction
from src.etl.streaming_tar import iter_jsonl_member

SOURCE = "mb_release"
MEMBER = "mbdump/release"
SCHEMAS = {
    "releases": pa.schema([
        ("release_mbid", pa.string()), ("rg_mbid", pa.string()), ("status", pa.string()),
        ("date", pa.string()), ("country", pa.string()), ("track_count", pa.int64())]),
    "labels": pa.schema([
        ("release_mbid", pa.string()), ("label_mbid", pa.string()), ("label_name", pa.string()),
        ("catalog_number", pa.string())]),
    "tracks": pa.schema([("release_mbid", pa.string()), ("recording_mbid", pa.string())]),
}


class Reference(msgspec.Struct):
    id: str | None = None


class Label(msgspec.Struct):
    id: str | None = None
    name: str | None = None


class LabelInfo(msgspec.Struct):
    label: Label | None = None
    catalog_number: str | None = msgspec.field(name="catalog-number", default=None)


class Track(msgspec.Struct):
    recording: Reference | None = None


class Medium(msgspec.Struct):
    # Pregap and data tracks live in other fields and are deliberately not decoded.
    tracks: list[Track] | None = None


class Release(msgspec.Struct):
    id: str | None = None
    status: str | None = None
    date: str | None = None
    country: str | None = None
    release_group: Reference | None = msgspec.field(name="release-group", default=None)
    label_info: list[LabelInfo] | None = msgspec.field(name="label-info", default=None)
    media: list[Medium] | None = None


DECODER = msgspec.json.Decoder(Release)


def convert(release: Release) -> dict[str, list[dict]] | None:
    if not release.id:
        return None
    tracks = [track for medium in release.media or [] for track in medium.tracks or []]
    labels = [(info.label, info.catalog_number) for info in release.label_info or []
              if info.label and (info.label.id or info.label.name)]
    return {
        "releases": [{
            "release_mbid": release.id,
            "rg_mbid": release.release_group.id if release.release_group else None,
            "status": release.status or None, "date": release.date or None,
            "country": release.country or None, "track_count": len(tracks)}],
        "labels": [{"release_mbid": release.id, "label_mbid": label.id or None,
                    "label_name": label.name or None, "catalog_number": number or None}
                   for label, number in labels],
        "tracks": [{"release_mbid": release.id, "recording_mbid": track.recording.id}
                   for track in tracks if track.recording and track.recording.id],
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
    parser.add_argument("--dump", type=Path, default=Path("data/release.tar.xz"))
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-records", type=int, default=50_000)
    parser.add_argument("--xz-threads", type=int, default=0)
    args = parser.parse_args()
    run(args.dump, args.snapshot_dir, args.batch_records, args.xz_threads)


if __name__ == "__main__":
    main()
