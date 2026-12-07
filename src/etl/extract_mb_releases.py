"""Extract MusicBrainz releases, their labels and tracks into Parquet."""
from __future__ import annotations

import argparse
import itertools
import json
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
    "tracks": pa.schema([
        ("release_mbid", pa.string()), ("recording_mbid", pa.string()),
        ("medium_position", pa.int32()), ("position", pa.int32()),
        ("track_title", pa.string()), ("recording_title", pa.string()),
        ("length_ms", pa.int64()), ("artist_credit_name", pa.string()),
        ("artist_mbid", pa.string()), ("work_mbid", pa.string()),
        ("tags_json", pa.string())]),
}
# The columns of ``tracks`` beyond its first two; a snapshot extracted before them lacks
# every one, which the merge reads as "no recording details".
RECORDING_COLUMNS = ("medium_position", "position", "track_title", "recording_title",
                     "length_ms", "artist_credit_name", "artist_mbid", "work_mbid", "tags_json")


class Reference(msgspec.Struct):
    id: str | None = None


class Label(msgspec.Struct):
    id: str | None = None
    name: str | None = None


class LabelInfo(msgspec.Struct):
    label: Label | None = None
    catalog_number: str | None = msgspec.field(name="catalog-number", default=None)


class Credited(msgspec.Struct):
    id: str | None = None


class ArtistCredit(msgspec.Struct):
    name: str | None = None
    joinphrase: str | None = None
    artist: Credited | None = None


class Tag(msgspec.Struct):
    name: str | None = None
    count: int | None = None


class Relation(msgspec.Struct):
    type: str | None = None
    target_type: str | None = msgspec.field(name="target-type", default=None)
    work: Reference | None = None


class Recording(msgspec.Struct):
    id: str | None = None
    title: str | None = None
    length: int | None = None
    artist_credit: list[ArtistCredit] | None = msgspec.field(name="artist-credit", default=None)
    tags: list[Tag] | None = None
    genres: list[Tag] | None = None
    relations: list[Relation] | None = None


class Track(msgspec.Struct):
    title: str | None = None
    position: int | None = None
    length: int | None = None
    artist_credit: list[ArtistCredit] | None = msgspec.field(name="artist-credit", default=None)
    recording: Recording | None = None


class Medium(msgspec.Struct):
    position: int | None = None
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


def _credit(*credits: list[ArtistCredit] | None) -> tuple[str | None, str | None]:
    """The credited string and the first credited artist of the first non-empty credit."""
    for credit in credits:
        name = "".join(f"{part.name or ''}{part.joinphrase or ''}" for part in credit or [])
        if name:
            first = credit[0].artist
            return name, first.id if first and first.id else None
    return None, None


def _tags(recording: Recording) -> str | None:
    entries = [[tag.name, tag.count or 0, is_genre]
               for is_genre, tags in ((False, recording.tags), (True, recording.genres))
               for tag in tags or [] if tag.name]
    return json.dumps(entries, ensure_ascii=False) if entries else None


def _work(recording: Recording) -> str | None:
    for relation in recording.relations or []:
        if relation.type == "performance" and relation.target_type == "work" and relation.work:
            return relation.work.id or None
    return None


def _track_row(release: Release, medium: Medium, track: Track) -> dict:
    recording = track.recording
    assert recording is not None and recording.id
    name, artist = _credit(recording.artist_credit, track.artist_credit)
    length = recording.length if recording.length is not None else track.length
    return {"release_mbid": release.id, "recording_mbid": recording.id,
            "medium_position": medium.position, "position": track.position,
            "track_title": track.title or None, "recording_title": recording.title or None,
            "length_ms": length, "artist_credit_name": name, "artist_mbid": artist,
            "work_mbid": _work(recording), "tags_json": _tags(recording)}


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
        "tracks": [_track_row(release, medium, track)
                   for medium in release.media or [] for track in medium.tracks or []
                   if track.recording and track.recording.id],
    }


def run(dump: Path, root: Path, batch_records: int = 50_000, xz_threads: int = 0,
        max_records: int | None = None) -> dict:
    """Extract the dump into ``root``.

    ``max_records`` stops after that many records and still marks the source complete, so
    it is only for scratch snapshot directories that will never be reused for a full run.
    """
    writer = SnapshotWriter(root, SOURCE, dump, SCHEMAS, batch_records=batch_records)
    return run_extraction(
        writer,
        lambda start_after, on_error: itertools.islice(iter_jsonl_member(
            dump, MEMBER, start_after=start_after, xz_threads=xz_threads,
            on_error=on_error, decode=DECODER.decode), max_records),
        convert)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", type=Path, default=Path("data/release.tar.xz"))
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-records", type=int, default=50_000)
    parser.add_argument("--xz-threads", type=int, default=0)
    parser.add_argument("--max-records", type=int, default=None,
                        help="stop after this many records; for scratch snapshots only")
    args = parser.parse_args()
    run(args.dump, args.snapshot_dir, args.batch_records, args.xz_threads, args.max_records)


if __name__ == "__main__":
    main()
