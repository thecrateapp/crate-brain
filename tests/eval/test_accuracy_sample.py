from __future__ import annotations

import csv
import sys
from datetime import date

import pytest

from src.eval import accuracy_sample
from src.merge import build_canonical
from tests.merge.conftest import build_root
from tests.merge.test_canonical_labels import UA, dated_tables

TODAY = date(2026, 12, 3)


def library_tables():
    """Library tracks on rg1 and rg3; other discs of the label are not in the library."""
    tables = dated_tables()
    tables["local_library"]["tracks"] = [
        {"local_id": local_id, "artist_local_id": 1, "title": title, "artist": "Local A",
         "release_mbid": release}
        for local_id, title, release in (
            (1, "Song (Live)", "r1"), (2, "Plain", "r1"), (3, "Other [Demo]", "r3"))]
    return tables


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory):
    root = build_root(tmp_path_factory.mktemp("sample") / "2026-12-03", library_tables())
    build_canonical.run(root, TODAY, labels=(UA,), scenes=())
    return root


def rows(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_only_library_discs_and_title_marks_are_sampled(snapshot, tmp_path):
    counts = accuracy_sample.sample(snapshot, tmp_path)
    assert counts == {"labels": 2, "titles": 2}
    labels = {row["url"]: row for row in rows(tmp_path / "labels.csv")}
    assert set(labels) == {"https://musicbrainz.org/release-group/rg1",
                           "https://musicbrainz.org/release-group/rg3"}
    first = labels["https://musicbrainz.org/release-group/rg1"]
    assert list(first) == ["artist", "album", "label", "role", "confidence", "first_year",
                           "url", "correct"]
    assert (first["artist"], first["album"], first["label"], first["role"], first["first_year"],
            first["correct"]) == ("Artist A", "rg1", "united artists", "original", "1971", "")
    titles = rows(tmp_path / "titles.csv")
    assert list(titles[0]) == ["artist", "title", "mark", "correct"]
    assert sorted((row["title"], row["mark"], row["correct"]) for row in titles) == [
        ("Other [Demo]", "demo", ""), ("Song (Live)", "live", "")]


def test_the_same_seed_gives_the_same_sample(snapshot, tmp_path):
    for out in ("one", "two"):
        assert accuracy_sample.sample(snapshot, tmp_path / out, size=1, seed=3) == {
            "labels": 1, "titles": 1}
    for name in ("labels.csv", "titles.csv"):
        assert (tmp_path / "one" / name).read_bytes() == (tmp_path / "two" / name).read_bytes()


@pytest.mark.parametrize("name", ["labels.csv", "titles.csv"])
def test_a_sample_is_never_overwritten(snapshot, tmp_path, name):
    (tmp_path / name).write_text("judged", encoding="utf-8")
    with pytest.raises(FileExistsError):
        accuracy_sample.sample(snapshot, tmp_path)
    assert [path.name for path in tmp_path.iterdir()] == [name]
    assert (tmp_path / name).read_text(encoding="utf-8") == "judged"


def judged(path, *answers):
    path.write_text("title,correct\n" + "".join(f"t,{answer}\n" for answer in answers),
                    encoding="utf-8")
    return path


def test_score_counts_the_judged_rows(tmp_path):
    assert accuracy_sample.score(judged(tmp_path / "a.csv", "yes", "no", "")) == (2, 1)


def test_score_rejects_any_other_answer(tmp_path):
    with pytest.raises(ValueError, match="maybe"):
        accuracy_sample.score(judged(tmp_path / "a.csv", "yes", "maybe"))


def test_the_command_samples_and_scores(snapshot, tmp_path, monkeypatch, capsys):
    def run(*arguments):
        monkeypatch.setattr(sys, "argv", ["accuracy_sample", *map(str, arguments)])
        accuracy_sample.main()
        return capsys.readouterr().out

    assert "labels" in run("sample", "--snapshot-dir", snapshot, "--out-dir", tmp_path / "s")
    assert "judged 2, correct 1" in run("score", judged(tmp_path / "a.csv", "YES", " no "))
