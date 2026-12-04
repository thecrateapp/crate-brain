from __future__ import annotations

import json

import duckdb
import pyarrow.parquet as pq
import pytest

from src.etl import extract_local_library
from src.etl.aggregate_audio_features import build_peers, tempo_profile
from src.etl.extract_local_library import (LIBRARY_TRACKS_SQL, SCHEMAS, audio_rows, genre_rows,
                                           track_rows)
from src.etl.snapshot import SnapshotWriter, part_paths, read_manifest

PROFILE = {
    "artist_id": 1, "artist_mbid": "m", "track_count": 4, "tempo_profile": None,
    "mood_scores": {"sad": 0.7}, "rhythm_feel": ["Steady tempo"], "sonic_traits": [],
    "sonic_peers": ["B"], "mbid_collision": False,
}


@pytest.mark.parametrize("bpm,label", [
    (None, None), (94.9, "Slow (<95 BPM)"), (95, "Mid-tempo (95-125 BPM)"),
    (150, "Fast (125-150 BPM)"), (150.1, "High-speed (>150 BPM)")])
def test_tempo_profile(bpm, label):
    assert tempo_profile(bpm) == label


def test_peers_exclude_same_mbid_and_cap_at_five():
    rows = [(1, "A", 3, [1.0, 0.0], "mbid-a"), (2, "Duplicate Of A", 3, [1.0, 0.0], "mbid-a")]
    rows += [(n, f"Other {n}", 3, [1.0, n / 10], f"mbid-{n}") for n in range(3, 10)]
    peers = build_peers(rows)
    assert "Duplicate Of A" not in peers[1] and len(peers[1]) == 5
    assert peers[1][0] == "Other 3"


def test_genre_rows_count_artist_tags_and_split_album_genres():
    rows = genre_rows([(1, ["emo", "post-rock", " "]), (2, None)],
                      [(1, "Post-Punk, New Wave"), (1, "Post-Punk"), (2, "Funk / Soul; Jazz"), (1, " ")])
    assert {(r["local_id"], r["tag"], r["votes"]) for r in rows} == {
        (1, "emo", 1), (1, "post-rock", 1), (1, "Post-Punk", 2), (1, "New Wave", 1),
        (2, "Funk", 1), (2, "Soul", 1), (2, "Jazz", 1)}


def test_audio_rows_serialise_mood_scores():
    row = audio_rows([PROFILE])[0]
    assert json.loads(row["mood_scores_json"]) == {"sad": 0.7}
    assert (row["local_id"], row["mbid"], row["sonic_peers"]) == (1, "m", ["B"])


def _record(local_id, **fields):
    """One row of the library tracks query, as a dictionary cursor returns it."""
    names = ("title", "musicbrainz_trackid", "musicbrainz_albumid", "track_number",
             "disc_number", "duration", "genre", "bpm", "audio_key", "audio_scale", "energy",
             "mood_json", "danceability", "valence", "acousticness", "instrumentalness",
             "loudness", "dynamic_range", "audio_fingerprint", "album_name",
             "musicbrainz_releasegroupid", "artist_name", "artist_mbid", "artist_local_id",
             "artist_by_normalised_name", "album_release_mbid", "track_entity_uid")
    return {"id": local_id, **dict.fromkeys(names), "track_entity_uid": f"track-{local_id}",
            **fields}


def test_track_rows_carry_the_entity_uid():
    assert track_rows([_record(7, track_entity_uid=" ABC ")])[0]["entity_uid"] == "abc"


def test_a_track_without_entity_uid_is_refused():
    with pytest.raises(ValueError, match="entity_uid"):
        track_rows([_record(7, track_entity_uid=None)])


