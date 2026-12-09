"""The estimated prominence: rank-based, named by its basis, absent without evidence."""
from __future__ import annotations

import json
import sqlite3
from datetime import date

import pyarrow.parquet as pq
import pytest

from src.catalog.build import CatalogError, build
from src.common.mbid import mbid_key
from src.etl.snapshot import part_paths
from src.merge import build_canonical
from src.merge.prominence import (FAMILIES, KIND_SIGNALS, load_weights, percentile_ranks,
                                  prominence, value_ranks, write_prominence)
from tests.merge.conftest import build_root
from tests.merge.test_recordings import _release, _track, recording_tables

TODAY = date(2026, 12, 7)
REC_UUID = "00000000-0000-4000-8000-0000000000a1"
EQUAL = {name: 1.0 for name in KIND_SIGNALS["artist"]}


def _listen(user, mbid, count):
    return {"user_id": user, "artist_mbid": mbid, "listen_count": count}


def ranked(population: dict[str, dict[str, float]]) -> dict[str, dict[float, float]]:
    """Per-signal value ranks of ``population`` (entity -> signal -> value)."""
    names = {name for values in population.values() for name in values}
    return {name: value_ranks({entity: values[name] for entity, values in population.items()
                               if name in values}) for name in names}


def test_ties_share_a_rank():
    ranks = percentile_ranks({"a": 1, "b": 1, "c": 5, "d": 9})
    # Mid-rank: those below plus half of those equal, over all of them.
    assert ranks == {"a": 0.25, "b": 0.25, "c": 0.625, "d": 0.875}
    assert percentile_ranks({}) == {}
    assert percentile_ranks({"only": 3}) == {"only": 0.5}


def test_fewer_than_two_signals_gives_none():
    population = {"x": {"listens": 10, "listeners": 3, "sitelinks": 4},
                  "y": {"listens": 1, "listeners": 1, "sitelinks": 2}}
    ranks = ranked(population)
    assert prominence({"listens": 10}, EQUAL, ranks) is None
    # Listens and listeners are both ListenBrainz: one independent signal, not two.
    assert prominence({"listens": 10, "listeners": 3}, EQUAL, ranks) is None
    assert prominence({}, EQUAL, ranks) is None
    assert prominence({"listens": 10, "sitelinks": 4}, EQUAL, ranks) is not None
    # A signal weighted 0 does not count as evidence.
    assert prominence({"listens": 10, "sitelinks": 4}, {**EQUAL, "sitelinks": 0.0},
                      ranks) is None


def test_musicbrainz_signals_count_as_one_family():
    assert {FAMILIES[name] for name in ("rating", "events", "editions", "countries",
                                        "appearances", "recordings_of_work")} == {"musicbrainz"}
    assert FAMILIES["artist_prominence"] == FAMILIES["album_prominence"] == "inherited"
    population = {"x": {"rating": 3, "events": 9}, "y": {"rating": 1, "events": 2}}
    assert prominence(population["x"], EQUAL, ranked(population)) is None


def test_a_heavy_tail_does_not_dominate():
    population = {"a": {"listens": 10_000_000, "sitelinks": 1},
                  "b": {"listens": 100, "sitelinks": 100},
                  "c": {"listens": 50, "sitelinks": 50},
                  "d": {"listens": 10, "sitelinks": 10},
                  "e": {"listens": 1, "sitelinks": 5}}
    scores = {entity: prominence(values, EQUAL, ranked(population))
              for entity, values in population.items()}
    assert scores["b"][0] > scores["a"][0]
    # Only the order counts: ten million listens weigh as much as 101 would.
    population["a"]["listens"] = 101
    assert prominence(population["a"], EQUAL, ranked(population)) == scores["a"]
    assert all(0 <= score <= 100 for score, _ in scores.values())


def test_the_score_is_the_weighted_mean_of_the_percentiles():
    ranks = {"listens": {10: 0.9}, "sitelinks": {4: 0.3}}
    assert prominence({"listens": 10, "sitelinks": 4}, EQUAL, ranks) == (
        60, ["listens", "sitelinks"])
    assert prominence({"listens": 10, "sitelinks": 4}, {**EQUAL, "listens": 3.0}, ranks) == (
        75, ["listens", "sitelinks"])


def test_shipped_weights_start_equal_and_cover_every_signal():
    weights = load_weights()
    assert {kind: set(names) for kind, names in weights.items()} == {
        kind: set(names) for kind, names in KIND_SIGNALS.items()}
    assert {value for names in weights.values() for value in names.values()} == {1.0}


