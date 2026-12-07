"""Extract what ListenBrainz users listened to most into Parquet, one row per user and item.

Reads the statistics archive of a full export (``listenbrainz-statistics-dump-*.tar.zst``),
whose all-time lists hold, for every user, the artists and the recordings they play most.
Each item becomes a contribution row, ``(user_id, mbid, listen_count)``; the merge sums the
counts and counts the distinct users. Those lists are a user's top items, not their whole
history, so the totals measure how widely something is played, not every play.

Items the listener's client could not match to an MBID are skipped: the catalog is keyed
by MBID and a name would need a guess. Two sources are written, ``lb_artist`` and
``lb_recording``, each resumable on its own; the archive is streamed, never extracted, and
a source stops reading at the end of its member.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Callable

import msgspec
import pyarrow as pa

from src.etl.snapshot import SnapshotWriter, run_extraction
from src.etl.streaming_tar import iter_jsonl_member_zstd

ARTIST_SOURCE = "lb_artist"
RECORDING_SOURCE = "lb_recording"
ARTIST_MEMBER = "statistics/artists_all_time.jsonl"
RECORDING_MEMBER = "statistics/recordings_all_time.jsonl"
ARTIST_SCHEMAS = {"listens": pa.schema([("user_id", pa.int64()), ("artist_mbid", pa.string()),
                                        ("listen_count", pa.int64())])}
RECORDING_SCHEMAS = {"listens": pa.schema([("user_id", pa.int64()),
                                           ("recording_mbid", pa.string()),
                                           ("release_mbid", pa.string()),
                                           ("listen_count", pa.int64())])}
# A user's list can hold thousands of items: flush by few users, not by many.
BATCH_USERS = 2_000


class ArtistItem(msgspec.Struct):
    listen_count: int | None = None
    artist_mbid: str | None = None


class RecordingItem(msgspec.Struct):
    listen_count: int | None = None
    recording_mbid: str | None = None
    release_mbid: str | None = None


class ArtistUser(msgspec.Struct):
    user_id: int | None = None
    data: list[ArtistItem] | None = None


class RecordingUser(msgspec.Struct):
    user_id: int | None = None
    data: list[RecordingItem] | None = None


ARTIST_DECODER = msgspec.json.Decoder(ArtistUser)
RECORDING_DECODER = msgspec.json.Decoder(RecordingUser)


def _counted(item) -> bool:
    return item.listen_count is not None and item.listen_count > 0


def convert_artists(user: ArtistUser) -> dict[str, list[dict]] | None:
    if user.user_id is None:
        return None
    return {"listens": [
        {"user_id": user.user_id, "artist_mbid": item.artist_mbid,
         "listen_count": item.listen_count}
        for item in user.data or [] if item.artist_mbid and _counted(item)]}


def convert_recordings(user: RecordingUser) -> dict[str, list[dict]] | None:
    if user.user_id is None:
        return None
    return {"listens": [
        {"user_id": user.user_id, "recording_mbid": item.recording_mbid,
         "release_mbid": item.release_mbid or None, "listen_count": item.listen_count}
        for item in user.data or [] if item.recording_mbid and _counted(item)]}


def _extract(dump: Path, root: Path, source: str, schemas: dict, member: str,
             decoder: msgspec.json.Decoder, convert: Callable, batch_users: int) -> dict:
    writer = SnapshotWriter(root, source, dump, schemas, batch_records=batch_users)
    return run_extraction(
        writer,
        lambda start_after, on_error: iter_jsonl_member_zstd(
            dump, member, start_after=start_after, on_error=on_error, decode=decoder.decode),
        convert)


def run(dump: Path, root: Path, batch_users: int = BATCH_USERS) -> dict:
    """Write both sources; the artists member comes first in the archive."""
    return {
        ARTIST_SOURCE: _extract(dump, root, ARTIST_SOURCE, ARTIST_SCHEMAS, ARTIST_MEMBER,
                                ARTIST_DECODER, convert_artists, batch_users),
        RECORDING_SOURCE: _extract(dump, root, RECORDING_SOURCE, RECORDING_SCHEMAS,
                                   RECORDING_MEMBER, RECORDING_DECODER, convert_recordings,
                                   batch_users)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", type=Path, default=Path("data/listenbrainz-statistics.tar.zst"))
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-users", type=int, default=BATCH_USERS)
    args = parser.parse_args()
    run(args.dump, args.snapshot_dir, args.batch_users)


if __name__ == "__main__":
    main()
