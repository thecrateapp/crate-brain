from __future__ import annotations

import pyarrow.parquet as pq
import pytest

from src.etl.extract_mb_artists import run
from src.etl.snapshot import part_paths, read_manifest

BARE = "00000000-0000-0000-0000-00000000000a"


def artist(mbid=BARE, name="Bare", **extra):
    return {"id": mbid, "name": name, **extra}


@pytest.fixture
def extract(tmp_path, make_tar_xz):
    def run_on(lines):
        dump = make_tar_xz(tmp_path / "artist.tar.xz", "mbdump/artist", lines)
        root = tmp_path / "snap"
        manifest = run(dump, root)

        def table(name):
            return [row for path in part_paths(root, "mb_artist", name)
                    for row in pq.read_table(path).to_pylist()]

        return manifest, table

    return run_on


def test_artist_without_tags_or_area_is_kept(extract):
    _, table = extract([artist()])
    assert [a["mbid"] for a in table("artists")] == [BARE]


def test_area_dates_and_aliases(extract):
    _, table = extract([artist(
        type="Group", country="GB", area={"name": "United Kingdom", "iso-3166-1-codes": ["GB"]},
        **{"begin-area": {"name": "London"}, "life-span": {"begin": "1962", "end": "", "ended": False},
           "aliases": [{"name": "The Stones"}, {"name": "The Stones"}]})])
    row = table("artists")[0]
    assert (row["country"], row["area_iso"], row["begin_area_name"]) == ("GB", "GB", "London")
    assert (row["begin_date"], row["end_date"], row["ended"]) == ("1962", None, False)
    assert table("aliases") == [{"mbid": BARE, "alias": "The Stones"}]


def test_begin_area_keeps_its_iso_code(extract):
    _, table = extract([
        artist(mbid="country", **{"begin-area": {"name": "Russia", "iso-3166-1-codes": ["RU"]}}),
        artist(mbid="city", **{"begin-area": {"name": "London"}}),
        artist(mbid="nowhere")])
    rows = {row["mbid"]: row["begin_area_iso"] for row in table("artists")}
    assert rows == {"country": "RU", "city": None, "nowhere": None}


def test_null_collections_are_accepted(extract):
    manifest, table = extract([artist(**{"tags": None, "genres": None, "relations": None,
                                          "aliases": None, "area": None, "begin-area": None,
                                          "life-span": None})])
    assert manifest["errors"] == 0
    assert len(table("artists")) == 1 and table("tags") == []


def test_tags_and_genres_merge(extract):
    _, table = extract([artist(
        tags=[{"name": "rock", "count": 5}, {"name": "british", "count": 2}],
        genres=[{"name": "rock", "count": 5}])])
    rows = {(r["tag"], r["votes"], r["is_genre"]) for r in table("tags")}
    assert rows == {("rock", 5, True), ("british", 2, False)}


def test_discogs_and_wikidata_links(extract):
    urls = ["https://www.discogs.com/artist/20991", "https://www.wikidata.org/wiki/Q11036",
            "https://www.discogs.com/artist/20991", "https://www.discogs.com/label/5",
            "https://example.org/"]
    _, table = extract([artist(relations=[{"type": "x", "url": {"resource": u}} for u in urls])])
    links = sorted((r["kind"], r["external_id"]) for r in table("links"))
    assert links == [("discogs", "20991"), ("wikidata", "Q11036")]


def test_truncated_dump_leaves_source_incomplete(tmp_path, make_tar_xz):
    dump = make_tar_xz(tmp_path / "artist.tar.xz", "mbdump/artist",
                       [artist(mbid=f"id-{n}", name=f"Artist {n * 7919}") for n in range(3000)])
    data = dump.read_bytes()
    dump.write_bytes(data[: len(data) // 2])
    root = tmp_path / "snap"

    with pytest.raises(Exception):
        run(dump, root)
    assert not (read_manifest(root, "mb_artist") or {}).get("completed")


def test_bad_line_is_counted(extract):
    good = [artist(mbid=f"id-{n}") for n in range(2000)]
    manifest, table = extract(good + ["{not json"])
    assert manifest["errors"] == 1 and manifest["completed"] is True
    assert manifest["position"] == 2001
    assert len(table("artists")) == 2000


def link(kind, url):
    return {"type": kind, "url": {"resource": url}}


def test_rating_is_kept_with_its_votes(extract):
    _, table = extract([artist(rating={"value": 4.5, "votes-count": 12})])
    row = table("artists")[0]
    assert (row["rating_value"], row["rating_votes"]) == (4.5, 12)


def test_a_rating_with_zero_votes_gives_no_signal(extract):
    _, table = extract([
        artist(mbid="none", rating={"value": None, "votes-count": 0}),
        artist(mbid="empty", rating={"value": 3.0, "votes-count": 0}),
        artist(mbid="absent")])
    rows = {r["mbid"]: (r["rating_value"], r["rating_votes"]) for r in table("artists")}
    assert rows == {"none": (None, None), "empty": (None, None), "absent": (None, None)}


def test_streaming_links_become_external_ids(extract):
    _, table = extract([artist(relations=[
        link("streaming", "https://open.spotify.com/artist/1"),
        link("free streaming", "https://www.deezer.com/artist/2"),
        link("allmusic", "https://www.allmusic.com/artist/mn0000"),
        link("last.fm", "https://www.last.fm/music/Bare"),
        link("songkick", "https://www.songkick.com/artists/3"),
        link("IMDb", "https://www.imdb.com/name/nm1/"),
        link("official homepage", "https://bare.example/"),
        link("social network", "https://twitter.com/bare"),
        link("streaming", None)])])
    assert sorted((r["kind"], r["external_id"]) for r in table("links")) == [
        ("allmusic", "https://www.allmusic.com/artist/mn0000"),
        ("imdb", "https://www.imdb.com/name/nm1/"),
        ("lastfm", "https://www.last.fm/music/Bare"),
        ("official_homepage", "https://bare.example/"),
        ("songkick", "https://www.songkick.com/artists/3"),
        ("streaming", "https://open.spotify.com/artist/1"),
        ("streaming", "https://www.deezer.com/artist/2")]


def test_several_values_of_one_kind_are_kept_once_each(extract):
    _, table = extract([artist(relations=[
        link("streaming", "https://open.spotify.com/artist/1"),
        link("streaming", "https://open.spotify.com/artist/1"),
        link("streaming", "https://music.apple.com/artist/9")])])
    assert sorted(r["external_id"] for r in table("links")) == [
        "https://music.apple.com/artist/9", "https://open.spotify.com/artist/1"]


def test_isni_and_ipi_are_external_ids(extract):
    _, table = extract([artist(isnis=["0000000121", "0000000122"], ipis=["00012345678"])])
    assert sorted((r["kind"], r["external_id"]) for r in table("links")) == [
        ("ipi", "00012345678"), ("isni", "0000000121"), ("isni", "0000000122")]