def test_track_rows_normalise_ids_and_serialise_moods():
    row = track_rows([_record(
        7, title="T", musicbrainz_trackid=" REC ", musicbrainz_albumid="  ",
        musicbrainz_releasegroupid="never-exported", album_name="Album", artist_name="A",
        artist_local_id=3, mood_json={"sad": 0.7}, audio_fingerprint=" FP ", bpm=120.0)])[0]
    assert set(row) == set(SCHEMAS["tracks"].names)
    assert (row["local_id"], row["artist_local_id"], row["recording_mbid"],
            row["release_mbid"]) == (7, 3, "rec", None)
    assert (row["title"], row["album"], row["artist"], row["bpm"]) == ("T", "Album", "A", 120.0)
    assert json.loads(row["mood_json"]) == {"sad": 0.7}
    assert row["audio_fingerprint"] == "FP"
    assert "never-exported" not in row.values()


@pytest.mark.parametrize("track,album,expected,from_album", [
    ("OWN", "ALBUM", "own", False), (None, " ALBUM ", "album", True),
    ("  ", "ALBUM", "album", True), (None, "  ", None, False), (None, None, None, False)])
def test_release_id_falls_back_to_the_album(track, album, expected, from_album):
    row = track_rows([_record(1, musicbrainz_albumid=track, album_release_mbid=album)])[0]
    assert (row["release_mbid"], row["release_mbid_from_album"]) == (expected, from_album)


_LIBRARY_TABLES = {
    "library_artists": "id BIGINT, name VARCHAR, mbid VARCHAR, entity_uid VARCHAR",
    "library_albums": ("id BIGINT, name VARCHAR, artist VARCHAR, genre VARCHAR, "
                       "musicbrainz_albumid VARCHAR, musicbrainz_releasegroupid VARCHAR"),
    "library_tracks": (
        "id BIGINT, album_id BIGINT, title VARCHAR, artist VARCHAR, albumartist VARCHAR, "
        "musicbrainz_trackid VARCHAR, musicbrainz_albumid VARCHAR, track_number BIGINT, "
        "disc_number BIGINT, duration DOUBLE, genre VARCHAR, bpm DOUBLE, audio_key VARCHAR, "
        "audio_scale VARCHAR, energy DOUBLE, mood_json VARCHAR, danceability DOUBLE, "
        "valence DOUBLE, acousticness DOUBLE, instrumentalness DOUBLE, loudness DOUBLE, "
        "dynamic_range DOUBLE, audio_fingerprint VARCHAR, analysis_completed_at TIMESTAMP, "
        "entity_uid VARCHAR"),
}


@pytest.fixture(scope="module")
def queried_tracks():
    """LIBRARY_TRACKS_SQL itself, run by DuckDB over a tiny library."""
    library = {
        "library_artists": [
            {"id": 1, "name": "Boris"}, {"id": 2, "name": "boris"},
            {"id": 3, "name": "Melvins", "mbid": "m3"}],
        "library_albums": [
            {"id": 10, "name": "Pink", "artist": "Boris", "genre": "Rock",
             "musicbrainz_albumid": "ALBUM-REL", "musicbrainz_releasegroupid": "library-rg"},
            {"id": 11, "name": "Houdini", "artist": "Melvins"}],
        "library_tracks": [
            {"id": 100, "album_id": 10, "title": "exact", "albumartist": "Boris"},
            {"id": 101, "album_id": 10, "title": "two", "albumartist": "BORIS",
             "musicbrainz_albumid": "OWN-REL"},
            {"id": 102, "album_id": 11, "title": "from album artist", "albumartist": ""},
            {"id": 103, "title": "fallback", "artist": " mELVINS "},
            {"id": 104, "album_id": 10, "title": "stranger", "albumartist": "Nobody"},
            {"id": 105, "album_id": 10, "title": "older", "albumartist": "Boris",
             "musicbrainz_trackid": "dup"},
            {"id": 106, "album_id": 11, "title": "newer", "albumartist": "Melvins",
             "musicbrainz_trackid": "dup", "analysis_completed_at": "2026-01-01 00:00:00"}],
    }
    db = duckdb.connect()
    db.execute("CREATE MACRO btrim(x) AS trim(x)")
    for table, columns in _LIBRARY_TABLES.items():
        db.execute(f"CREATE TABLE {table} ({columns})")
        for row in library[table]:
            if table != "library_albums":
                row = {**row, "entity_uid": f"uid-{row['id']}"}
            marks = ",".join("?" for _ in row)
            db.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({marks})",
                       list(row.values()))
    cursor = db.execute(LIBRARY_TRACKS_SQL)
    names = [column[0] for column in cursor.description]
    records = [dict(zip(names, values)) for values in cursor.fetchall()]
    db.close()
    return track_rows(records)


