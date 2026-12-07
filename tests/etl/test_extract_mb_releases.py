from __future__ import annotations

import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.etl.extract_mb_releases import RECORDING_COLUMNS, run
from src.etl.snapshot import SourceError, part_paths, read_manifest


@pytest.fixture
def extract(tmp_path, make_tar_xz):
    def run_on(lines):
        dump = make_tar_xz(tmp_path / "release.tar.xz", "mbdump/release", lines)
        root = tmp_path / "snap"
        run(dump, root)
        return lambda name: [row for path in part_paths(root, "mb_release", name)
                             for row in pq.read_table(path).to_pylist()]

    return run_on


def track(recording):
    return {"id": f"track-{recording}", "recording": {"id": recording}}


def test_release_fields(extract):
    table = extract([{"id": "r1", "status": "Official", "date": "1971-08-20", "country": "DE",
                      "release-group": {"id": "rg1"},
                      "label-info": [{"catalog-number": "UAS 29 211",
                                      "label": {"id": "l1", "name": "United Artists"}}],
                      "media": [{"tracks": [track("rec1")]}]}])
    assert table("releases") == [{"release_mbid": "r1", "rg_mbid": "rg1", "status": "Official",
                                  "date": "1971-08-20", "country": "DE", "track_count": 1}]
    assert table("labels") == [{"release_mbid": "r1", "label_mbid": "l1",
                                "label_name": "United Artists", "catalog_number": "UAS 29 211"}]
    assert table("tracks") == [{"release_mbid": "r1", "recording_mbid": "rec1",
                                **dict.fromkeys(RECORDING_COLUMNS)}]


def test_tracks_and_count_span_all_media(extract):
    table = extract([{"id": "r1", "media": [{"tracks": [track("a"), track("b")]},
                                            {"tracks": [track("c")]}]}])
    assert table("releases")[0]["track_count"] == 3 and len(table("tracks")) == 3
    assert [row["recording_mbid"] for row in table("tracks")] == ["a", "b", "c"]


def test_pregap_and_data_tracks_are_ignored(extract):
    table = extract([{"id": "r1", "media": [{"pregap": track("hidden"), "tracks": [track("a")],
                                             "data-tracks": [track("video")]}]}])
    assert table("releases")[0]["track_count"] == 1
    assert [row["recording_mbid"] for row in table("tracks")] == ["a"]


def test_release_without_label_info_or_media(extract):
    table = extract([{"id": "r1"}])
    assert (table("releases")[0]["track_count"], table("labels"), table("tracks")) == (0, [], [])


def test_null_and_empty_fields_do_not_fail(extract):
    table = extract([
        {"id": "r1", "status": None, "date": "", "country": None, "release-group": None,
         "label-info": None, "media": None},
        {"id": "r2", "media": [{"format": "Vinyl"}, {"tracks": None},
                               {"tracks": [{"recording": None}, {}]}],
         "label-info": [{"label": None, "catalog-number": None}]},
    ])
    first, second = table("releases")
    assert first == {"release_mbid": "r1", "rg_mbid": None, "status": None, "date": None,
                     "country": None, "track_count": 0}
    # A track without a recording is still listed on the edition, but links nothing.
    assert (second["track_count"], table("tracks"), table("labels")) == (2, [], [])


def test_catalog_number_without_label_gives_no_row(extract):
    table = extract([{"id": "r1", "label-info": [
        {"catalog-number": "X-1"},
        {"label": None, "catalog-number": "X-2"},
        {"label": {"id": "l1", "name": "Spoon"}, "catalog-number": None},
        {"label": {"id": "l1", "name": "Spoon"}, "catalog-number": "SPOON 6"},
    ]}])
    assert [(row["label_mbid"], row["catalog_number"]) for row in table("labels")] == [
        ("l1", None), ("l1", "SPOON 6")]


def test_record_without_id_is_an_error(tmp_path, make_tar_xz):
    dump = make_tar_xz(tmp_path / "release.tar.xz", "mbdump/release", [{"status": "Official"}])
    with pytest.raises(SourceError):
        run(dump, tmp_path / "snap")
    assert read_manifest(tmp_path / "snap", "mb_release")["error_positions"] == [1]


def test_empty_tables_keep_their_schema(tmp_path, make_tar_xz):
    dump = make_tar_xz(tmp_path / "release.tar.xz", "mbdump/release", [{"id": "r1"}])
    run(dump, tmp_path / "snap")
    paths = part_paths(tmp_path / "snap", "mb_release", "tracks")
    assert pq.read_table(paths[0]).schema.names == ["release_mbid", "recording_mbid",
                                                    *RECORDING_COLUMNS]
    releases = pq.read_table(part_paths(tmp_path / "snap", "mb_release", "releases")[0])
    assert releases.schema.field("track_count").type == pa.int64()


