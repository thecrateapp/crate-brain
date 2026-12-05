from __future__ import annotations

import re
import sys
from dataclasses import replace
from datetime import date

import pytest

from src.eval import label_report
from src.merge import build_canonical
from tests.merge.conftest import _mb_label, _release, build_root
from tests.merge.test_canonical_labels import UA, dated_tables

TODAY = date(2026, 12, 3)
UNREVIEWED = replace(UA, reviewed=False)
GHOST = replace(UNREVIEWED, facet="ghost", mbids=("L-NONE",))
REGISTRY = """
[[label]]
facet = "united artists"
mbids = ["11111111-1111-4111-8111-111111111111"]
tag_match = "anywhere"
takes_genre = false
reviewed = false
"""


def library_tables():
    """``dated_tables`` with a library track of rg1, a homonym label and a tag naming one."""
    tables = dated_tables()
    tables["local_library"]["tracks"] = [
        {"local_id": 1, "artist_local_id": 1, "title": "Song (Live)", "artist": "Local A",
         "release_mbid": "r1"}]
    tables["mb_artist"]["tags"] += [
        {"mbid": mbid, "tag": "united artists soul", "votes": 2, "is_genre": False}
        for mbid in "AB"]
    tables["mb_label"]["labels"].append({"mbid": "L-HOMO", "name": "United Artists Records"})
    tables["mb_release"]["releases"].append(_release("rH", "rg4", "Official"))
    tables["mb_release"]["labels"].append(_mb_label("rH", "L-HOMO", "United Artists Records"))
    return tables


@pytest.fixture(scope="module")
def snapshot(tmp_path_factory):
    root = build_root(tmp_path_factory.mktemp("report") / "2026-12-03", library_tables())
    # The canonical tables need no reviewed label for the report.
    build_canonical.run(root, TODAY, labels=(), scenes=())
    return root


def files(root):
    return {path: (path.stat().st_size, path.stat().st_mtime_ns)
            for path in sorted(root.rglob("*"))}


def sections(text):
    parts = re.split(r"^## ", text, flags=re.MULTILINE)[1:]
    return {part.splitlines()[0]: part for part in parts}


@pytest.fixture(scope="module")
def built(snapshot):
    before = files(snapshot)
    text = label_report.report(snapshot, (UNREVIEWED, GHOST), TODAY)
    assert files(snapshot) == before
    return text


def test_every_entry_has_a_section_even_unreviewed(built):
    assert list(sections(built)) == ["Resumen", "united artists", "ghost", "Entradas sin discos"]
    section = sections(built)["united artists"]
    assert "Revisada: no" in section
    assert "`L-UA`: United Artists" in section
    assert re.search(r"Discos: original [1-9]\d*, reedición \d+, sin fecha \d+", section)


def test_the_library_is_counted(built):
    section = sections(built)["united artists"]
    assert "Biblioteca: original 1 álbum (1 track), reedición 0 álbumes (0 tracks)" in section
    assert "Artistas con más en la biblioteca: Artist A (1 track)" in section


def test_homonym_labels_with_editions_are_listed(built):
    assert "United Artists Records `L-HOMO` (1 edición)" in sections(built)["united artists"]


def test_the_tags_the_entry_would_capture_are_listed(built):
    assert "`united artists soul` (2 artistas)" in sections(built)["united artists"]


def test_a_missing_identifier_is_warned_and_the_entry_has_no_discs(built):
    found = sections(built)
    assert "`L-NONE`: ⚠ no está en el volcado" in found["ghost"]
    assert "Discos: original 0, reedición 0, sin fecha 0" in found["ghost"]
    assert "- ghost" in found["Entradas sin discos"]
    assert "- united artists" not in found["Entradas sin discos"]


def run(monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", ["label_report", *map(str, arguments)])
    label_report.main()


def test_the_command_writes_a_report_and_never_replaces_one_unasked(snapshot, tmp_path,
                                                                     monkeypatch):
    registry, out = tmp_path / "labels.toml", tmp_path / "report.md"
    registry.write_text(REGISTRY, encoding="utf-8")
    arguments = ("--snapshot-dir", snapshot, "--out", out, "--labels", registry)
    run(monkeypatch, *arguments)
    assert "## united artists" in out.read_text(encoding="utf-8")
    out.write_text("mine", encoding="utf-8")
    with pytest.raises(SystemExit):
        run(monkeypatch, *arguments)
    assert out.read_text(encoding="utf-8") == "mine"
    run(monkeypatch, *arguments, "--overwrite")
    assert "## united artists" in out.read_text(encoding="utf-8")


def test_a_snapshot_without_canonical_tables_is_a_clear_error(tmp_path):
    root = build_root(tmp_path / "bare", library_tables())
    with pytest.raises(SystemExit, match="canonical"):
        label_report.report(root, (UNREVIEWED,), TODAY)