def test_query_exports_each_track_entity_uid(queried_tracks):
    assert {row["local_id"]: row["entity_uid"] for row in queried_tracks}[100] == "uid-100"


def test_query_gives_one_row_per_deduplicated_track(queried_tracks):
    assert [row["local_id"] for row in queried_tracks] == [100, 101, 102, 103, 104, 106]


def test_query_links_the_library_artist_by_name(queried_tracks):
    artists = {row["title"]: row["artist_local_id"] for row in queried_tracks}
    assert artists == {
        # The exact name wins although another artist differs only in case.
        "exact": 1,
        # Two candidates ignoring case, and no exact one.
        "two": None,
        "from album artist": 3,
        # The only artist with that name ignoring case and outer spaces.
        "fallback": 3,
        "stranger": None, "newer": 3}


def test_query_marks_the_links_made_ignoring_case_and_spaces(queried_tracks):
    marked = {row["title"]: row["artist_by_normalised_name"] for row in queried_tracks}
    assert marked == {"exact": False, "two": False, "from album artist": False,
                      "fallback": True, "stranger": False, "newer": False}


def test_query_takes_the_album_release_id_only_without_an_own_one(queried_tracks):
    releases = {row["title"]: (row["release_mbid"], row["release_mbid_from_album"])
                for row in queried_tracks}
    assert releases == {
        "exact": ("album-rel", True), "two": ("own-rel", False),
        "from album artist": (None, False), "fallback": (None, False),
        "stranger": ("album-rel", True), "newer": (None, False)}


def test_track_rows_keep_missing_values_null():
    row = track_rows([_record(1, audio_fingerprint=" ")])[0]
    assert (row["mood_json"], row["audio_fingerprint"], row["recording_mbid"]) == (None,) * 3


class _Cursor:
    def __init__(self, tracks):
        self.tracks, self.rows = tracks, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        if "duplicate_rank" in sql:
            self.rows = list(self.tracks)
        elif sql.startswith("SELECT id,name,mbid"):
            self.rows = [(3, "A", "M", "ES", None, "AU-3")]
        else:
            self.rows = []

    def fetchall(self):
        return self.rows

    def fetchmany(self, size):
        batch, self.rows = self.rows[:size], self.rows[size:]
        return batch


class _Connection(_Cursor):
    read_only = False

    def cursor(self, name=None, row_factory=None):
        return _Cursor(self.tracks)


def test_run_streams_tracks_into_the_snapshot(tmp_path, monkeypatch):
    records = [_record(n, title=f"T{n}", artist_name="A", artist_local_id=3)
               for n in range(1, 8)]
    connection = _Connection(records)
    monkeypatch.setattr(extract_local_library.psycopg, "connect", lambda dsn: connection)
    monkeypatch.setattr(extract_local_library, "compute_profiles", lambda pg: [])
    monkeypatch.setattr(extract_local_library, "TRACK_BATCH", 3)
    manifest = extract_local_library.run("unused", tmp_path)
    assert manifest["completed"] and connection.read_only
    paths = part_paths(tmp_path, "local_library", "tracks")
    assert len(paths) > 1
    assert [row["local_id"] for path in paths
            for row in pq.read_table(path).to_pylist()] == list(range(1, 8))
    artists = pq.read_table(part_paths(tmp_path, "local_library", "artists")[0]).to_pylist()
    assert [artist["entity_uid"] for artist in artists] == ["au-3"]


