"""Library track profiles: identity, release groups, genres and the canonical table."""
from __future__ import annotations

import hashlib
import json
from datetime import date

import pyarrow.parquet as pq
import pytest

from src.dataset.schema import TrackProfile
from src.etl.snapshot import SourceError
from src.merge import build_canonical
from src.merge.build_music_entity_profiles import TRACK_COLUMNS, iter_track_profiles
from src.merge.evidence import SPECIAL_MBIDS
from src.merge.tracks import iter_track_rows, iter_tracks
from tests.merge.conftest import build_root, sample_tables

FINGERPRINT = "AQADtMmSSlmS"
ARTIST_UID = "0b0e7d2c-0000-0000-0000-000000000001"
TRACK_UID = "0b0e7d2c-0000-0000-0000-000000000002"


def _track(local_id, recording_mbid, artist_local_id, **fields):
    return {"local_id": local_id, "recording_mbid": recording_mbid,
            "artist_local_id": artist_local_id, "title": f"Title {local_id}",
            "artist": "Library Name", **fields}


def track_tables() -> dict[str, dict[str, list[dict]]]:
    """Library artists 1 (MBID A), 3 (matches "Artist B" by name) and 4 (unknown)."""
    tables = sample_tables()
    tables["mb_release_group"]["tags"].append(
        {"rg_mbid": "rg1", "tag": "vaporwave", "votes": 1, "is_genre": True})
    library = tables["local_library"]
    library["artists"] += [{"local_id": 3, "name": "Artist B"},
                           {"local_id": 4, "name": "Nobody Known", "entity_uid": ARTIST_UID}]
    library["tracks"] = [
        _track(1, "rec1", 1, release_mbid="r1", title="Baba O'Riley", album="Who's Next",
               artist="Local A", track_number=1, disc_number=1, duration=300.5,
               genre="Vaporwave; Rock", bpm=117.0, audio_key="F", audio_scale="major",
               energy=0.8, mood_json=json.dumps({
                   "sad": 0.5, "dark": 0.9, "happy": 0.8, "party": 0.7, "relaxed": 0.6,
                   "aggressive": 0.49, "acoustic": 0.99, "electronic": 0.98}),
               danceability=0.5, valence=0.4, acousticness=0.1, instrumentalness=0.0,
               loudness=-9.5, dynamic_range=7.0, audio_fingerprint="other"),
        _track(2, "gone", 1, release_mbid="r-gone", album="Who's Next",
               mood_json='{"sad": 0.5, "party": 0.499, "acoustic": 0.9, "unknown": 0.9}'),
        _track(3, "matched", 3, release_mbid="r1", release_mbid_from_album=True,
               mood_json='["sad"]'),
        _track(4, "own", 4),
        _track(5, None, 1, audio_fingerprint=FINGERPRINT, album="Who's Next"),
        _track(6, None, 4, entity_uid=TRACK_UID),
        _track(7, "orphan", None),
        _track(8, "untitled", 1, title=""),
        _track(9, "rec1", 1, title="Second Copy"),
    ]
    return tables


@pytest.fixture(scope="module")
def track_root(tmp_path_factory):
    return build_root(tmp_path_factory.mktemp("tracks") / "snap", track_tables())


@pytest.fixture(scope="module")
def rows(track_root):
    return {profile.entity_id: (key, profile) for key, profile, _ in iter_track_rows(track_root)}


@pytest.fixture(scope="module")
def facets(track_root):
    return {profile.entity_id: found for _, profile, found in iter_track_rows(track_root)}


@pytest.fixture(scope="module")
def tracks(track_root):
    return {profile.entity_id: profile for profile in iter_tracks(track_root)}


def test_release_group_comes_from_release_id(tracks):
    assert tracks["rec1"].release_group_mbid == "rg1"


def test_unknown_release_is_still_published(tracks):
    assert tracks["gone"].release_group_mbid is None
    assert tracks["gone"].release_mbid == "r-gone"


def test_release_group_is_never_taken_from_the_album_title(tracks):
    track = tracks[f"fp:sha256:{hashlib.sha256(FINGERPRINT.encode()).hexdigest()}"]
    assert (track.album, track.release_mbid, track.release_group_mbid) == (
        "Who's Next", None, None)


