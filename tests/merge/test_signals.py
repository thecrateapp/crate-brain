"""Signals computed from the sources: counts with their source, absent without evidence."""
from __future__ import annotations

import json
from datetime import date

import pyarrow.parquet as pq

from src.etl.snapshot import part_paths
from src.merge import build_canonical
from src.merge.signals import write_signals
from tests.merge.conftest import build_root, sample_tables
from tests.merge.test_recordings import _release, _track, recording_tables

TODAY = date(2026, 12, 7)
BIG = "rgBig"


def _official(release, rg, country="US", status="Official"):
    return {"release_mbid": release, "rg_mbid": rg, "status": status, "country": country,
            "track_count": 1}


def tables():
    data = sample_tables()
    groups = data["mb_release_group"]
    groups["release_groups"] = [
        {"rg_mbid": rg, "title": f"Album {rg}", "primary_type": "Album", "secondary_types": [],
         "first_release_date": None} for rg in ("rg1", "rg2", "rg3", "rg4", BIG)]
    groups["credits"] = [{"rg_mbid": rg, "artist_mbid": "A"}
                         for rg in ("rg1", "rg2", "rg3", "rg4", BIG)]
    # rg1: one Discogs master; rg2: two masters, so none; rg3: a master Discogs has no
    # release of; rg4: no master at all.
    groups["links"] = [{"rg_mbid": "rg1", "discogs_master_id": 10},
                       {"rg_mbid": "rg2", "discogs_master_id": 11},
                       {"rg_mbid": "rg2", "discogs_master_id": 12},
                       {"rg_mbid": "rg3", "discogs_master_id": 13}]
    data["mb_release"]["releases"] = [
        _official("r1", "rg1"), _official("r1b", "rg1", "GB"), _official("r1c", "rg1", "US"),
        _official("boot", "rg1", "DE", status="Bootleg"),
        # Official, without a country.
        _official("r3", "rg3", None),
        *(_official(f"big{n}", BIG, f"C{n}") for n in range(25))]
    data["discogs_release"]["releases"] = [
        {"release_id": 1, "master_id": 10, "unofficial": False},
        {"release_id": 2, "master_id": 10, "unofficial": False},
        {"release_id": 3, "master_id": 10, "unofficial": True},
        {"release_id": 4, "master_id": 11, "unofficial": False},
        {"release_id": 5, "master_id": 12, "unofficial": False}]
    return data


def signals(tmp_path, data=None):
    root = build_root(tmp_path / "snapshot", data or tables())
    build_canonical.run(root, TODAY, labels=(), scenes=())
    table = pq.read_table(root / "canonical" / "signals.parquet")
    return {(row["kind"], row["mbid"]): json.loads(row["signals_json"])
            for row in table.to_pylist()}


def test_editions_and_countries_count_official_releases(tmp_path):
    found = signals(tmp_path)
    assert found[("album", "rg1")]["editions"] == {"value": 3, "source": "musicbrainz_release"}
    assert found[("album", "rg1")]["countries"] == {"value": 2, "source": "musicbrainz_release"}
    # Counted from the releases, not from the profile, which keeps at most 20 editions.
    assert found[("album", BIG)]["editions"]["value"] == 25
    assert found[("album", BIG)]["countries"]["value"] == 25


def test_discogs_versions_count_releases_of_the_master(tmp_path):
    found = signals(tmp_path)
    # Two official releases; the unofficial one is not a version.
    assert found[("album", "rg1")]["discogs_versions"] == {"value": 2, "source": "discogs"}
    # Two masters linked: which one is the album's is unknown, so no count.
    assert ("album", "rg2") not in found


def test_a_signal_with_no_evidence_is_absent_not_zero(tmp_path):
    found = signals(tmp_path)
    # Official but without a country: editions yes, countries no.
    assert found[("album", "rg3")] == {
        "editions": {"value": 1, "source": "musicbrainz_release"}}
    # No official release and no master: no row at all.
    assert ("album", "rg4") not in found
    assert all(value["value"] > 0 for entry in found.values() for value in entry.values())


def test_only_published_albums_carry_signals(tmp_path):
    data = tables()
    data["mb_release"]["releases"].append(_official("ghost", "untitled"))
    assert ("album", "untitled") not in signals(tmp_path, data)


