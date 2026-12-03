from __future__ import annotations

import pyarrow.parquet as pq
import pytest

from src.etl import extract_discogs_artists, extract_discogs_masters
from src.etl.discogs_xml import iter_xml_records
from src.etl.snapshot import part_paths, read_manifest

MBID = "b071f9fa-14b0-4217-8e97-eb41da73f598"
MASTER = ('<master id="113"><artists><artist><id>3225</id></artist><artist><id>3225</id></artist>'
          "</artists><genres><genre>Electronic</genre></genres>"
          "<styles><style>Techno</style></styles></master>")


def table(root, source, name):
    return [row for path in part_paths(root, source, name) for row in pq.read_table(path).to_pylist()]


def test_nested_artist_elements_are_not_records(tmp_path, make_xml_gz):
    dump = make_xml_gz(tmp_path / "a.xml.gz", "artists",
                       "<artist><id>1</id><members><artist><id>2</id></artist></members></artist>")
    seen = [(n, e.findtext("members/artist/id")) for n, e in iter_xml_records(dump, "artist", "artists")]
    assert seen == [(1, "2")]


def test_iteration_resumes_after_record(tmp_path, make_xml_gz):
    dump = make_xml_gz(tmp_path / "a.xml.gz", "artists",
                       "".join(f"<artist><id>{n}</id></artist>" for n in range(1, 5)))
    assert [n for n, _ in iter_xml_records(dump, "artist", "artists", start_after=2)] == [3, 4]


def test_master_styles_and_genres(tmp_path, make_xml_gz):
    dump = make_xml_gz(tmp_path / "m.xml.gz", "masters", MASTER)
    root = tmp_path / "snap"
    extract_discogs_masters.run(dump, root)

    styles = {(r["master_id"], r["value"], r["kind"]) for r in table(root, "discogs_master", "styles")}
    assert styles == {(113, "Techno", "style"), (113, "Electronic", "genre")}
    assert table(root, "discogs_master", "master_artists") == [{"master_id": 113, "discogs_id": 3225}]


def test_mbid_url_is_optional(tmp_path, make_xml_gz):
    dump = make_xml_gz(
        tmp_path / "a.xml.gz", "artists",
        f"<artist><id>1</id><name>A</name><urls><url>https://musicbrainz.org/artist/{MBID.upper()}</url>"
        "</urls></artist><artist><id>2</id><name>B</name></artist>")
    root = tmp_path / "snap"
    extract_discogs_artists.run(dump, root)

    assert [a["mbid_url"] for a in table(root, "discogs_artist", "artists")] == [MBID, None]


def test_record_without_numeric_id_is_an_error(tmp_path, make_xml_gz):
    good = "".join(f"<artist><id>{n}</id><name>A</name></artist>" for n in range(2000))
    dump = make_xml_gz(tmp_path / "a.xml.gz", "artists", good + "<artist><name>No id</name></artist>")

    assert extract_discogs_artists.run(dump, tmp_path / "snap")["errors"] == 1


def test_truncated_gzip_leaves_source_incomplete(tmp_path, make_xml_gz):
    dump = make_xml_gz(tmp_path / "m.xml.gz", "masters", MASTER * 500)
    data = dump.read_bytes()
    dump.write_bytes(data[: len(data) // 2])
    root = tmp_path / "snap"

    with pytest.raises(Exception):
        extract_discogs_masters.run(dump, root)
    assert not (read_manifest(root, "discogs_master") or {}).get("completed")
