from __future__ import annotations

import duckdb
import pyarrow.parquet as pq
import pytest

from src.etl.snapshot import SourceError, part_paths
from src.merge import releases
from src.merge.evidence import SPECIAL_MBIDS, _aggregate, _register, iter_evidence, missing_sources
from src.merge.facets import era_of
from tests.merge.conftest import RELEASE_SOURCES, build_root, release_tables
from tests.merge.test_facets import TODAY, album, build, evidence, wikidata


@pytest.fixture
def ev(release_root, tmp_path):
    return {e.mbid: e for e in iter_evidence(release_root, tmp_path / "w.duckdb")}


def test_labels_ordered_by_distinct_release_groups(ev):
    assert [name for name, *_ in ev["A"].release_labels] == ["United Artists", "Spoon"]


def test_same_label_in_both_sources_counts_once(ev):
    assert ev["A"].release_labels[0][1:] == (3, 2)


def test_discogs_suffix_and_label_without_mbid_share_one_key(ev):
    assert ev["A"].release_labels[1] == ("Spoon", 1, 2)


def test_self_released_and_no_label_are_excluded(ev):
    assert ev["SELF"].release_labels == ()


def test_various_artists_gives_nothing(ev):
    assert ev[SPECIAL_MBIDS[0]].release_labels == ()
    assert ev[SPECIAL_MBIDS[0]].discogs_styles == {}


def test_release_groups_know_whether_they_had_an_official_release(ev):
    status = {group.first_release_date: group.official for group in ev["A"].release_groups}
    assert status == {"1971": True, None: False, "1973": True, "1974": True, "1995": False}


def test_release_styles_count_only_without_master_styles(ev):
    assert ev["A"].discogs_styles == {"Blues Rock": 2}
    assert ev["SELF"].discogs_styles == {"Lo-Fi": 2} and ev["SELF"].discogs_genres == {}


def test_at_most_five_labels_by_count_then_name(release_root, tmp_path):
    tables = release_tables()
    discogs = tables["discogs_release"]
    for n, name in enumerate(("Zebra", "Echo", "Delta", "Bravo", "Alpha")):
        discogs["releases"].append({"release_id": 2000 + n, "master_id": 40 + n})
        discogs["artists"].append({"release_id": 2000 + n, "discogs_id": 1})
        discogs["labels"].append(
            {"release_id": 2000 + n, "discogs_label_id": 500 + n, "name": name})
    root = build_root(tmp_path / "many", tables)
    found = {e.mbid: e for e in iter_evidence(root, tmp_path / "w.duckdb")}
    assert [name for name, *_ in found["A"].release_labels] == [
        "United Artists", "Spoon", "Alpha", "Bravo", "Delta"]


def test_label_without_mbid_shows_its_most_common_spelling(tmp_path):
    tables = release_tables()
    discogs = tables["discogs_release"]
    discogs["releases"].append({"release_id": 1005, "master_id": 22})
    discogs["artists"].append({"release_id": 1005, "discogs_id": 1})
    discogs["labels"].append({"release_id": 1005, "discogs_label_id": 202, "name": "SPOON"})
    root = build_root(tmp_path / "spelling", tables)
    found = {e.mbid: e for e in iter_evidence(root, tmp_path / "w.duckdb")}
    assert ("Spoon", 1, 3) in found["A"].release_labels


def test_label_named_only_in_mb_label_takes_that_name(tmp_path):
    tables = release_tables()
    tables["mb_release"]["labels"].append(
        {"release_mbid": "r3", "label_mbid": "L-NAMELESS", "label_name": None})
    tables["mb_label"]["labels"].append({"mbid": "L-NAMELESS", "name": "Nameless Records"})
    root = build_root(tmp_path / "nameless", tables)
    found = {e.mbid: e for e in iter_evidence(root, tmp_path / "w.duckdb")}
    assert ("Nameless Records", 1, 0) in found["A"].release_labels


def add_discogs(tables, release_id, master_id, artist, label_id, name, unofficial=False,
                styles=()):
    discogs = tables["discogs_release"]
    discogs["releases"].append(
        {"release_id": release_id, "master_id": master_id, "unofficial": unofficial})
    discogs["artists"].append({"release_id": release_id, "discogs_id": artist})
    discogs["labels"].append({"release_id": release_id, "discogs_label_id": label_id, "name": name})
    discogs["styles"] += [{"release_id": release_id, "value": style, "kind": "style"}
                          for style in styles]


def evidence_of(tmp_path, tables):
    root = build_root(tmp_path / "variant", tables)
    return {e.mbid: e for e in iter_evidence(root, tmp_path / "w.duckdb")}


def test_unofficial_discogs_releases_give_no_labels_but_keep_their_styles(tmp_path):
    tables = release_tables()
    add_discogs(tables, 3000, 70, 1, 700, "Pirate Press", unofficial=True)
    add_discogs(tables, 3001, None, 5, 700, "Pirate Press", unofficial=True, styles=("Noise",))
    found = evidence_of(tmp_path, tables)
    assert "Pirate Press" not in [name for name, *_ in found["A"].release_labels]
    assert found["SELF"].release_labels == ()
    assert found["SELF"].discogs_styles == {"Lo-Fi": 2, "Noise": 1}