def test_external_ids_group_the_kinds_of_an_artist(tmp_path):
    data = tables()
    data["mb_artist"]["links"] += [
        {"mbid": "A", "kind": "allmusic", "external_id": "mn1"},
        {"mbid": "A", "kind": "lastfm", "external_id": "b-name"},
        {"mbid": "A", "kind": "lastfm", "external_id": "a-name"},
        {"mbid": "B", "kind": "isni", "external_id": "0000000121"}]
    root = build_root(tmp_path / "snapshot", data)
    build_canonical.run(root, TODAY, labels=(), scenes=())
    table = pq.read_table(root / "canonical" / "external_ids.parquet")
    found = {row["mbid"]: json.loads(row["ids_json"]) for row in table.to_pylist()}
    # One value stays a string, several become a sorted list; identity joins are not ids.
    assert found == {"A": {"allmusic": "mn1", "lastfm": ["a-name", "b-name"]},
                     "B": {"isni": "0000000121"}}


def test_the_manifest_counts_what_was_written(tmp_path):
    root = build_root(tmp_path / "snapshot", tables())
    manifest = build_canonical.run(root, TODAY, labels=(), scenes=())
    assert manifest["signals"] == len(pq.read_table(root / "canonical" / "signals.parquet"))
    assert manifest["external_ids"] == 0


def rated(data):
    data["mb_artist"]["artists"][0].update(rating_value=4.5, rating_votes=12)
    data["mb_artist"]["artists"][1].update(rating_value=3.0, rating_votes=0)
    groups = data["mb_release_group"]["release_groups"]
    groups[0].update(rating_value=4.2, rating_votes=7)
    groups[1].update(rating_value=5.0, rating_votes=None)
    return data


def test_rating_signal_carries_its_votes_and_source(tmp_path):
    found = signals(tmp_path, rated(tables()))
    rating = {"value": 4.5, "votes": 12, "source": "musicbrainz"}
    assert found[("artist", "A")] == {"rating": rating}
    assert found[("album", "rg1")]["rating"] == {"value": 4.2, "votes": 7,
                                                 "source": "musicbrainz"}


def test_a_rating_with_no_votes_gives_no_signal(tmp_path):
    found = signals(tmp_path, rated(tables()))
    # Artist B has zero votes; rg2 has a value without votes.
    assert ("artist", "B") not in found
    assert "rating" not in found.get(("album", "rg2"), {})


def test_a_snapshot_without_rating_columns_gives_no_rating(tmp_path):
    data = rated(tables())
    root = build_root(tmp_path / "snapshot", data)
    for source, table in (("mb_artist", "artists"), ("mb_release_group", "release_groups")):
        for path in part_paths(root, source, table):
            old = pq.read_table(path)
            pq.write_table(old.drop_columns(["rating_value", "rating_votes"]), path)
    build_canonical.run(root, TODAY, labels=(), scenes=())
    table = pq.read_table(root / "canonical" / "signals.parquet")
    found = [json.loads(row["signals_json"]) for row in table.to_pylist()]
    assert found and all("rating" not in entry for entry in found)


def linked(data, *rows):
    """Replace the Wikidata members with ``(qid, mbid, kind, sitelinks)`` rows."""
    data["wikidata_artist"]["artists"] = [
        {"qid": qid, "mbid": mbid, "kind": kind, "sitelinks": count}
        for qid, mbid, kind, count in rows]
    return data


def test_sitelinks_are_a_signal_of_artists_and_albums(tmp_path):
    data = linked(tables(), ("Q1", "a", "artist", 40), ("Q7", "rg1", "album", 12))
    found = signals(tmp_path, data)
    assert found[("artist", "A")] == {"sitelinks": {"value": 40, "source": "wikidata"}}
    # Beside the album's other signals, in the same row.
    assert found[("album", "rg1")]["sitelinks"] == {"value": 12, "source": "wikidata"}
    assert found[("album", "rg1")]["editions"]["value"] == 3


def test_an_album_may_have_sitelinks_and_nothing_else(tmp_path):
    found = signals(tmp_path, linked(tables(), ("Q8", "rg4", "album", 3)))
    assert found[("album", "rg4")] == {"sitelinks": {"value": 3, "source": "wikidata"}}


def test_sitelinks_need_a_one_to_one_match(tmp_path):
    found = signals(tmp_path, linked(
        tables(), ("Q2", "b", "artist", 9), ("Q3", "b", "artist", 2),
        ("Q4", "c", "artist", 5), ("Q4", "d", "artist", 5)))
    # An artist claimed by two items, or an item naming two artists, cannot be attributed.
    assert not any(kind == "artist" for kind, _ in found)


def test_an_item_without_sitelinks_gives_no_signal(tmp_path):
    found = signals(tmp_path, linked(tables(), ("Q1", "a", "artist", None)))
    assert ("artist", "A") not in found


