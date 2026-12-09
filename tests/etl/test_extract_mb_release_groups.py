from __future__ import annotations

import pyarrow.parquet as pq
import pytest

from src.etl.extract_mb_release_groups import run
from src.etl.snapshot import part_paths


@pytest.fixture
def extract(tmp_path, make_tar_xz):
    def run_on(lines):
        dump = make_tar_xz(tmp_path / "release-group.tar.xz", "mbdump/release-group", lines)
        root = tmp_path / "snap"
        run(dump, root)
        return lambda name: [row for path in part_paths(root, "mb_release_group", name)
                             for row in pq.read_table(path).to_pylist()]

    return run_on


def credit(mbid):
    return {"artist": {"id": mbid, "name": mbid}}


def test_collaboration_credits_each_artist_once(extract):
    table = extract([{"id": "rg1", "artist-credit": [credit("a"), credit("b"), credit("a")]}])
    assert [(r["rg_mbid"], r["artist_mbid"]) for r in table("credits")] == [("rg1", "a"), ("rg1", "b")]


def test_missing_date_and_type_become_null(extract):
    table = extract([{"id": "rg1", "first-release-date": ""}])
    row = table("release_groups")[0]
    assert (row["first_release_date"], row["primary_type"], row["secondary_types"]) == (None, None, [])


def relation(kind, url):
    return {"type": kind, "url": {"resource": url}}


def test_release_group_title_and_discogs_master(extract):
    table = extract([{"id": "rg1", "title": "Tago Mago", "relations": [
        relation("discogs", "https://www.discogs.com/master/11329")]}])
    assert table("release_groups")[0]["title"] == "Tago Mago"
    assert table("links") == [{"rg_mbid": "rg1", "discogs_master_id": 11329}]


def test_only_distinct_discogs_masters_are_linked(extract):
    table = extract([{"id": "rg1", "title": "", "relations": [
        relation("discogs", "https://www.discogs.com/master/11329"),
        relation("discogs", "https://www.discogs.com/master/11329"),
        relation("discogs", "https://www.discogs.com/release/42"),
        relation("wikidata", "https://www.wikidata.org/wiki/Q1"),
        {"type": "part of", "url": None},
        {}]}])
    assert table("links") == [{"rg_mbid": "rg1", "discogs_master_id": 11329}]
    assert table("release_groups")[0]["title"] is None


def test_release_group_without_title_or_relations(extract):
    table = extract([{"id": "rg1", "title": None, "relations": None}])
    assert (table("release_groups")[0]["title"], table("links")) == (None, [])


def test_types_dates_and_tags(extract):
    table = extract([{"id": "rg1", "primary-type": "Album", "secondary-types": ["Live"],
                      "first-release-date": "1971-04-23",
                      "tags": [{"name": "rock", "count": 3}], "genres": [{"name": "rock", "count": 3}]}])
    row = table("release_groups")[0]
    assert (row["primary_type"], row["secondary_types"], row["first_release_date"]) == (
        "Album", ["Live"], "1971-04-23")
    assert table("tags") == [{"rg_mbid": "rg1", "tag": "rock", "votes": 3, "is_genre": True}]


def test_rating_is_kept_with_its_votes(extract):
    table = extract([{"id": "rg1", "rating": {"value": 4.2, "votes-count": 7}}])
    row = table("release_groups")[0]
    assert (row["rating_value"], row["rating_votes"]) == (4.2, 7)


def test_a_rating_with_zero_votes_gives_no_signal(extract):
    table = extract([{"id": "rg1", "rating": {"value": None, "votes-count": 0}},
                     {"id": "rg2", "rating": {"value": 5.0, "votes-count": 0}}, {"id": "rg3"}])
    rows = {r["rg_mbid"]: (r["rating_value"], r["rating_votes"])
            for r in table("release_groups")}
    assert rows == {"rg1": (None, None), "rg2": (None, None), "rg3": (None, None)}
