from __future__ import annotations

from datetime import date

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.merge.featured_labels import FeaturedLabel
from src.merge.memberships import ALBUM_LABELS, RELEASE_YEARS, write_discography
from tests.merge.conftest import build_root

TODAY = date(2026, 12, 5)


def entry(facet, mbids, discogs_ids=()):
    return FeaturedLabel(facet=facet, mbids=mbids, discogs_ids=discogs_ids, aliases=(),
                         tag_match="anywhere", takes_genre=False, reviewed=True)


LABELS = (entry("alpha", ("L1",)), entry("beta", ("L2",), (77,)))

# group: MusicBrainz releases as (id, date, label, country, status)
MB = {
    "major": [("ma1", "1990-01-01", "L1", "ES", "Official"),
              ("ma2", "1990", "L1", "FR", "Official"),
              ("ma3", "1990-06", None, "US", "Official")],
    "minor": [("mi1", "1990", "L1", "ES", "Official"), ("mi2", "1990", None, None, "Official")],
    "re": [("re1", "1990", None, "US", "Official"), ("re2", "2005", "L1", "ES", "Official")],
    "undated": [("un1", None, "L1", "ES", "Official")],
    "dc": [("dc1", "1990", None, "US", "Official")],
    "unofficial": [("uo1", "1990", None, None, "Official")],
    "twomasters": [("tm1", "1990", None, None, "Official")],
    "early": [("ea1", "1990", "L1", "ES", "Official")],
    "shared": [("sh1", "1990", None, None, "Official")],
    "boot": [("bo1", "1990", "L1", "ES", "Bootleg")],
    "outside": [("ou1", "1990", "L1", "ES", "Official")],
}
MASTERS = {"dc": (1,), "unofficial": (2,), "twomasters": (3, 4), "early": (5,), "shared": (6,),
           "explicit": (7,)}
# Discogs releases as (id, master, year, label, unofficial)
DISCOGS = [(100, 1, 1990, 11, False), (200, 2, 1990, 11, True), (300, 3, 1990, 11, False),
           (400, 4, 1990, None, False), (500, 5, 1985, None, False), (600, 6, 1990, 12, False),
           (700, 7, 1990, 77, False)]
GROUPS = ("major", "minor", "re", "undated", "dc", "unofficial", "twomasters", "early", "shared",
          "explicit", "boot", "outside")


def tables():
    releases, mb_labels = [], []
    for group, rows in MB.items():
        for release, day, label, country, status in rows:
            releases.append({"release_mbid": release, "rg_mbid": group, "status": status,
                             "date": day, "country": country})
            if label:
                mb_labels.append({"release_mbid": release, "label_mbid": label,
                                  "label_name": label})
    return {
        "mb_artist": {"artists": [{"mbid": "A", "name": "Artist", "ended": False}]},
        "mb_release_group": {
            "release_groups": [{"rg_mbid": group, "title": group, "primary_type": "Album",
                                "secondary_types": []} for group in GROUPS],
            "links": [{"rg_mbid": group, "discogs_master_id": master}
                      for group, masters in MASTERS.items() for master in masters]},
        "mb_release": {"releases": releases, "labels": mb_labels},
        "mb_label": {"links": [{"mbid": "L1", "discogs_label_id": 11},
                               {"mbid": "L1", "discogs_label_id": 12},
                               {"mbid": "LX", "discogs_label_id": 12}]},
        "discogs_release": {
            "releases": [{"release_id": release, "master_id": master, "year": year,
                          "unofficial": unofficial}
                         for release, master, year, _, unofficial in DISCOGS],
            "labels": [{"release_id": release, "discogs_label_id": label, "name": f"D{label}"}
                       for release, _, _, label, _ in DISCOGS if label]},
    }


def write_albums(path, groups):
    pq.write_table(pa.table({"rg_mbid": list(groups), "artist_mbid": ["A"] * len(groups)}), path)
    return path


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    base = tmp_path_factory.mktemp("memberships")
    root = build_root(base / "snap", tables())
    albums = write_albums(base / "albums.parquet", [g for g in GROUPS if g != "outside"])
    out = base / "out"
    out.mkdir()
    counts = write_discography(root, albums, LABELS, out, TODAY)
    return root, albums, out, counts