def test_name_matched_artist_lowers_confidence(tracks):
    assert tracks["matched"].confidence == "low"
    assert tracks["matched"].artist_mbid == "B"


def test_artist_with_local_id_has_no_mbid(tracks, rows):
    assert tracks["own"].artist_mbid is None
    assert rows["own"][0] == f"local:{ARTIST_UID}"


def test_track_without_recording_or_fingerprint_is_keyed_by_entity_uid(tracks):
    assert tracks[f"local-track:{TRACK_UID}"].track == "Title 6"


def _forget_column(root, table, column):
    manifest = json.loads((root / "local_library" / "manifest.json").read_text())
    for part in manifest["parts"][table]:
        path = root / "local_library" / part
        pq.write_table(pq.read_table(path).drop_columns([column]), path)


@pytest.mark.parametrize("table", ["artists", "tracks"])
def test_library_without_entity_uid_stops_the_merge(tmp_path, table):
    root = build_root(tmp_path / "old", track_tables())
    _forget_column(root, table, "entity_uid")
    with pytest.raises(SourceError, match="re-extract"):
        list(iter_tracks(root))


def test_artist_key_is_the_local_identity(rows):
    assert {entity: key for entity, (key, _) in rows.items() if entity in
            ("rec1", "matched", "orphan")} == {"rec1": "A", "matched": "B", "orphan": None}
    assert rows["orphan"][1].artist_mbid is None


def test_confidence_follows_the_recording_and_artist_ids(tracks):
    assert tracks["rec1"].confidence == "high"
    assert tracks["own"].confidence == "medium"
    assert tracks[f"local-track:{TRACK_UID}"].confidence == "low"
    assert tracks[f"fp:sha256:{hashlib.sha256(FINGERPRINT.encode()).hexdigest()}"
                  ].confidence == "low"


def test_one_profile_per_entity_and_untitled_tracks_are_skipped(tracks, track_root):
    assert tracks["rec1"].track == "Baba O'Riley"
    assert "untitled" not in tracks
    assert len(list(iter_tracks(track_root))) == len(tracks) == 7


def test_profile_fields_come_from_the_library(tracks):
    track = tracks["rec1"]
    assert (track.recording_mbid, track.artist, track.artist_mbid, track.album) == (
        "rec1", "Local A", "A", "Who's Next")
    assert (track.track_number, track.disc_number, track.duration_seconds) == (1, 1, 300.5)
    assert (track.audio.bpm, track.audio.key, track.audio.scale) == (117.0, "F", "major")
    TrackProfile.model_validate(track.model_dump())


def test_moods_follow_the_artist_audio_rule(tracks):
    # At most four, strongest first; acoustic and electronic are not moods.
    assert tracks["rec1"].audio.moods == ["dark", "upbeat", "energetic", "relaxed"]
    # 0.5 is enough, less is not.
    assert tracks["gone"].audio.moods == ["melancholic"]


def test_moods_without_scores_are_not_published(tracks):
    assert tracks["matched"].audio.moods == []


def placeholder_tables() -> dict[str, dict[str, list[dict]]]:
    """Library artists carrying a fixed and a special purpose placeholder MBID."""
    tables = track_tables()
    tables["mb_artist"]["artists"].append(
        {"mbid": "TRAD", "name": "[traditional]", "ended": False,
         "disambiguation": "Special Purpose Artist"})
    library = tables["local_library"]
    library["artists"] += [{"local_id": 5, "name": "Various Artists", "mbid": SPECIAL_MBIDS[0]},
                           {"local_id": 6, "name": "[traditional]", "mbid": "TRAD"}]
    library["tracks"] = [
        _track(10, "various", 5, artist="Various Artists", release_mbid="r1"),
        _track(11, "trad", 6, artist="[traditional]"),
        _track(12, None, 5, artist="Various Artists"),
    ]
    return tables