def test_a_snapshot_without_sitelink_columns_gives_none(tmp_path):
    root = build_root(tmp_path / "snapshot", tables())
    for path in part_paths(root, "wikidata_artist", "artists"):
        pq.write_table(pq.read_table(path).select(["qid", "mbid"]), path)
    build_canonical.run(root, TODAY, labels=(), scenes=())
    table = pq.read_table(root / "canonical" / "signals.parquet")
    found = [json.loads(row["signals_json"]) for row in table.to_pylist()]
    assert found and all("sitelinks" not in entry for entry in found)


def test_a_published_recording_carries_its_sitelinks(tmp_path):
    data = recording_tables([_track("r1", "rec1")], [_release("r1", "rg1")])
    linked(data, ("Q9", "rec1", "recording", 6), ("Q10", "ghost", "recording", 4))
    root = build_root(tmp_path / "snap", data)
    build_canonical.run(root, TODAY, labels=(), scenes=())
    table = pq.read_table(root / "canonical" / "signals.parquet")
    found = {(row["kind"], row["mbid"]): json.loads(row["signals_json"])
             for row in table.to_pylist()}
    assert found[("recording", "rec1")] == {"sitelinks": {"value": 6, "source": "wikidata"}}
    # Only published recordings carry signals.
    assert ("recording", "ghost") not in found


def recorded(tmp_path, works=(), events=()):
    """Recordings rec1 and rec2 of work w1, rec3 of work w2, rec4 of none."""
    rows = [_track("r1", "rec1"), _track("r1", "rec2", position=2),
            _track("r1", "rec3", position=3), _track("r1", "rec4", position=4)]
    for row, work in zip(rows, ("w1", "w1", "w2", None)):
        row["work_mbid"] = work
    # rec1 is also on a second release, where its work is the same.
    again = _track("r2", "rec1")
    again["work_mbid"] = "w1"
    data = recording_tables([*rows, again], [_release("r1", "rg1"), _release("r2", "rg1")])
    data["mb_work"] = {"works": [{"work_mbid": work, "recording_count": count}
                                 for work, count in works]}
    data["mb_event"] = {"event_performers": [{"event_mbid": event, "artist_mbid": artist}
                                             for event, artist in events]}
    root = build_root(tmp_path / "snap", data)
    build_canonical.run(root, TODAY, labels=(), scenes=())
    table = pq.read_table(root / "canonical" / "signals.parquet")
    return {(row["kind"], row["mbid"]): json.loads(row["signals_json"])
            for row in table.to_pylist()}


def test_recordings_of_work_goes_to_each_recording_of_the_work(tmp_path):
    found = recorded(tmp_path, works=[("w1", 40), ("w2", 3), ("w9", 7)])
    expected = {"value": 40, "source": "musicbrainz_work"}
    assert found[("recording", "rec1")] == {"recordings_of_work": expected}
    assert found[("recording", "rec2")] == {"recordings_of_work": expected}
    assert found[("recording", "rec3")]["recordings_of_work"]["value"] == 3
    # A recording with no work, and a work nobody recorded, have no signal.
    assert ("recording", "rec4") not in found
    assert not any(mbid == "w9" for _, mbid in found)


def test_recordings_of_work_sits_beside_sitelinks(tmp_path):
    data = recording_tables([_track("r1", "rec1")], [_release("r1", "rg1")])
    data["mb_release"]["tracks"][0]["work_mbid"] = "w1"
    data["mb_work"] = {"works": [{"work_mbid": "w1", "recording_count": 2}]}
    linked(data, ("Q9", "rec1", "recording", 6))
    root = build_root(tmp_path / "snap", data)
    build_canonical.run(root, TODAY, labels=(), scenes=())
    table = pq.read_table(root / "canonical" / "signals.parquet")
    rows = [row for row in table.to_pylist() if row["kind"] == "recording"]
    # One row per recording, whatever its signals.
    assert [json.loads(row["signals_json"]) for row in rows] == [{
        "recordings_of_work": {"value": 2, "source": "musicbrainz_work"},
        "sitelinks": {"value": 6, "source": "wikidata"}}]


def test_events_count_distinct_events_per_artist(tmp_path):
    found = recorded(tmp_path, events=[("e1", "A"), ("e2", "A"), ("e2", "A"), ("e1", "B"),
                                       ("e3", "ghost")])
    assert found[("artist", "A")]["events"] == {"value": 2, "source": "musicbrainz_event"}
    assert found[("artist", "B")]["events"] == {"value": 1, "source": "musicbrainz_event"}
    # Only published artists carry signals.
    assert ("artist", "ghost") not in found


