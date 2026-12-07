"""Signals computed from the sources: counts with their source, absent without evidence."""
from __future__ import annotations

import json
from datetime import date

import pyarrow.parquet as pq

from src.merge import build_canonical
from src.merge.signals import write_signals
from tests.merge.conftest import build_root, sample_tables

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


def test_without_albums_nothing_is_written_but_the_files_exist(tmp_path):
    root = build_root(tmp_path / "snapshot", sample_tables())
    out = root / "canonical"
    out.mkdir()
    assert write_signals(root, out) == {"signals": 0, "external_ids": 0}
    assert (out / "signals.parquet").exists() and (out / "external_ids.parquet").exists()
