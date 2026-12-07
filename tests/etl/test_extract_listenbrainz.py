from __future__ import annotations

import pyarrow.parquet as pq
import pytest

from src.etl import extract_listenbrainz
from src.etl.snapshot import part_paths
from tests.etl.test_streaming_tar import ROOT, make_tar_zst


def artist(mbid, count, name="Name"):
    item = {"listen_count": count, "artist_name": name}
    if mbid is not None:
        item["artist_mbid"] = mbid
    return item


def recording(mbid, release, count, artists=("a1",)):
    item = {"listen_count": count, "track_name": "Song", "artist_name": "Name",
            "artist_mbids": list(artists)}
    if mbid is not None:
        item["recording_mbid"] = mbid
    if release is not None:
        item["release_mbid"] = release
    return item


@pytest.fixture
def extract(tmp_path):
    def run_on(artists=(), recordings=()):
        dump = make_tar_zst(tmp_path / "stats.tar.zst", {
            f"{ROOT}/artists_all_time.jsonl": list(artists),
            f"{ROOT}/recordings_all_time.jsonl": list(recordings)})
        root = tmp_path / "snap"
        extract_listenbrainz.run(dump, root)

        def table(source):
            return [row for path in part_paths(root, source, "listens")
                    for row in pq.read_table(path).to_pylist()]
        return table(extract_listenbrainz.ARTIST_SOURCE), table(
            extract_listenbrainz.RECORDING_SOURCE)
    return run_on


def test_artists_and_recordings_become_contribution_rows(extract):
    artists, recordings = extract(
        artists=[{"user_id": 1, "data": [artist("a1", 5), artist("a2", 2)]},
                 {"user_id": 2, "data": [artist("a1", 7)]}],
        recordings=[{"user_id": 1, "data": [recording("r1", "rel1", 3)]},
                    {"user_id": 2, "data": [recording("r1", "rel1", 4),
                                            recording("r2", None, 1)]}])
    assert artists == [{"user_id": 1, "artist_mbid": "a1", "listen_count": 5},
                       {"user_id": 1, "artist_mbid": "a2", "listen_count": 2},
                       {"user_id": 2, "artist_mbid": "a1", "listen_count": 7}]
    assert recordings == [
        {"user_id": 1, "recording_mbid": "r1", "release_mbid": "rel1", "listen_count": 3},
        {"user_id": 2, "recording_mbid": "r1", "release_mbid": "rel1", "listen_count": 4},
        {"user_id": 2, "recording_mbid": "r2", "release_mbid": None, "listen_count": 1}]


def test_items_without_an_mbid_are_skipped(extract):
    artists, recordings = extract(
        artists=[{"user_id": 1, "data": [artist(None, 9), artist("", 9), artist("a1", 1)]}],
        recordings=[{"user_id": 1, "data": [recording(None, "rel1", 9),
                                            recording("r1", "rel1", 1)]}])
    assert [row["artist_mbid"] for row in artists] == ["a1"]
    assert [row["recording_mbid"] for row in recordings] == ["r1"]


def test_items_without_a_positive_count_are_skipped(extract):
    artists, _ = extract(artists=[{"user_id": 1, "data": [
        artist("a1", 0), artist("a2", None), artist("a3", -4), artist("a4", 1)]}])
    assert [row["artist_mbid"] for row in artists] == ["a4"]


def test_a_user_without_data_gives_no_rows(extract):
    artists, recordings = extract(artists=[{"user_id": 1}, {"user_id": 2, "data": None},
                                           {"user_id": 3, "data": []}],
                                  recordings=[{"user_id": 1, "data": []}])
    assert artists == [] and recordings == []


def test_both_sources_are_complete_when_the_run_ends(tmp_path, extract):
    extract(artists=[{"user_id": 1, "data": [artist("a1", 1)]}])
    for source in (extract_listenbrainz.ARTIST_SOURCE, extract_listenbrainz.RECORDING_SOURCE):
        assert (tmp_path / "snap" / source / "manifest.json").exists()
    assert extract_listenbrainz.ARTIST_SOURCE == "lb_artist"
    assert extract_listenbrainz.RECORDING_SOURCE == "lb_recording"