def test_discogs_releases_without_the_unofficial_column_stop_the_merge(tmp_path):
    root = build_root(tmp_path / "old", release_tables())
    for path in part_paths(root, "discogs_release", "releases"):
        table = pq.read_table(path)
        pq.write_table(table.drop_columns(["unofficial"]), path)
    with pytest.raises(SourceError, match="re-extract discogs_release"):
        list(iter_evidence(root, tmp_path / "w.duckdb"))


def test_one_name_from_two_keys_takes_each_source_maximum(tmp_path):
    tables = release_tables()
    # An unlinked Discogs label under the name of A's MusicBrainz label.
    for n in range(4):
        add_discogs(tables, 3100 + n, 80 + n, 1, 800, "United Artists")
    assert evidence_of(tmp_path, tables)["A"].release_labels[0] == ("United Artists", 3, 4)


def ambiguous_tables():
    """Discogs label 100 is linked from two MusicBrainz labels; A uses both, UA most."""
    tables = release_tables()
    tables["mb_label"]["labels"].append({"mbid": "L-UAR", "name": "United Artists Records"})
    tables["mb_label"]["links"].append({"mbid": "L-UAR", "discogs_label_id": 100})
    tables["mb_release"]["labels"].append(
        {"release_mbid": "r3", "label_mbid": "L-UAR", "label_name": "United Artists Records"})
    add_discogs(tables, 3200, 90, 5, 100, "United Artists")
    return tables


def test_ambiguous_discogs_link_follows_the_artists_own_musicbrainz_label(tmp_path):
    labels = evidence_of(tmp_path, ambiguous_tables())["A"].release_labels
    assert ("United Artists", 3, 2) in labels and ("United Artists Records", 1, 0) in labels


def test_ambiguous_discogs_link_without_musicbrainz_use_keeps_its_name(tmp_path):
    assert evidence_of(tmp_path, ambiguous_tables())["SELF"].release_labels == (
        ("United Artists", 0, 1),)


def test_snapshot_without_release_sources_still_merges(tmp_path):
    tables = {k: v for k, v in release_tables().items() if k not in RELEASE_SOURCES}
    root = build_root(tmp_path / "old", tables)
    assert set(RELEASE_SOURCES) <= set(missing_sources(root))
    found = {e.mbid: e for e in iter_evidence(root, tmp_path / "w.duckdb")}
    assert {group.official for group in found["A"].release_groups} == {None}
    assert found["A"].release_labels == () and found["SELF"].discogs_styles == {}


def test_aggregate_creates_its_tables(release_root):
    db = duckdb.connect()
    try:
        _register(db, release_root)
        _aggregate(db)
        assert db.execute("SELECT count(*) FROM artist_labels WHERE mbid = 'A'").fetchone() == (2,)
        assert db.execute("SELECT rg_mbid FROM official_groups ORDER BY 1").fetchall() == [
            ("rg1",), ("rg3",), ("rg4",), ("rgS",), ("rgV",)]
        assert db.execute("SELECT * FROM release_styles ORDER BY 1, 2").fetchall() == [
            ("A", "Soul", 1), ("SELF", "Lo-Fi", 2)]
    finally:
        db.close()


def test_bootleg_group_does_not_move_decades():
    ev = evidence(release_groups=(album("1971", official=True), album("1995", official=False)))
    assert era_of(ev, TODAY).active_decades == ["1970s"]


def test_without_release_source_all_groups_count():
    assert era_of(evidence(release_groups=(album("1995"),)), TODAY).active_decades == ["1990s"]


def test_release_labels_replace_wikidata():
    profile, facets = build(release_labels=(("Spoon", 2, 0),), wikidata=wikidata("P264", "Other"))
    assert profile.labels == ["Spoon"] and facets["labels"]["confidence"] == "medium"
    assert facets["labels"]["sources"] == ["musicbrainz_release"]


def test_labels_in_both_sources_are_high():
    profile, facets = build(release_labels=(("United Artists", 3, 2), ("Spoon", 1, 2)))
    assert profile.labels == ["United Artists", "Spoon"]
    assert facets["labels"] == {"sources": ["musicbrainz_release", "discogs_release"],
                                "confidence": "high"}


def test_one_label_from_a_single_source_makes_the_facet_medium():
    _, facets = build(release_labels=(("United Artists", 3, 2), ("Spoon", 0, 2)))
    assert facets["labels"]["confidence"] == "medium"


def test_generic_wikidata_label_values_are_not_labels():
    claims = wikidata("P264", "Not On Label", "independent record label", "Independent Music",
                      "[no label]", "Sub Pop")
    profile, facets = build(wikidata=claims)
    assert profile.labels == ["Sub Pop"]
    assert facets["labels"] == {"sources": ["wikidata"], "confidence": "low"}
    assert build(wikidata=wikidata("P264", "independent record label"))[0].labels == []


def test_label_key_name_strips_discogs_suffix():
    db = duckdb.connect()
    try:
        releases.define_macros(db)
        assert db.execute("SELECT label_key_name('Spoon Records (12)'), "
                          "label_display_name('Spoon Records (12)')").fetchone() == (
            "spoon records", "Spoon Records")
    finally:
        db.close()
