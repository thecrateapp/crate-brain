"""Extract MusicBrainz release groups, their credits, tags and Discogs masters into Parquet."""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import msgspec
import pyarrow as pa

from src.etl.extract_mb_artists import Rating, Relation, Tag, merged_tags, rating_columns
from src.etl.snapshot import SnapshotWriter, run_extraction
from src.etl.streaming_tar import iter_jsonl_member

SOURCE = "mb_release_group"
MEMBER = "mbdump/release-group"
DISCOGS_MASTER = re.compile(r"discogs\.com/master/(\d+)")
SCHEMAS = {
    "release_groups": pa.schema([
        ("rg_mbid", pa.string()), ("title", pa.string()), ("primary_type", pa.string()),
        ("secondary_types", pa.list_(pa.string())), ("first_release_date", pa.string()),
        # Set only with at least one vote; snapshots from before them have neither column.
        ("rating_value", pa.float64()), ("rating_votes", pa.int64())]),
    "credits": pa.schema([("rg_mbid", pa.string()), ("artist_mbid", pa.string())]),
    "tags": pa.schema([("rg_mbid", pa.string()), ("tag", pa.string()), ("votes", pa.int64()),
                       ("is_genre", pa.bool_())]),
    "links": pa.schema([("rg_mbid", pa.string()), ("discogs_master_id", pa.int64())]),
}


class CreditedArtist(msgspec.Struct):
    id: str | None = None


class Credit(msgspec.Struct):
    artist: CreditedArtist | None = None


class ReleaseGroup(msgspec.Struct):
    id: str | None = None
    title: str | None = None
    primary_type: str | None = msgspec.field(name="primary-type", default=None)
    secondary_types: list[str] | None = msgspec.field(name="secondary-types", default=None)
    first_release_date: str | None = msgspec.field(name="first-release-date", default=None)
    artist_credit: list[Credit] | None = msgspec.field(name="artist-credit", default=None)
    tags: list[Tag] | None = None
    genres: list[Tag] | None = None
    relations: list[Relation] | None = None
    rating: Rating | None = None


DECODER = msgspec.json.Decoder(ReleaseGroup)


def convert(group: ReleaseGroup) -> dict[str, list[dict]] | None:
    if not group.id:
        return None
    artists = dict.fromkeys(credit.artist.id for credit in group.artist_credit or []
                            if credit.artist and credit.artist.id)
    matches = (DISCOGS_MASTER.search(relation.url.resource or "")
               for relation in group.relations or [] if relation.url)
    masters = dict.fromkeys(int(match.group(1)) for match in matches if match)
    return {
        "release_groups": [{
            "rg_mbid": group.id, "title": group.title or None,
            "primary_type": group.primary_type or None,
            "secondary_types": group.secondary_types or [],
            "first_release_date": group.first_release_date or None,
            **rating_columns(group.rating)}],
        "credits": [{"rg_mbid": group.id, "artist_mbid": mbid} for mbid in artists],
        "tags": [{"rg_mbid": group.id, "tag": tag, "votes": votes, "is_genre": is_genre}
                 for tag, votes, is_genre in merged_tags(group.tags, group.genres)],
        "links": [{"rg_mbid": group.id, "discogs_master_id": master} for master in masters],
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
    parser.add_argument("--dump", type=Path, default=Path("data/release-group.tar.xz"))
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-records", type=int, default=50_000)
    parser.add_argument("--xz-threads", type=int, default=0)
    args = parser.parse_args()
    run(args.dump, args.snapshot_dir, args.batch_records, args.xz_threads)


if __name__ == "__main__":
    main()