def rows(out):
    return {row["rg_mbid"]: row for row in pq.read_table(out / "album_labels.parquet").to_pylist()}


def expect(slug, role, confidence, first_year, editions, total, sources, label_mbid, countries):
    return {"artist_mbid": "A", "slug": slug, "role": role, "confidence": confidence,
            "first_year": first_year, "first_year_editions": editions,
            "first_year_total": total, "sources": sources, "label_mbid": label_mbid,
            "countries": countries}


MBR, DCR = "musicbrainz_release", "discogs_release"


@pytest.mark.parametrize("group,expected", [
    ("major", expect("alpha", "original", "high", 1990, 2, 3, [MBR], "L1", ["ES", "FR"])),
    ("minor", expect("alpha", "original", "medium", 1990, 1, 2, [MBR], "L1", ["ES"])),
    ("re", expect("alpha", "reissue", "medium", 1990, 0, 1, [MBR], "L1", ["ES"])),
    ("undated", expect("alpha", "undated", "medium", None, 0, 0, [MBR], "L1", ["ES"])),
    ("dc", expect("alpha", "original", "low", 1990, 0, 1, [DCR], None, [])),
    ("early", expect("alpha", "reissue", "medium", 1985, 0, 0, [MBR], "L1", ["ES"])),
    ("explicit", expect("beta", "original", "low", 1990, 0, 0, [DCR], None, [])),
])
def test_the_relation_of_a_release_group_and_a_label(built, group, expected):
    row = rows(built[2])[group]
    assert {key: row[key] for key in expected} == expected


@pytest.mark.parametrize("group", ["unofficial", "twomasters", "shared", "boot", "outside"])
def test_no_relation(built, group):
    assert group not in rows(built[2])


def test_one_row_per_group_and_label_with_the_declared_schema(built):
    _, _, out, counts = built
    table = pq.read_table(out / "album_labels.parquet")
    assert table.schema.equals(ALBUM_LABELS)
    pairs = [(row["rg_mbid"], row["slug"]) for row in table.to_pylist()]
    assert len(pairs) == len(set(pairs)) == counts["album_labels"] == 7
    assert sorted(path.name for path in out.iterdir()) == [
        "album_labels.parquet", "release_years.parquet"]


def test_release_years_cover_official_dated_releases(built):
    _, _, out, counts = built
    table = pq.read_table(out / "release_years.parquet")
    assert table.schema.equals(RELEASE_YEARS)
    found = {row["release_mbid"]: row for row in table.to_pylist()}
    assert counts["release_years"] == len(found) == table.num_rows
    assert [(found[r]["rg_mbid"], found[r]["year"], found[r]["first_year"])
            for r in ("re1", "re2")] == [("re", 1990, 1990), ("re", 2005, 1990)]
    assert found["ea1"]["first_year"] == 1985
    assert not {"bo1", "un1", "ou1"} & set(found)


def test_release_years_can_be_skipped(built, tmp_path):
    root, albums, _, _ = built
    counts = write_discography(root, albums, LABELS, tmp_path, TODAY, release_years=False)
    assert counts == {"album_labels": 7, "release_years": 0}
    assert not (tmp_path / "release_years.parquet").exists()


def test_no_entries_give_no_memberships(built, tmp_path):
    root, albums, _, _ = built
    assert write_discography(root, albums, (), tmp_path, TODAY)["album_labels"] == 0
    assert pq.read_table(tmp_path / "album_labels.parquet").schema.equals(ALBUM_LABELS)


def test_a_snapshot_without_releases_gives_empty_files(tmp_path):
    content = {source: value for source, value in tables().items()
               if source not in ("mb_release", "discogs_release", "mb_label")}
    root = build_root(tmp_path / "snap", content)
    albums = write_albums(tmp_path / "albums.parquet", GROUPS)
    assert write_discography(root, albums, LABELS, tmp_path, TODAY) == {
        "album_labels": 0, "release_years": 0}
    for name, schema in (("album_labels", ALBUM_LABELS), ("release_years", RELEASE_YEARS)):
        assert pq.read_table(tmp_path / f"{name}.parquet").schema.equals(schema)
