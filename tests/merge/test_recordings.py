from __future__ import annotations

import json

import pyarrow.parquet as pq
import pytest

from src.etl.extract_mb_releases import RECORDING_COLUMNS
from src.etl.snapshot import part_paths
from src.merge.evidence import SPECIAL_MBIDS
from src.merge.recordings import (OUTPUT_COLUMNS, has_recording_details, iter_recordings,
                                  last_counts)
from src.merge.taxonomy import Taxonomy
from tests.merge.conftest import build_root, sample_tables

VARIOUS = SPECIAL_MBIDS[0]


def _release(release, rg, status="Official", day=None, tracks=10):
    return {"release_mbid": release, "rg_mbid": rg, "status": status, "date": day,
            "country": None, "track_count": tracks}


def _track(release, recording, title="Song", artist="A", position=1, medium=1, length=200_000,
           tags=None):
    row = dict.fromkeys(RECORDING_COLUMNS)
    row.update(release_mbid=release, recording_mbid=recording, medium_position=medium,
               position=position, track_title=title, recording_title=title, length_ms=length,
               artist_credit_name=f"Artist {artist}" if artist else None, artist_mbid=artist,
               tags_json=json.dumps(tags) if tags else None)
    return row


def recording_tables(tracks, releases, with_details=True):
    tables = sample_tables()
    tables["mb_artist"]["artists"].append({"mbid": VARIOUS, "name": "Various Artists",
                                           "ended": False})
    tables["mb_release_group"]["release_groups"] = [
        {"rg_mbid": rg, "title": f"Album {rg}", "primary_type": "Album", "secondary_types": [],
         "first_release_date": None} for rg in ("rg1", "rg2", "rg3", "rgV")]
    tables["mb_release_group"]["credits"] = [
        {"rg_mbid": "rg1", "artist_mbid": "A"}, {"rg_mbid": "rg2", "artist_mbid": "A"},
        {"rg_mbid": "rg3", "artist_mbid": "B"}, {"rg_mbid": "rgV", "artist_mbid": VARIOUS}]
    tables["mb_release"] = {"releases": releases, "tracks": tracks, "labels": []}
    return tables


def build(tmp_path, tracks, releases, with_details=True):
    root = build_root(tmp_path / "snap", recording_tables(tracks, releases))
    if not with_details:
        # A snapshot extracted before the recording columns existed has only these two.
        for path in part_paths(root, "mb_release", "tracks"):
            old = pq.read_table(path).select(["release_mbid", "recording_mbid"])
            pq.write_table(old, path)
    return root


def rows(root, tmp_path):
    found = list(iter_recordings(root, tmp_path / "work.duckdb", Taxonomy()))
    return {row["recording_mbid"]: row for row in found}


def test_one_row_per_recording_on_an_official_release(tmp_path):
    root = build(tmp_path, [_track("r1", "rec1"), _track("r2", "rec1"), _track("r1", "rec2")],
                 [_release("r1", "rg1"), _release("r2", "rg2")])
    found = rows(root, tmp_path)
    assert sorted(found) == ["rec1", "rec2"]
    assert set(found["rec1"]) == set(OUTPUT_COLUMNS)


def test_the_oldest_official_release_is_the_representative(tmp_path):
    root = build(tmp_path, [_track("late", "rec1", position=7),
                            _track("early", "rec1", position=2, medium=3)],
                 [_release("late", "rg2", day="2001-05-01"), _release("early", "rg1", day="1999")])
    row = rows(root, tmp_path)["rec1"]
    assert (row["release_mbid"], row["rg_mbid"]) == ("early", "rg1")
    assert (row["track_number"], row["disc_number"]) == (2, 3)


def test_unofficial_only_recording_is_absent(tmp_path):
    root = build(tmp_path, [_track("boot", "rec1"), _track("promo", "rec2"),
                            _track("good", "rec3")],
                 [_release("boot", "rg1", status="Bootleg"),
                  _release("promo", "rg1", status="Promotion"), _release("good", "rg2")])
    assert sorted(rows(root, tmp_path)) == ["rec3"]


def test_recording_credit_beats_various_artists_release_credit(tmp_path):
    root = build(tmp_path, [_track("comp", "rec1", artist="B")], [_release("comp", "rgV")])
    assert rows(root, tmp_path)["rec1"]["artist_mbid"] == "B"


def test_placeholder_first_artist_drops_the_row_and_counts_it(tmp_path):
    root = build(tmp_path, [_track("r1", "rec1", artist=VARIOUS), _track("r1", "rec2")],
                 [_release("r1", "rg1")])
    assert sorted(rows(root, tmp_path)) == ["rec2"]
    assert last_counts(tmp_path / "work.duckdb")["recordings_dropped_no_artist"] == 1


