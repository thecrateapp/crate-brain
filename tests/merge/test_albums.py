from __future__ import annotations

import json
from datetime import date

import pyarrow.parquet as pq
import pytest

from src.dataset.schema import AlbumProfile
from src.merge import build_canonical
from src.merge.albums import build_album, iter_albums
from src.merge.evidence import SPECIAL_MBIDS
from src.merge.taxonomy import Taxonomy
from tests.merge.conftest import NO_LABEL_MBID, build_root, release_tables


def _group(rg, title, year=None, primary="Album"):
    return {"rg_mbid": rg, "title": title, "primary_type": primary, "secondary_types": [],
            "first_release_date": year}


def _release(release, rg, status="Official", day=None, tracks=10, country=None):
    return {"release_mbid": release, "rg_mbid": rg, "status": status, "date": day,
            "country": country, "track_count": tracks}


def album_tables() -> dict[str, dict[str, list[dict]]]:
    """Release tables plus album titles, dated editions and a few edge cases.

    rg1 has three official releases (one undated) and a dated bootleg, and rock tags
    that outweigh jazz below the genre threshold; "many" has
    25 official releases; "boot" only a bootleg; "compilation" is credited first to
    Various Artists; "untagged" belongs to A, which has artist tags; "duet" credits
    B before A; "nameless" has no title; "dropped" credits no artist at all;
    "partial" mixes year, month and day dates; "late" has 20 dated editions in 1990
    plus one dated only "1990". Same-day editions: in "tietrack" the smaller MBID has
    no tracklist, in "tielabel" no label; in "midnights" one edition differs in tracks
    and label from two that agree; in "labelvote" two of three share a label set.
    """
    tables = release_tables()
    groups = tables["mb_release_group"]
    titles = {"rg1": "Who's Next", "rg2": "Live Single", "rg3": "Three", "rg4": "Four",
              "rgB": "Bootleg Only", "rgS": "Self Made", "rgV": "Various Hits"}
    for group in groups["release_groups"]:
        group["title"] = titles[group["rg_mbid"]]
    groups["release_groups"] += [
        _group("many", "Many Editions", "1980"), _group("boot", "Bootleg", "1999"),
        _group("compilation", "Various Gold", "1990"), _group("untagged", "Untagged", "1985"),
        _group("duet", "Duet", "2000"), _group("nameless", None, "2001"),
        _group("dropped", "Dropped", "2002"), _group("partial", "Partial Dates", "1972"),
        _group("late", "Late Year", "1990"),
        *(_group(rg, rg.title(), "2022-10-21")
          for rg in ("tietrack", "tielabel", "midnights", "labelvote"))]
    groups["credits"] += [{"rg_mbid": rg, "artist_mbid": artist} for rg, artist in (
        ("partial", "A"), ("late", "A"), ("many", "A"), ("boot", "A"),
        ("compilation", SPECIAL_MBIDS[0]), ("compilation", "A"), ("untagged", "A"),
        ("duet", "B"), ("duet", "A"), ("nameless", "A"), ("tietrack", "A"),
        ("tielabel", "A"), ("midnights", "A"), ("labelvote", "A"))]
    for tag in groups["tags"]:
        if tag["rg_mbid"] == "rg1":
            tag["votes"] = 9
    groups["tags"] += [
        {"rg_mbid": "rg1", "tag": "jazz", "votes": 1, "is_genre": True},
        {"rg_mbid": "rg1", "tag": "seen live", "votes": 2, "is_genre": False},
        {"rg_mbid": "rg1", "tag": "awful", "votes": -3, "is_genre": False},
        {"rg_mbid": "many", "tag": "rock", "votes": 1, "is_genre": True}]
    groups["links"] = [{"rg_mbid": "rg1", "discogs_master_id": 10},
                       {"rg_mbid": "rg3", "discogs_master_id": 31},
                       {"rg_mbid": "rg3", "discogs_master_id": 32}]
    releases = tables["mb_release"]
    for release in releases["releases"]:
        release.update({"r1": {"date": "1971-08-20", "country": "GB", "track_count": 9},
                        "r1b": {"date": None, "track_count": 0}}.get(release["release_mbid"], {}))
    releases["releases"] += [
        _release("r1c", "rg1", day="1971", tracks=8, country="US"),
        _release("r1x", "rg1", "Bootleg", day="1970"),
        _release("bootr", "boot", "Bootleg", day="1999"),
        _release("compr", "compilation", day="1990"),
        _release("untr", "untagged", day="1985"),
        _release("duetr", "duet", day="2000"),
        *(_release(f"m{n:02d}", "many", day=f"19{80 + n}") for n in range(25)),
        *(_release(release, "partial", day=day) for release, day in (
            ("p1", "1972-03"), ("p2", "1972"), ("p3", "1972-03-05"), ("p4", "1973-01-01"),
            ("p5", None), ("p0", "1972-03"))),
        _release("late0", "late", day="1990"),
        *(_release(f"late{n:02d}", "late", day=f"1990-01-{n:02d}") for n in range(1, 21)),
        *(_release(release, rg, day="2022-10-21", tracks=tracks) for release, rg, tracks in (
            ("t0", "tietrack", 0), ("t1", "tietrack", 10),
            ("u0", "tielabel", 10), ("u1", "tielabel", 10),
            ("v0", "midnights", 20), ("v1", "midnights", 13), ("v2", "midnights", 13),
            ("w0", "labelvote", 10), ("w1", "labelvote", 10), ("w2", "labelvote", 10)))]
    releases["labels"] += [
        {"release_mbid": release, "label_mbid": None, "label_name": name}
        for release, name in (("t0", "X"), ("t1", "X"), ("u1", "X"), ("v0", "Taylor Swift"),
                              ("v1", "Republic"), ("v2", "Republic"), ("w0", "X"),
                              ("w1", "Y"), ("w1", "Z"), ("w2", "Z"), ("w2", "Y"))]
    releases["labels"] += [
        {"release_mbid": "r1c", "label_mbid": "L-TR", "label_name": "Track Record"},
        {"release_mbid": "r1c", "label_mbid": None, "label_name": "Not On Label"},
        {"release_mbid": "r1c", "label_mbid": NO_LABEL_MBID, "label_name": "[no label]"},
        {"release_mbid": "r1c", "label_mbid": "L-DE", "label_name": "Decca"},
        {"release_mbid": "r1c", "label_mbid": "L-TR", "label_name": "Track Record"}]
    return tables


