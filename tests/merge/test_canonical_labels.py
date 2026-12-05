from __future__ import annotations

import json
from dataclasses import replace
from datetime import date

import pyarrow.parquet as pq
import pytest

from src.merge import build_canonical, featured_labels
from src.merge.featured_labels import FeaturedLabel, as_record
from src.merge.scenes import Place, SceneDefinition
from tests.merge.conftest import build_root, release_tables

TODAY = date(2026, 12, 3)
UA = FeaturedLabel(facet="united artists", mbids=("L-UA",), discogs_ids=(), aliases=(),
                   tag_match="anywhere", takes_genre=False, reviewed=True)
GHOST = replace(UA, facet="ghost", mbids=("L-NONE",))
FILES = ("album_labels.parquet", "release_years.parquet", "featured_labels.json", "scenes.json")


def dated_tables():
    tables = release_tables()
    for release in tables["mb_release"]["releases"]:
        release["date"] = {"r1": "1971", "r3": "1973"}.get(release["release_mbid"])
    groups = tables["mb_release_group"]
    # Only titled groups become albums.
    for group in groups["release_groups"]:
        group["title"] = group["rg_mbid"]
    # A split disc, credited first to B.
    groups["release_groups"].append({"rg_mbid": "rgC", "title": "Split", "primary_type": "Album",
                                     "secondary_types": [], "first_release_date": "1975"})
    groups["credits"] += [{"rg_mbid": "rgC", "artist_mbid": artist} for artist in ("B", "A")]
    tables["mb_release"]["releases"].append(
        {"release_mbid": "rC", "rg_mbid": "rgC", "status": "Official", "date": "1975"})
    tables["mb_release"]["labels"].append(
        {"release_mbid": "rC", "label_mbid": "L-UA", "label_name": "United Artists"})
    return tables


def run(path, **arguments):
    root = build_root(path / "2026-12-03", dated_tables())
    manifest = build_canonical.run(root, TODAY, **arguments)
    return root / "canonical", manifest


def read(canonical, name):
    return json.loads((canonical / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    return run(tmp_path_factory.mktemp("canonical"), labels=(UA,), scenes=())


def relations(canonical):
    return {row["rg_mbid"]: row
            for row in pq.read_table(canonical / "album_labels.parquet").to_pylist()}


def test_the_canonical_holds_the_relations_and_the_registry(built):
    canonical, manifest = built
    row = relations(canonical)["rg1"]
    assert (row["artist_mbid"], row["slug"], row["role"]) == ("A", "united-artists", "original")
    assert read(canonical, "featured_labels.json") == [as_record(UA)]
    assert manifest["featured_labels"] == 1
    assert manifest["album_labels"] == len(relations(canonical))
    years = pq.read_table(canonical / "release_years.parquet")
    assert manifest["release_years"] == years.num_rows > 0
    assert manifest["labels_without_albums"] == []
    assert not [path for path in canonical.iterdir() if path.name.startswith(".")]


def test_a_split_disc_counts_for_the_first_credited_artist(built):
    assert relations(built[0])["rgC"]["artist_mbid"] == "B"


def test_artists_carry_their_principal_decades(built):
    rows = {row["mbid"]: row
            for row in pq.read_table(built[0] / "artists.parquet").to_pylist()}
    assert rows["A"]["principal_decades"] == ["1970s"]
    assert "1970s" in json.loads(rows["A"]["profile_json"])["era"]["active_decades"]
    assert rows["SELF"]["principal_decades"] == ["2000s"]


def test_a_label_without_albums_is_reported(tmp_path, capsys):
    _, manifest = run(tmp_path, labels=(UA, GHOST), scenes=())
    assert manifest["labels_without_albums"] == ["ghost"]
    assert "labels without albums: ghost" in capsys.readouterr().out


def test_without_labels_every_file_still_exists(tmp_path):
    canonical, manifest = run(tmp_path, labels=(), scenes=())
    assert manifest["album_labels"] == manifest["featured_labels"] == 0
    assert all((canonical / name).exists() for name in FILES)


def test_by_default_only_the_reviewed_entries_of_the_registry_count(tmp_path, monkeypatch):
    monkeypatch.setattr(featured_labels, "load", lambda *_: (replace(UA, reviewed=False),))
    canonical, manifest = run(tmp_path, scenes=())
    assert read(canonical, "featured_labels.json") == []
    assert manifest["album_labels"] == 0


def test_unreviewed_entries_passed_in_have_no_effect(tmp_path):
    canonical, _ = run(tmp_path, labels=(replace(UA, reviewed=False),), scenes=())
    assert read(canonical, "featured_labels.json") == []


def test_reviewed_scenes_are_written_with_their_years(tmp_path):
    scene = SceneDefinition(name="new york punk", aliases=(), places=(Place("United States"),),
                            genres=("punk rock",), first_year=1974, last_year=1980,
                            reviewed=True)
    unreviewed = replace(scene, name="c86", reviewed=False)
    canonical, _ = run(tmp_path, labels=(), scenes=(scene, unreviewed))
    assert read(canonical, "scenes.json") == [
        {"name": "new york punk", "first_year": 1974, "last_year": 1980}]
