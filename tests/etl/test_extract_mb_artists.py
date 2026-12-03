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