@pytest.fixture(scope="module")
def albums(tmp_path_factory):
    root = build_root(tmp_path_factory.mktemp("albums") / "snap", album_tables())
    taxonomy = Taxonomy()
    built = {}
    for ev in iter_albums(root, root / "work.duckdb"):
        built[ev.rg_mbid] = build_album(ev, taxonomy)
    return built


@pytest.fixture
def album_for(albums):
    return lambda rg: albums[rg][0]


def test_editions_sorted_with_undated_last(album_for):
    assert [e.release_date for e in album_for("rg1").editions] == ["1971-08-20", "1971", None]


def test_partial_dates_sort_at_the_end_of_their_period(album_for):
    editions = album_for("partial").editions
    assert [(e.release_mbid, e.release_date) for e in editions] == [
        ("p3", "1972-03-05"), ("p0", "1972-03"), ("p1", "1972-03"), ("p2", "1972"),
        ("p4", "1973-01-01"), ("p5", None)]


def test_editions_capped_at_twenty(album_for):
    assert len(album_for("many").editions) == 20


def test_same_day_edition_with_a_tracklist_comes_first(albums):
    profile, facets = albums["tietrack"]
    assert [e.release_mbid for e in profile.editions] == ["t1", "t0"]
    assert profile.track_count == 10 and facets["track_count"]["confidence"] == "high"


def test_same_day_edition_with_labels_comes_first(albums):
    profile, facets = albums["tielabel"]
    assert [e.release_mbid for e in profile.editions] == ["u1", "u0"]
    assert profile.editions[0].labels == ["X"] and facets["labels"]["confidence"] == "medium"


def test_most_frequent_track_count_and_labels_win_a_tie(albums):
    profile, facets = albums["midnights"]
    assert profile.editions[0].release_mbid == "v1"
    assert (profile.track_count, profile.editions[0].labels) == (13, ["Republic"])
    # The tied editions still disagree: both facets lose a step of confidence.
    assert facets["track_count"]["confidence"] == "medium"
    assert facets["labels"]["confidence"] == "low"


def test_label_sets_are_compared_regardless_of_order(albums):
    profile, facets = albums["labelvote"]
    assert profile.editions[0].release_mbid == "w1"
    assert profile.editions[0].labels == ["Y", "Z"]
    assert facets["labels"]["confidence"] == "low"
    assert facets["track_count"]["confidence"] == "high"


def test_cap_applies_after_the_order(album_for):
    dates = [e.release_date for e in album_for("late").editions]
    assert len(dates) == 20 and "1990" not in dates


def test_group_without_official_release_is_low(album_for):
    assert album_for("boot").editions == [] and album_for("boot").confidence == "low"


def test_various_artists_compilation_is_skipped(albums):
    assert "compilation" not in albums


def test_genres_are_not_inherited_from_artist(album_for):
    assert album_for("untagged").genres == []


def test_profiles_follow_the_contract(albums):
    for profile, _ in albums.values():
        AlbumProfile.model_validate(profile.model_dump())


def test_identity_title_and_types(album_for):
    album = album_for("rg1")
    assert (album.entity_id, album.release_group_mbid, album.album) == ("rg1", "rg1", "Who's Next")
    assert (album.artist, album.artist_mbid) == ("Artist A", "A")
    assert (album.primary_type, album.secondary_types) == ("Album", [])
    assert album_for("rg2").secondary_types == ["Live"]


def test_artist_is_the_first_credit_not_the_smallest_mbid(album_for):
    assert album_for("duet").artist_mbid == "B"


def test_groups_without_title_or_credit_are_skipped(albums):
    assert "nameless" not in albums and "dropped" not in albums