def credit(name, artist_id, join=""):
    return {"name": name, "joinphrase": join, "artist": {"id": artist_id, "name": name}}


def detailed(recording, title="Song", position=1, length=200_000, **recording_fields):
    return {"id": f"track-{recording}", "title": title, "position": position, "length": length,
            "recording": {"id": recording, "title": title, "length": length,
                          **recording_fields}}


def test_tracks_carry_title_position_length_and_credit(extract):
    table = extract([{"id": "r1", "media": [{"position": 2, "tracks": [detailed(
        "rec1", title="Heart and Soul", position=3, length=312_000,
        **{"artist-credit": [credit("Joy Division", "a1")]})]}]}])
    assert table("tracks") == [{
        "release_mbid": "r1", "recording_mbid": "rec1", "medium_position": 2, "position": 3,
        "track_title": "Heart and Soul", "recording_title": "Heart and Soul", "length_ms": 312_000,
        "artist_credit_name": "Joy Division", "artist_mbid": "a1", "work_mbid": None,
        "tags_json": None}]


def test_recording_credit_wins_over_release_credit(extract):
    table = extract([{"id": "r1", "artist-credit": [credit("Various Artists", "va")],
                      "media": [{"tracks": [{
                          **detailed("rec1", **{"artist-credit": [
                              credit("Cat Power", "a1", " & "), credit("Eddie Vedder", "a2")]}),
                          "artist-credit": [credit("Someone Else", "a9")]}]}]}])
    row, = table("tracks")
    assert (row["artist_credit_name"], row["artist_mbid"]) == ("Cat Power & Eddie Vedder", "a1")


def test_track_credit_is_the_fallback_when_the_recording_has_none(extract):
    table = extract([{"id": "r1", "media": [{"tracks": [{
        **detailed("rec1"), "artist-credit": [credit("Track Artist", "a9")]}]}]}])
    row, = table("tracks")
    assert (row["artist_credit_name"], row["artist_mbid"]) == ("Track Artist", "a9")


def test_track_without_credit_or_length_keeps_nulls(extract):
    table = extract([{"id": "r1", "media": [{"tracks": [
        {"id": "t", "recording": {"id": "rec1", "length": None}}]}]}])
    assert table("tracks") == [{"release_mbid": "r1", "recording_mbid": "rec1",
                                **dict.fromkeys(RECORDING_COLUMNS)}]


def test_media_positions_and_track_positions_are_the_dump_ones(extract):
    table = extract([{"id": "r1", "media": [
        {"position": 1, "tracks": [detailed("a", position=1), detailed("b", position=2)]},
        {"position": 2, "tracks": [detailed("c", position=1)]}]}])
    assert [(row["recording_mbid"], row["medium_position"], row["position"])
            for row in table("tracks")] == [("a", 1, 1), ("b", 1, 2), ("c", 2, 1)]


def test_tags_and_genres_merge_into_tags_json(extract):
    table = extract([{"id": "r1", "media": [{"tracks": [detailed(
        "rec1", tags=[{"name": "post-punk", "count": 3}, {"name": "live", "count": 1}],
        genres=[{"name": "post-punk", "count": 2}])]}]}])
    row, = table("tracks")
    assert json.loads(row["tags_json"]) == [["post-punk", 3, False], ["live", 1, False],
                                            ["post-punk", 2, True]]


def test_work_mbid_is_the_first_performance_relation(extract):
    table = extract([{"id": "r1", "media": [{"tracks": [detailed("rec1", relations=[
        {"type": "producer", "target-type": "artist", "artist": {"id": "p"}},
        {"type": "performance", "target-type": "work", "work": {"id": "w1"}},
        {"type": "performance", "target-type": "work", "work": {"id": "w2"}}])]}]}])
    assert table("tracks")[0]["work_mbid"] == "w1"


def test_max_records_stops_early(tmp_path, make_tar_xz):
    dump = make_tar_xz(tmp_path / "release.tar.xz", "mbdump/release",
                       [{"id": f"r{n}", "media": [{"tracks": [track(f"rec{n}")]}]}
                        for n in range(5)])
    run(dump, tmp_path / "snap", max_records=2)
    rows = [row for path in part_paths(tmp_path / "snap", "mb_release", "releases")
            for row in pq.read_table(path).to_pylist()]
    assert [row["release_mbid"] for row in rows] == ["r0", "r1"]
