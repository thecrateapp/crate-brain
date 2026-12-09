from __future__ import annotations

import json
import sqlite3
import tomllib

import pytest

from src.catalog.build import SCHEMA, build
from src.common.mbid import mbid_key
from src.eval import prominence_report
from src.merge import build_canonical
from src.merge.prominence import KIND_SIGNALS, load_weights
from tests.merge.conftest import build_root
from tests.merge.test_prominence import TODAY, scored_tables

KNOWN = "11111111-1111-4111-8111-111111111111"
OBSCURE = "22222222-2222-4222-8222-222222222222"


def _prominence(value):
    return json.dumps({"prominence": {"value": value, "source": "estimated",
                                      "basis": ["listens", "sitelinks"], "coverage": 0.4}})


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "catalog.sqlite"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO signals VALUES (?,?,?)", [
        ("artist", mbid_key(KNOWN), _prominence(90)),
        ("artist", mbid_key(OBSCURE), _prominence(20)),
        ("artist", "tied", _prominence(20)),
        ("album", "rgK", _prominence(70)),
        ("album", "rgO", _prominence(75)),
        # A row without an estimate.
        ("artist", "bare", json.dumps({"listens": {"value": 3, "source": "listenbrainz"}}))])
    db.executemany("INSERT INTO recordings (recording_mbid, prominence) VALUES (?,?)",
                   [("recK", 60), ("recO", 10), ("recNull", None)])
    db.commit()
    db.close()
    return path


def write_pairs(path, pairs):
    lines = []
    for kind, higher, lower in pairs:
        lines += ["[[pair]]", f'kind = "{kind}"', f'higher = "{higher}"', f'lower = "{lower}"',
                  ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


PAIRS = [("artist", KNOWN, OBSCURE),      # ordered
         ("album", "rgK", "rgO"),          # inverted
         ("recording", "recK", "recO"),    # ordered
         ("artist", OBSCURE, "tied"),      # a tie is not an order
         ("artist", KNOWN, "bare"),        # one side without an estimate
         ("recording", "recK", "recNull")]


def test_the_report_counts_ordered_pairs(tmp_path, catalog, capsys):
    pairs = prominence_report.load_pairs(write_pairs(tmp_path / "pairs.toml", PAIRS))
    result = prominence_report.evaluate(pairs, catalog)
    assert (result.ordered, result.total, result.unscored) == (2, 6, 2)
    assert result.share == pytest.approx(2 / 6)
    code = prominence_report.main(["--pairs", str(tmp_path / "pairs.toml"),
                                   "--catalog", str(catalog), "--threshold", "0.3"])
    assert code == 0
    out = capsys.readouterr().out
    assert "2/6" in out and "unscored" in out


def test_the_report_fails_below_the_threshold(tmp_path, catalog, capsys):
    path = write_pairs(tmp_path / "pairs.toml", PAIRS)
    assert prominence_report.main(["--pairs", str(path), "--catalog", str(catalog)]) == 1
    assert "below the threshold 0.90" in capsys.readouterr().out
    ordered = write_pairs(tmp_path / "ordered.toml", [PAIRS[0], PAIRS[2]])
    assert prominence_report.main(["--pairs", str(ordered), "--catalog", str(catalog)]) == 0


def test_the_shipped_stub_has_no_pairs_and_fails(catalog, capsys):
    assert prominence_report.load_pairs(prominence_report.DEFAULT_PAIRS) == []
    assert prominence_report.main(["--catalog", str(catalog)]) == 1
    assert "no pairs" in capsys.readouterr().out


def test_a_pair_of_an_unknown_kind_is_refused(tmp_path):
    path = write_pairs(tmp_path / "pairs.toml", [("label", "x", "y")])
    with pytest.raises(ValueError, match="label"):
        prominence_report.load_pairs(path)


def test_fit_writes_weights_that_order_the_pairs(tmp_path):
    # A: fewer listens, more listeners and sitelinks; B: the other way round. With equal
    # weights A ranks first, so a pair asking for B over A needs listens to weigh more
    # than listeners and sitelinks together.
    data = scored_tables()
    data["wikidata_artist"]["artists"].append(
        {"qid": "Q2", "mbid": "b", "kind": "artist", "sitelinks": 5})
    root = build_root(tmp_path / "2026-12-07", data)
    build_canonical.run(root, TODAY, labels=(), scenes=())
    pairs = prominence_report.load_pairs(write_pairs(tmp_path / "pairs.toml",
                                                     [("artist", "B", "A")]))
    assert prominence_report.evaluate(pairs, catalog_of(root, tmp_path)).ordered == 0
    out = tmp_path / "weights.toml"
    weights = prominence_report.fit(pairs, root / "canonical", out)
    assert tomllib.loads(out.read_text(encoding="utf-8")) == weights
    assert load_weights(out) == weights
    artist = weights["artist"]
    assert set(artist) == set(KIND_SIGNALS["artist"])
    assert artist["listens"] > artist["listeners"] + artist["sitelinks"]
    # Kinds without pairs keep the shipped weights, and the shipped file is untouched.
    assert weights["album"] == load_weights()["album"]
    assert set(load_weights()["artist"].values()) == {1.0}


def catalog_of(root, tmp_path):
    return build(root / "canonical", tmp_path / "catalog", 1, [])