def test_genres_from_own_tags_with_the_artist_threshold(albums):
    profile, facets = albums["rg1"]
    assert profile.genres == ["rock"]
    assert facets["genres"] == {"sources": ["musicbrainz_release_group"], "confidence": "medium"}


def test_raw_genres_are_positive_tags_by_votes(album_for):
    assert album_for("rg1").raw_genres == ["rock", "seen live", "jazz"]


def test_raw_genres_capped_at_twenty(tmp_path):
    tables = album_tables()
    tables["mb_release_group"]["tags"] += [
        {"rg_mbid": "untagged", "tag": f"tag {n:02d}", "votes": 1, "is_genre": False}
        for n in range(25)]
    root = build_root(tmp_path / "tags", tables)
    found = {ev.rg_mbid: ev for ev in iter_albums(root, tmp_path / "w.duckdb")}
    assert len(build_album(found["untagged"], Taxonomy())[0].raw_genres) == 20


def test_edition_fields_and_labels(album_for):
    first, second = album_for("rg1").editions[:2]
    assert (first.release_mbid, first.country, first.discogs_master_id) == ("r1", "GB", "10")
    assert first.labels == ["United Artists"]
    assert (second.release_mbid, second.country) == ("r1c", "US")
    assert second.labels == ["Track Record", "Decca"]


def test_master_id_only_when_a_single_master_is_linked(album_for):
    assert album_for("rg3").editions[0].discogs_master_id is None


def test_track_count_is_that_of_the_first_official_edition(album_for):
    assert album_for("rg1").track_count == 9
    assert album_for("boot").track_count is None


def test_release_without_tracklist_gives_no_track_count(tmp_path):
    tables = album_tables()
    tables["mb_release"]["releases"] = [
        {**release, "track_count": 0} if release["release_mbid"] == "r1" else release
        for release in tables["mb_release"]["releases"]]
    root = build_root(tmp_path / "empty", tables)
    found = {ev.rg_mbid: ev for ev in iter_albums(root, tmp_path / "w.duckdb")}
    assert build_album(found["rg1"], Taxonomy())[0].track_count is None


@pytest.mark.parametrize("rg,confidence", [("rg1", "high"), ("untagged", "medium"),
                                           ("boot", "low")])
def test_confidence_needs_genres_and_an_official_release(album_for, rg, confidence):
    assert album_for(rg).confidence == confidence


def test_tagged_group_without_official_release_is_medium(tmp_path):
    tables = album_tables()
    tables["mb_release_group"]["tags"].append(
        {"rg_mbid": "boot", "tag": "rock", "votes": 2, "is_genre": True})
    root = build_root(tmp_path / "tagged", tables)
    found = {ev.rg_mbid: ev for ev in iter_albums(root, tmp_path / "w.duckdb")}
    profile, _ = build_album(found["boot"], Taxonomy())
    assert (profile.genres, profile.editions, profile.confidence) == (["rock"], [], "medium")


def test_facets_carry_first_date_decade_and_label_provenance(albums):
    _, facets = albums["rg1"]
    assert facets["decade"] == {"sources": ["musicbrainz_release_group"], "confidence": "high"}
    assert facets["labels"] == {"sources": ["musicbrainz_release"], "confidence": "medium"}
    assert facets["editions"]["sources"] == ["musicbrainz_release"]
    assert facets["track_count"]["sources"] == ["musicbrainz_release"]


def test_facets_are_empty_without_evidence(albums):
    profile, facets = albums["boot"]
    assert set(facets) == {"decade"} and facets["decade"]["confidence"] == "low"
    assert profile.raw_genres == []


def test_without_release_source_albums_have_no_editions(tmp_path):
    tables = {k: v for k, v in album_tables().items() if k != "mb_release"}
    root = build_root(tmp_path / "norelease", tables)
    found = {ev.rg_mbid: ev for ev in iter_albums(root, tmp_path / "w.duckdb")}
    assert found["rg1"].official is None
    profile, _ = build_album(found["rg1"], Taxonomy())
    assert (profile.editions, profile.confidence) == ([], "medium")


def test_canonical_albums_parquet(tmp_path):
    root = build_root(tmp_path / "2026-12-03", album_tables())
    manifest = build_canonical.run(root, date(2026, 12, 3), labels=())
    table = pq.read_table(root / "canonical" / "albums.parquet")
    assert table.column_names == ["rg_mbid", "artist_mbid", "title_norm", "first_date",
                                  "official", "profile_json", "facets_json", "content_hash"]
    rows = {row["rg_mbid"]: row for row in table.to_pylist()}
    assert "compilation" not in rows and manifest["albums"] == len(rows)
    row = rows["rg1"]
    assert (row["artist_mbid"], row["title_norm"], row["first_date"], row["official"]) == (
        "A", "who s next", "1971", True)
    assert rows["boot"]["official"] is False
    AlbumProfile.model_validate_json(row["profile_json"])
    assert json.loads(row["facets_json"])["genres"]["confidence"] == "medium"
    assert manifest["albums_with_genres"] == sum(
        '"genres"' in r["facets_json"] for r in rows.values())
    assert not list((root / "canonical").glob("*.duckdb*"))