def test_a_snapshot_without_work_or_event_gives_neither_signal(tmp_path):
    found = recorded(tmp_path)
    assert not any("events" in entry or "recordings_of_work" in entry
                   for entry in found.values())


def _listen(user, mbid, count, release=None, column="artist_mbid"):
    return {"user_id": user, column: mbid, "listen_count": count,
            **({"release_mbid": release} if column == "recording_mbid" else {})}


def test_listens_sum_and_listeners_count_users(tmp_path):
    data = tables()
    data["lb_artist"] = {"listens": [
        _listen(1, "A", 10), _listen(1, "A", 5),  # the same user listing A twice
        _listen(2, "A", 3), _listen(2, "B", 1), _listen(3, "ghost", 9)]}
    found = signals(tmp_path, data)
    assert found[("artist", "A")]["listens"] == {"value": 18, "source": "listenbrainz"}
    assert found[("artist", "A")]["listeners"] == {"value": 2, "source": "listenbrainz"}
    assert found[("artist", "B")] == {"listens": {"value": 1, "source": "listenbrainz"},
                                      "listeners": {"value": 1, "source": "listenbrainz"}}
    # Only published artists carry signals.
    assert ("artist", "ghost") not in found


def listened(tmp_path, rows, library=True):
    """Recordings rec1 and rec2 on release r1 of album rg1, with ``rows`` of listens."""
    data = recording_tables([_track("r1", "rec1"), _track("r1", "rec2", position=2)],
                            [_release("r1", "rg1")])
    data["lb_recording"] = {"listens": [
        _listen(user, mbid, count, release, "recording_mbid")
        for user, mbid, count, release in rows]}
    if not library:
        del data["local_library"]
    root = build_root(tmp_path / "snap", data)
    build_canonical.run(root, TODAY, labels=(), scenes=())
    table = pq.read_table(root / "canonical" / "signals.parquet")
    return {(row["kind"], row["mbid"]): json.loads(row["signals_json"])
            for row in table.to_pylist()}


ROWS = [(1, "rec1", 5, "r1"), (1, "rec2", 3, "r1"), (2, "rec1", 2, "r1"),
        (2, "rec9", 7, "r1"), (3, "rec1", 4, None)]


def test_recording_listens_sum_and_count_distinct_users(tmp_path):
    found = listened(tmp_path, ROWS)
    assert found[("recording", "rec1")]["listens"]["value"] == 11
    assert found[("recording", "rec1")]["listeners"]["value"] == 3
    assert found[("recording", "rec2")]["listens"]["value"] == 3
    assert found[("recording", "rec2")]["listeners"]["value"] == 1
    # Only published recordings carry signals.
    assert ("recording", "rec9") not in found


def test_album_listens_go_through_the_release_group_map(tmp_path):
    found = listened(tmp_path, ROWS)
    # Every item whose release is r1, published recording or not; the item with no release
    # cannot be placed. Users 1 and 2 listened, user 1 twice.
    assert found[("album", "rg1")]["listens"] == {"value": 17, "source": "listenbrainz"}
    assert found[("album", "rg1")]["listeners"] == {"value": 2, "source": "listenbrainz"}
    # Beside the album's other signals, in the same row.
    assert found[("album", "rg1")]["editions"]["value"] == 1


def test_a_release_with_no_group_gives_no_album_listens(tmp_path):
    found = listened(tmp_path, [(1, "rec1", 5, "unknown-release")])
    assert "listens" not in found.get(("album", "rg1"), {})
    assert found[("recording", "rec1")]["listens"]["value"] == 5


def test_a_catalog_built_with_no_library_still_gets_listens(tmp_path):
    found = listened(tmp_path, ROWS, library=False)
    assert found[("recording", "rec1")]["listens"]["value"] == 11
    assert found[("album", "rg1")]["listens"]["value"] == 17


def test_a_snapshot_without_listenbrainz_gives_no_listens(tmp_path):
    data = tables()
    del data["lb_artist"], data["lb_recording"]
    found = signals(tmp_path, data)
    assert found and not any("listens" in entry or "listeners" in entry
                             for entry in found.values())


def test_without_albums_nothing_is_written_but_the_files_exist(tmp_path):
    root = build_root(tmp_path / "snapshot", sample_tables())
    out = root / "canonical"
    out.mkdir()
    assert write_signals(root, out) == {"signals": 0, "external_ids": 0}
    assert (out / "signals.parquet").exists() and (out / "external_ids.parquet").exists()