def test_empty_library_still_writes_a_tracks_part(tmp_path, monkeypatch):
    monkeypatch.setattr(extract_local_library.psycopg, "connect", lambda dsn: _Connection([]))
    monkeypatch.setattr(extract_local_library, "compute_profiles", lambda pg: [])
    extract_local_library.run("unused", tmp_path)
    assert pq.read_table(part_paths(tmp_path, "local_library", "tracks")[0]).num_rows == 0


class _BrokenCursor(_Cursor):
    """Delivers one batch of tracks, then fails."""

    def fetchmany(self, size):
        if len(self.rows) < len(self.tracks):
            raise self.error
        return super().fetchmany(size)


class _BrokenConnection(_Connection):
    def __init__(self, tracks, error):
        super().__init__(tracks)
        self.error = error

    def cursor(self, name=None, row_factory=None):
        cursor = _BrokenCursor(self.tracks)
        cursor.error = self.error
        return cursor


def _extract(root, monkeypatch, connection):
    monkeypatch.setattr(extract_local_library.psycopg, "connect", lambda dsn: connection)
    monkeypatch.setattr(extract_local_library, "compute_profiles", lambda pg: [])
    monkeypatch.setattr(extract_local_library, "TRACK_BATCH", 3)
    return extract_local_library.run("unused", root)


def _records(*ids):
    return [_record(n, title=f"T{n}", artist_name="A") for n in ids]


def _track_ids(root):
    return [row["local_id"] for path in part_paths(root, "local_library", "tracks")
            for row in pq.read_table(path).to_pylist()]


def _tree(root):
    """Every path under the source, with the content of the files."""
    source = root / "local_library"
    return {path.relative_to(source).as_posix(): path.read_bytes() if path.is_file() else None
            for path in source.rglob("*")}


def _cited(root):
    manifest = read_manifest(root, "local_library")
    return {name for names in manifest["parts"].values() for name in names}


def _parquet_files(root):
    return {name for name in _tree(root) if name.endswith(".parquet")}


@pytest.mark.parametrize("error", [ConnectionError("lost"), KeyboardInterrupt()])
def test_failed_re_extraction_keeps_the_previous_one(tmp_path, monkeypatch, error):
    _extract(tmp_path, monkeypatch, _Connection(_records(*range(1, 8))))
    before = _tree(tmp_path)
    with pytest.raises(type(error)):
        _extract(tmp_path, monkeypatch, _BrokenConnection(_records(*range(100, 110)), error))
    assert _tree(tmp_path) == before
    assert read_manifest(tmp_path, "local_library")["completed"]
    assert _track_ids(tmp_path) == list(range(1, 8))


def test_failed_first_extraction_leaves_no_source(tmp_path, monkeypatch):
    with pytest.raises(ConnectionError):
        _extract(tmp_path, monkeypatch,
                 _BrokenConnection(_records(*range(1, 8)), ConnectionError("lost")))
    assert not (tmp_path / "local_library").exists()


def test_completed_re_extraction_replaces_the_previous_one(tmp_path, monkeypatch):
    _extract(tmp_path, monkeypatch, _Connection(_records(*range(1, 8))))
    manifest = _extract(tmp_path, monkeypatch, _Connection(_records(11, 12)))
    assert manifest == read_manifest(tmp_path, "local_library")
    assert (manifest["source"], manifest["completed"]) == ("local_library", True)
    assert _track_ids(tmp_path) == [11, 12]
    assert _parquet_files(tmp_path) == _cited(tmp_path)
    assert len([path for path in (tmp_path / "local_library").iterdir() if path.is_dir()]) == 1


def test_replaces_an_extraction_written_in_place(tmp_path, monkeypatch):
    writer = SnapshotWriter(tmp_path, "local_library", None, SCHEMAS)
    writer.finish(1)
    _extract(tmp_path, monkeypatch, _Connection(_records(11)))
    assert _track_ids(tmp_path) == [11]
    assert _parquet_files(tmp_path) == _cited(tmp_path)
