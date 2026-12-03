from __future__ import annotations

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.etl.extract_mb_releases import run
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
    assert table("tracks") == [{"release_mbid": "r1", "recording_mbid": "rec1"}]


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
    assert pq.read_table(paths[0]).schema.names == ["release_mbid", "recording_mbid"]
    releases = pq.read_table(part_paths(tmp_path / "snap", "mb_release", "releases")[0])
    assert releases.schema.field("track_count").type == pa.int64()
