"""Extract every artist of the MusicBrainz JSON dump into a Parquet snapshot."""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import msgspec
import pyarrow as pa

from src.etl.snapshot import SnapshotWriter, run_extraction
from src.etl.streaming_tar import iter_jsonl_member

SOURCE = "mb_artist"
MEMBER = "mbdump/artist"
LINKS = (("discogs", re.compile(r"discogs\.com/artist/(\d+)")),
         ("wikidata", re.compile(r"wikidata\.org/wiki/(Q\d+)")))
# URL relations that are the artist's identifier on another service, by MusicBrainz
# relationship type (lower-cased). The value kept is the URL itself.
TYPE_KINDS = {"streaming": "streaming", "free streaming": "streaming", "allmusic": "allmusic",
              "last.fm": "lastfm", "songkick": "songkick", "imdb": "imdb",
              "official homepage": "official_homepage"}
SCHEMAS = {
    "artists": pa.schema([
        ("mbid", pa.string()), ("name", pa.string()), ("sort_name", pa.string()),
        ("type", pa.string()), ("country", pa.string()), ("area_name", pa.string()),
        ("area_iso", pa.string()), ("begin_area_name", pa.string()),
        ("begin_area_iso", pa.string()), ("begin_date", pa.string()), ("end_date", pa.string()),
        ("ended", pa.bool_()), ("disambiguation", pa.string()),
        # Set only with at least one vote; snapshots from before them have neither column.
        ("rating_value", pa.float64()), ("rating_votes", pa.int64())]),
    "aliases": pa.schema([("mbid", pa.string()), ("alias", pa.string())]),
    "tags": pa.schema([("mbid", pa.string()), ("tag", pa.string()), ("votes", pa.int64()),
                       ("is_genre", pa.bool_())]),
    "links": pa.schema([("mbid", pa.string()), ("kind", pa.string()),
                        ("external_id", pa.string())]),
}


class Tag(msgspec.Struct):
    name: str | None = None
    count: int | None = None


class Area(msgspec.Struct):
    name: str | None = None
    iso: list[str] | None = msgspec.field(name="iso-3166-1-codes", default=None)


class LifeSpan(msgspec.Struct):
    begin: str | None = None
    end: str | None = None
    ended: bool | None = None


class Alias(msgspec.Struct):
    name: str | None = None


class Url(msgspec.Struct):
    resource: str | None = None


class Relation(msgspec.Struct):
    type: str | None = None
    url: Url | None = None


class Rating(msgspec.Struct):
    value: float | None = None
    votes: int | None = msgspec.field(name="votes-count", default=None)


def rating_columns(rating: Rating | None) -> dict[str, float | int | None]:
    """The rating and its votes, or neither: a rating without votes says nothing."""
    if rating is None or rating.value is None or not rating.votes or rating.votes < 0:
        return {"rating_value": None, "rating_votes": None}
    return {"rating_value": rating.value, "rating_votes": rating.votes}


class Artist(msgspec.Struct):
    id: str | None = None
    name: str | None = None
    sort_name: str | None = msgspec.field(name="sort-name", default=None)
    type: str | None = None
    country: str | None = None
    disambiguation: str | None = None
    area: Area | None = None
    begin_area: Area | None = msgspec.field(name="begin-area", default=None)
    life_span: LifeSpan | None = msgspec.field(name="life-span", default=None)
    aliases: list[Alias] | None = None
    tags: list[Tag] | None = None
    genres: list[Tag] | None = None
    relations: list[Relation] | None = None
    rating: Rating | None = None
    isnis: list[str] | None = None
    ipis: list[str] | None = None


DECODER = msgspec.json.Decoder(Artist)


def merged_tags(tags: list[Tag] | None, genres: list[Tag] | None) -> list[tuple[str, int, bool]]:
    """Union of ``tags`` and ``genres`` by name, flagging curated genres."""
    curated = {genre.name: genre.count or 0 for genre in genres or [] if genre.name}
    merged = {tag.name: tag.count or 0 for tag in tags or [] if tag.name}
    for name, votes in curated.items():
        merged.setdefault(name, votes)
    return [(name, votes, name in curated) for name, votes in merged.items()]


def convert(artist: Artist) -> dict[str, list[dict]] | None:
    if not artist.id or not artist.name:
        return None
    area, life = artist.area or Area(), artist.life_span or LifeSpan()
    begin_area = artist.begin_area or Area()
    links: dict[tuple[str, str], None] = {}
    for relation in artist.relations or []:
        resource = relation.url.resource if relation.url else None
        for kind, pattern in LINKS:
            match = pattern.search(resource or "")
            if match:
                links[(kind, match.group(1))] = None
        kind = TYPE_KINDS.get((relation.type or "").lower())
        if kind and resource:
            links[(kind, resource)] = None
    for kind, codes in (("isni", artist.isnis), ("ipi", artist.ipis)):
        for code in codes or []:
            if code:
                links[(kind, code)] = None
    aliases = dict.fromkeys(alias.name for alias in artist.aliases or [] if alias.name)
    return {
        "artists": [{
            "mbid": artist.id, "name": artist.name, "sort_name": artist.sort_name,
            "type": artist.type, "country": artist.country or None,
            "area_name": area.name, "area_iso": area.iso[0] if area.iso else None,
            "begin_area_name": begin_area.name,
            "begin_area_iso": begin_area.iso[0] if begin_area.iso else None,
            "begin_date": life.begin or None, "end_date": life.end or None,
            "ended": bool(life.ended), "disambiguation": artist.disambiguation or None,
            **rating_columns(artist.rating)}],
        "aliases": [{"mbid": artist.id, "alias": alias} for alias in aliases],
        "tags": [{"mbid": artist.id, "tag": tag, "votes": votes, "is_genre": is_genre}
                 for tag, votes, is_genre in merged_tags(artist.tags, artist.genres)],
        "links": [{"mbid": artist.id, "kind": kind, "external_id": external}
                  for kind, external in links],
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
    parser.add_argument("--dump", type=Path, default=Path("data/artist.tar.xz"))
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--batch-records", type=int, default=50_000)
    parser.add_argument("--xz-threads", type=int, default=0)
    args = parser.parse_args()
    run(args.dump, args.snapshot_dir, args.batch_records, args.xz_threads)


if __name__ == "__main__":
    main()