def test_artist_unknown_to_mb_artist_drops_the_row(tmp_path):
    root = build(tmp_path, [_track("r1", "rec1", artist="ZZ"), _track("r1", "rec2", artist=None)],
                 [_release("r1", "rg1")])
    assert rows(root, tmp_path) == {}
    assert last_counts(tmp_path / "work.duckdb")["recordings_dropped_no_artist"] == 2


def test_recording_without_title_is_dropped(tmp_path):
    root = build(tmp_path, [_track("r1", "rec1", title=" "), _track("r1", "rec2", title=None)],
                 [_release("r1", "rg1")])
    assert rows(root, tmp_path) == {}
    assert last_counts(tmp_path / "work.duckdb")["recordings_dropped_no_title"] == 2


def test_appearances_count_release_groups_not_editions(tmp_path):
    root = build(tmp_path, [_track(release, "rec1") for release in ("a", "b", "c")],
                 [_release("a", "rg1"), _release("b", "rg1"), _release("c", "rg2")])
    assert rows(root, tmp_path)["rec1"]["appearances"] == 2


def test_partial_dates_sort_as_the_end_of_their_period(tmp_path):
    root = build(tmp_path, [_track("year", "rec1"), _track("day", "rec1")],
                 [_release("year", "rg1", day="1971"), _release("day", "rg2", day="1971-08-20")])
    assert rows(root, tmp_path)["rec1"]["release_mbid"] == "day"


def test_a_release_with_a_tracklist_beats_one_without_on_the_same_day(tmp_path):
    root = build(tmp_path, [_track("a-empty", "rec1"), _track("b-full", "rec1")],
                 [_release("a-empty", "rg1", day="1971", tracks=0),
                  _release("b-full", "rg2", day="1971")])
    assert rows(root, tmp_path)["rec1"]["release_mbid"] == "b-full"


def test_genres_come_only_from_the_recordings_own_tags(tmp_path):
    root = build(tmp_path, [_track("r1", "tagged", tags=[["rock", 4, True], ["noise", 0, False]]),
                            _track("r1", "plain")],
                 [_release("r1", "rg1")])
    found = rows(root, tmp_path)
    assert json.loads(found["tagged"]["genres_json"]) == ["rock"]
    # Artist A is tagged rock too; the plain recording must not inherit it.
    assert found["plain"]["genres_json"] is None


def test_title_norm_and_duration_come_from_the_recording(tmp_path):
    root = build(tmp_path, [_track("r1", "rec1", title="Smells Like Teen Spirit!", length=301_000),
                            _track("r1", "rec2", length=None)],
                 [_release("r1", "rg1")])
    found = rows(root, tmp_path)
    assert found["rec1"]["title"] == "Smells Like Teen Spirit!"
    assert found["rec1"]["title_norm"] == "smells like teen spirit"
    assert (found["rec1"]["length_ms"], found["rec2"]["length_ms"]) == (301_000, None)


def test_counts_cover_albums_and_durations(tmp_path):
    root = build(tmp_path, [_track("r1", "rec1"), _track("r1", "rec2", length=None),
                            _track("c", "rec3", artist="B")],
                 [_release("r1", "rg1"), _release("c", "rgV")])
    rows(root, tmp_path)
    counts = last_counts(tmp_path / "work.duckdb")
    # rgV is credited to Various Artists, so it publishes no album.
    assert counts == {"recordings": 3, "recordings_with_album": 2,
                      "recordings_with_duration": 2, "recordings_dropped_no_artist": 0,
                      "recordings_dropped_no_title": 0}


def test_snapshot_without_recording_details_gives_no_rows(tmp_path):
    root = build(tmp_path, [_track("r1", "rec1")], [_release("r1", "rg1")], with_details=False)
    assert not has_recording_details(root)
    assert rows(root, tmp_path) == {}
    assert last_counts(tmp_path / "work.duckdb")["recordings"] == 0


def test_a_snapshot_with_details_says_so(tmp_path):
    root = build(tmp_path, [_track("r1", "rec1")], [_release("r1", "rg1")])
    assert has_recording_details(root)


@pytest.mark.parametrize("slices", [1, 3])
def test_the_slice_count_does_not_change_the_rows(tmp_path, monkeypatch, slices):
    from src.merge import recordings
    monkeypatch.setattr(recordings, "PARTITIONS", slices)
    root = build(tmp_path, [_track("r1", f"rec{i}") for i in range(12)], [_release("r1", "rg1")])
    assert len(rows(root, tmp_path)) == 12