def test_a_placeholder_artist_is_not_an_identity(tmp_path):
    root = build_root(tmp_path / "placeholders", placeholder_tables())
    found = {profile.entity_id: (key, profile.artist, profile.artist_mbid, profile.confidence,
                                 profile.release_group_mbid, "artist_mbid" in sourced)
             for key, profile, sourced in iter_track_rows(root)}
    assert found == {
        "various": (None, "Various Artists", None, "medium", "rg1", False),
        "trad": (None, "[traditional]", None, "medium", None, False),
        "local-track:uid-12": (None, "Various Artists", None, "low", None, False),
    }


def _source(confidence, *sources):
    return {"sources": list(sources), "confidence": confidence}


def test_facets_name_their_sources(facets):
    assert facets["rec1"] == {
        "artist_mbid": _source("high", "local_library"),
        "audio": _source("high", "local_audio"),
        "audio.moods": _source("high", "local_audio"),
        "genres": _source("medium", "local_library"),
        "release_group_mbid": _source("high", "musicbrainz_release", "track_release_id")}


def test_album_release_id_lowers_the_release_group_confidence(facets):
    assert facets["matched"]["release_group_mbid"] == _source(
        "medium", "musicbrainz_release", "album_release_id")


def test_name_match_is_a_source_of_the_artist(facets):
    assert facets["matched"]["artist_mbid"] == _source("low", "local_library", "name_match")


def normalised_link_tables() -> dict[str, dict[str, list[dict]]]:
    """Tracks linked to library artists ignoring case and outer spaces, and one exactly."""
    tables = track_tables()
    tables["local_library"]["tracks"] = [
        _track(20, "loose", 1, artist_by_normalised_name=True, release_mbid="r1",
               genre="Rock", bpm=100.0),
        _track(21, "exact", 1, artist_by_normalised_name=False),
        _track(22, "loose-local", 4, artist_by_normalised_name=True),
        _track(23, "loose-matched", 3, artist_by_normalised_name=True),
        _track(24, None, 1, artist_by_normalised_name=True),
    ]
    return tables


@pytest.fixture(scope="module")
def linked(tmp_path_factory):
    root = build_root(tmp_path_factory.mktemp("linked") / "snap", normalised_link_tables())
    return {profile.entity_id: (key, profile, found)
            for key, profile, found in iter_track_rows(root)}


def test_a_normalised_name_link_lowers_confidence(linked):
    assert {entity: (key, profile.artist_mbid, profile.confidence)
            for entity, (key, profile, _) in linked.items()} == {
        "loose": ("A", "A", "low"),
        "exact": ("A", "A", "high"),
        "loose-local": (f"local:{ARTIST_UID}", None, "low"),
        "loose-matched": ("B", "B", "low"),
        "local-track:uid-24": ("A", "A", "low"),
    }


def test_a_normalised_name_link_is_a_name_match_of_the_artist(linked):
    by_name = _source("low", "local_library", "name_match")
    assert linked["loose"][2]["artist_mbid"] == by_name
    assert linked["loose-matched"][2]["artist_mbid"] == by_name
    assert linked["exact"][2]["artist_mbid"] == _source("high", "local_library")
    assert "artist_mbid" not in linked["loose-local"][2]


def test_facets_that_do_not_use_the_artist_keep_their_confidence(linked):
    found = linked["loose"][2]
    assert found["genres"] == _source("medium", "local_library")
    assert found["audio"] == _source("high", "local_audio")
    assert found["release_group_mbid"] == _source(
        "high", "musicbrainz_release", "track_release_id")


def test_every_non_empty_facet_and_only_those_has_a_source(tracks, facets):
    for entity, profile in tracks.items():
        audio = profile.audio.model_dump()
        moods = audio.pop("moods")
        present = {"genres": profile.genres, "artist_mbid": profile.artist_mbid,
                   "release_group_mbid": profile.release_group_mbid, "audio.moods": moods,
                   "audio": any(value is not None for value in audio.values())}
        assert set(facets[entity]) == {name for name, value in present.items() if value}, entity
    assert facets["own"] == {}


def test_genres_use_the_catalog_taxonomy(tracks):
    # "vaporwave" is a genre only in the vocabulary built from the snapshot.
    assert tracks["rec1"].genres == ["vaporwave", "rock"]
    assert tracks["rec1"].raw_genres == ["Vaporwave; Rock"]