def test_weights_naming_an_unknown_signal_are_refused(tmp_path):
    path = tmp_path / "weights.toml"
    path.write_text("[artist]\nplays = 1.0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="plays"):
        load_weights(path)


def scored_tables():
    """Artist A heard and linked; B heard only. rg1 and rec1, rec2 are A's; rec3 is B's."""
    data = recording_tables(
        [_track("r1", "rec1"), _track("r1", REC_UUID, position=2),
         _track("r3", "rec3", artist="B")],
        [_release("r1", "rg1"), _release("r3", "rg3")])
    data["lb_artist"] = {"listens": [_listen(1, "A", 10), _listen(2, "A", 5),
                                     _listen(1, "B", 99)]}
    data["wikidata_artist"]["artists"] = [
        {"qid": "Q1", "mbid": "a", "kind": "artist", "sitelinks": 40}]
    return data


@pytest.fixture
def canonical(tmp_path):
    root = build_root(tmp_path / "2026-12-07", scored_tables())
    build_canonical.run(root, TODAY, labels=(), scenes=())
    return root / "canonical"


def signal_rows(canonical):
    return [(row["kind"], row["mbid"], json.loads(row["signals_json"]))
            for row in pq.read_table(canonical / "signals.parquet").to_pylist()]


def test_basis_and_coverage_name_the_signals_used(canonical):
    rows = signal_rows(canonical)
    # One row per entity: prominence joins the existing row, it never adds one.
    assert len({(kind, mbid) for kind, mbid, _ in rows}) == len(rows)
    found = {(kind, mbid): signals for kind, mbid, signals in rows}
    artist = found[("artist", "A")]
    assert artist["listens"] == {"value": 15, "source": "listenbrainz"}
    assert artist["sitelinks"] == {"value": 40, "source": "wikidata"}
    assert set(artist) == {"listens", "listeners", "sitelinks", "prominence"}
    assert artist["prominence"]["source"] == "estimated"
    assert artist["prominence"]["basis"] == ["listeners", "listens", "sitelinks"]
    assert artist["prominence"]["coverage"] == 0.6
    assert isinstance(artist["prominence"]["value"], int)
    # B was only heard: a single independent signal, so no estimate and no key.
    assert "prominence" not in found[("artist", "B")]
    # The album has its editions and its artist's estimate.
    assert found[("album", "rg1")]["prominence"]["basis"] == ["artist_prominence", "editions"]
    assert found[("album", "rg1")]["prominence"]["coverage"] == round(2 / 8, 2)
    assert "prominence" not in found[("album", "rg3")]
    assert not any("prominence" in signals for kind, _, signals in rows if kind == "recording")


def test_write_prominence_matches_the_reference_helpers(canonical):
    found = {(kind, mbid): signals for kind, mbid, signals in signal_rows(canonical)}
    population = {}
    for (kind, mbid), signals in found.items():
        if kind == "artist":
            population[mbid] = {name: (value["votes"] if name == "rating" else value["value"])
                                for name, value in signals.items() if name != "prominence"}
    expected = prominence(population["A"], load_weights()["artist"], ranked(population))
    assert (found[("artist", "A")]["prominence"]["value"],
            found[("artist", "A")]["prominence"]["basis"]) == expected


def test_a_recording_inherits_from_its_album_and_artist(canonical):
    scores = {row["recording_mbid"]: row["prominence"] for row in
              pq.read_table(canonical / "recordings_prominence.parquet").to_pylist()}
    # rec1 and its sibling share one release, album and artist: every signal ties, so
    # both sit at the middle of the ranks.
    assert scores == {"rec1": 50, REC_UUID: 50}
    # rec3 has only its appearances: B and rg3 have no estimate to pass on.
    assert "rec3" not in scores


def test_the_manifest_counts_the_estimates(canonical):
    manifest = json.loads((canonical / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["prominence_artists"] == 1
    assert manifest["prominence_albums"] == 1
    assert manifest["prominence_recordings"] == 2
    assert manifest["signals"] == len(signal_rows(canonical))


def test_write_prominence_is_idempotent(canonical):
    before = signal_rows(canonical)
    counts = write_prominence(canonical.parent, canonical)
    assert signal_rows(canonical) == before
    assert counts["prominence_recordings"] == 2


def test_a_canonical_without_recordings_drops_a_stale_estimate(tmp_path):
    root = build_root(tmp_path / "snap", scored_tables())
    canonical = root / "canonical"
    canonical.mkdir()
    (canonical / "recordings_prominence.parquet").write_bytes(b"stale")
    # A snapshot extracted before the recording columns publishes no recordings.
    for path in part_paths(root, "mb_release", "tracks"):
        pq.write_table(pq.read_table(path).select(["release_mbid", "recording_mbid"]), path)
    manifest = build_canonical.run(root, TODAY, labels=(), scenes=())
    assert not (canonical / "recordings_prominence.parquet").exists()
    assert manifest["prominence_recordings"] == 0


def test_the_catalog_joins_recording_prominence(canonical, tmp_path):
    db = sqlite3.connect(build(canonical, tmp_path / "catalog", 1, []))
    found = dict(db.execute("SELECT recording_mbid, prominence FROM recordings"))
    assert found == {"rec1": 50, mbid_key(REC_UUID): 50, "rec3": None}
    db.close()


def test_a_canonical_without_recording_prominence_still_builds(canonical, tmp_path):
    (canonical / "recordings_prominence.parquet").unlink()
    manifest = json.loads((canonical / "manifest.json").read_text(encoding="utf-8"))
    del manifest["prominence_recordings"]
    (canonical / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    db = sqlite3.connect(build(canonical, tmp_path / "catalog", 1, []))
    assert db.execute("SELECT count(*) FROM recordings WHERE prominence IS NOT NULL"
                      ).fetchone() == (0,)
    db.close()


def test_a_declared_recording_prominence_must_be_loaded(canonical, tmp_path):
    (canonical / "recordings_prominence.parquet").unlink()
    with pytest.raises(CatalogError, match="recordings_prominence.parquet is missing"):
        build(canonical, tmp_path / "catalog", 1, [])