def test_track_without_evidence_stays_empty(tracks):
    track = tracks["own"]
    assert (track.genres, track.raw_genres, track.audio.moods) == ([], [], [])
    assert (track.audio.bpm, track.album, track.duration_seconds) == (None, None, None)


class _Postgres:
    """A server-side cursor over one row of ``TRACKS_SQL``."""

    def __init__(self, row):
        self.rows = [row]

    def cursor(self, name):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        pass

    def fetchmany(self, size):
        rows, self.rows = self.rows, []
        return rows


def test_entity_builder_keeps_its_own_rules():
    values = {"local_id": 9, "title": "T", "recording_mbid": "rec", "genre": "Rock",
              "release_group_mbid": "library-rg", "artist": "A", "artist_mbid": "A",
              "mood_json": {"sad": 0.9, "acoustic": 0.8, "party": 0.1, "happy": 0}}
    tags: set[str] = set()
    [profile] = iter_track_profiles(
        _Postgres(tuple(values.get(column) for column in TRACK_COLUMNS)), tags)
    assert (profile.entity_id, profile.release_group_mbid, profile.genres,
            profile.confidence, tags) == ("rec", "library-rg", ["rock"], "high", {"Rock"})
    # Unlike the catalog tracks: any positive score, acoustic included.
    assert profile.audio.moods == ["melancholic", "acoustic", "energetic"]


def test_without_release_source_tracks_have_no_release_group(tmp_path):
    tables = {k: v for k, v in track_tables().items() if k != "mb_release"}
    root = build_root(tmp_path / "norelease", tables)
    assert {p.release_group_mbid for p in iter_tracks(root)} == {None}


def _forget_tracks(root):
    manifest = root / "local_library" / "manifest.json"
    data = json.loads(manifest.read_text())
    del data["parts"]["tracks"]
    manifest.write_text(json.dumps(data))


def test_library_extracted_before_tracks_is_a_clear_error(tmp_path):
    root = build_root(tmp_path / "old", track_tables())
    _forget_tracks(root)
    with pytest.raises(SourceError, match="re-extract local_library"):
        list(iter_tracks(root))


def test_canonical_build_rejects_an_old_library_before_writing(tmp_path):
    root = build_root(tmp_path / "2026-12-03", track_tables())
    build_canonical.run(root, date(2026, 12, 3), labels=())
    _forget_tracks(root)
    with pytest.raises(SourceError, match="re-extract local_library"):
        build_canonical.run(root, date(2026, 12, 3), labels=())
    assert (root / "canonical" / "manifest.json").exists()


def test_canonical_tracks_parquet(tmp_path):
    root = build_root(tmp_path / "2026-12-03", track_tables())
    manifest = build_canonical.run(root, date(2026, 12, 3), labels=())
    table = pq.read_table(root / "canonical" / "tracks.parquet")
    assert table.column_names == ["entity_id", "recording_mbid", "artist_key", "title_norm",
                                  "profile_json", "facets_json"]
    found = {row["entity_id"]: row for row in table.to_pylist()}
    assert manifest["tracks"] == len(found) == 7
    assert manifest["tracks_with_genres"] == 1
    assert (found["rec1"]["recording_mbid"], found["rec1"]["artist_key"],
            found["rec1"]["title_norm"]) == ("rec1", "A", "baba o riley")
    assert found["own"]["artist_key"] == f"local:{ARTIST_UID}"
    assert found[f"local-track:{TRACK_UID}"]["recording_mbid"] is None
    TrackProfile.model_validate_json(found["rec1"]["profile_json"])
    assert json.loads(found["rec1"]["facets_json"])["genres"] == _source("medium", "local_library")
    assert json.loads(found["own"]["facets_json"]) == {}
    assert not list((root / "canonical").glob("*.tmp"))


def test_snapshot_without_a_library_still_builds(tmp_path):
    tables = {k: v for k, v in track_tables().items() if k != "local_library"}
    root = build_root(tmp_path / "2026-12-03", tables)
    assert not (root / "local_library").exists()
    manifest = build_canonical.run(root, date(2026, 12, 3), labels=())
    assert manifest["artists"] > 0 and manifest["tracks"] == 0
    assert "local_library" in manifest["missing_sources"]
    assert pq.read_table(root / "canonical" / "tracks.parquet").num_rows == 0
