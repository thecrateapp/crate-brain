from __future__ import annotations

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.etl import extract_discogs_releases, extract_mb_labels
from src.etl.snapshot import SourceError, part_paths, read_manifest

# Shaped like the real dump: attributes on <release> and <label>, credits in several places.
RELEASE = (
    '<release id="1">'
    "<artists><artist><id>1</id><name>The Persuader</name></artist></artists>"
    "<title>Stockholm</title>"
    '<labels><label name="Svek" catno="SK032" id="5"/></labels>'
    "<extraartists><artist><id>2</id><role>Written-By</role></artist></extraartists>"
    "<genres><genre>Electronic</genre></genres>"
    "<styles><style>Deep House</style></styles>"
    "<country>Sweden</country><released>1999-03-00</released>"
    '<master_id is_main_release="true">1660109</master_id>'
    "<tracklist><track><artists><artist><id>3</id></artist></artists>"
    "<extraartists><artist><id>4</id></artist></extraartists></track></tracklist>"
    "<companies><company><id>9</id><name>Studio</name><catno/></company></companies>"
    "</release>"
)
BARE = '<release id="7"/>'


def reader(root, source):
    return lambda name: [row for path in part_paths(root, source, name)
                         for row in pq.read_table(path).to_pylist()]


@pytest.fixture
def extract(tmp_path, make_xml_gz):
    def run_on(body, **options):
        dump = make_xml_gz(tmp_path / "releases.xml.gz", "releases", body)
        extract_discogs_releases.run(dump, tmp_path / "snap", **options)
        return reader(tmp_path / "snap", "discogs_release")

    return run_on


@pytest.fixture
def extract_labels(tmp_path, make_tar_xz):
    def run_on(lines):
        dump = make_tar_xz(tmp_path / "label.tar.xz", "mbdump/label", lines)
        extract_mb_labels.run(dump, tmp_path / "snap")
        return reader(tmp_path / "snap", "mb_label")

    return run_on


def url(resource):
    return {"type": "discogs", "url": {"resource": resource}}


def test_release_fields(extract):
    table = extract(RELEASE)
    assert table("releases") == [
        {"release_id": 1, "master_id": 1660109, "year": 1999, "country": "Sweden",
         "unofficial": False}]


def test_extra_artists_are_not_credits(extract):
    table = extract(RELEASE)
    assert [a["discogs_id"] for a in table("artists")] == [1]


def test_master_id_and_year_are_optional(extract):
    table = extract(BARE)
    row = table("releases")[0]
    assert (row["master_id"], row["year"]) == (None, None)


def test_label_attributes(extract):
    table = extract(RELEASE)
    assert [(l["discogs_label_id"], l["name"], l["catalog_number"])
            for l in table("labels")] == [(5, "Svek", "SK032")]


def test_styles_and_genres(extract):
    table = extract(RELEASE)
    assert table("styles") == [{"release_id": 1, "value": "Deep House", "kind": "style"},
                               {"release_id": 1, "value": "Electronic", "kind": "genre"}]


def test_release_without_optional_elements(extract):
    table = extract(BARE)
    assert table("releases") == [
        {"release_id": 7, "master_id": None, "year": None, "country": None,
         "unofficial": False}]
    assert (table("artists"), table("labels"), table("styles")) == ([], [], [])


def formats(*descriptions_per_format):
    return "<formats>" + "".join(
        '<format name="CD" qty="1" text=""><descriptions>'
        + "".join(f"<description>{d}</description>" for d in descriptions)
        + "</descriptions></format>"
        for descriptions in descriptions_per_format) + "</formats>"


@pytest.mark.parametrize("body,unofficial", [
    (formats(["Album", "Unofficial Release"]), True),
    (formats(["Album"], [" Unofficial Release "]), True),
    (formats(["Unofficial remix", "Promo"]), False),
    (formats([]), False),
    # Free text elsewhere in the release is not a format description.
    ("<videos><video><description>Unofficial Release</description></video></videos>"
     "<notes>Unofficial Release</notes>", False)])
def test_unofficial_release_comes_from_format_descriptions(extract, body, unofficial):
    table = extract(f'<release id="1">{body}</release>')
    assert table("releases")[0]["unofficial"] is unofficial


def test_records_survive_element_release(extract):
    body = "".join(RELEASE.replace('<release id="1">', f'<release id="{n}">') for n in range(1, 6))
    table = extract(body, batch_records=2)
    assert [r["release_id"] for r in table("releases")] == [1, 2, 3, 4, 5]
    assert [r["release_id"] for r in table("artists")] == [1, 2, 3, 4, 5]
    assert [r["name"] for r in table("labels")] == ["Svek"] * 5
    assert len(table("styles")) == 10


def test_musicbrainz_label_discogs_link(extract_labels):
    table = extract_labels([{"id": "L1", "name": "Svek",
                             "relations": [url("https://www.discogs.com/label/5")]}])
    assert table("links") == [{"mbid": "L1", "discogs_label_id": 5}]
    assert table("labels") == [{"mbid": "L1", "name": "Svek"}]


def test_only_discogs_label_urls_are_links(extract_labels):
    table = extract_labels([
        {"id": "L1", "name": "A", "relations": [
            url("https://www.discogs.com/label/5"), url("http://www.discogs.com/label/5"),
            url("https://www.discogs.com/label/6"), url("https://www.discogs.com/artist/7"),
            url("https://example.org/label/8"), {"type": "label rename"}, {"url": None}]},
        {"id": "L2", "name": None, "relations": None},
        {"id": "L3", "name": ""},
    ])
    assert table("links") == [{"mbid": "L1", "discogs_label_id": 5},
                              {"mbid": "L1", "discogs_label_id": 6}]
    assert table("labels") == [{"mbid": "L1", "name": "A"}, {"mbid": "L2", "name": None},
                               {"mbid": "L3", "name": None}]


HUGE = "9" * 30
TOO_LONG = "9" * 5000  # beyond what int() accepts from a string


# Discogs writes <master_id>0</master_id> for a release that has no master.
@pytest.mark.parametrize("value", ["0", "", "abc", "²", str(2**63), HUGE, TOO_LONG])
def test_unusable_master_id_is_null(extract, value):
    table = extract(f'<release id="1"><master_id is_main_release="false">{value}</master_id>'
                    "</release>")
    assert table("releases")[0]["master_id"] is None


@pytest.mark.parametrize("released,year", [
    ("1999-03-00", 1999), ("1999", 1999), ("1860-01-01", 1860), ("", None), ("?", None),
    ("197?", None), ("99", None), ("0000-00-00", None), ("1859", None), ("9999-01-01", None),
    ("١٩٩٩", None)])
def test_year_needs_four_plausible_leading_digits(extract, released, year):
    table = extract(f'<release id="1"><released>{released}</released></release>')
    assert table("releases")[0]["year"] == year


@pytest.mark.parametrize("value", [str(2**63), HUGE, TOO_LONG, "²", "0", "x", ""])
def test_unusable_credit_and_label_ids_do_not_abort(extract, value):
    table = extract(
        f'<release id="1"><artists><artist><id>{value}</id></artist><artist><id>8</id></artist>'
        f'<artist/></artists><labels><label name="Svek" catno="SK032" id="{value}"/></labels>'
        "</release>")
    assert [a["discogs_id"] for a in table("artists")] == [8]
    assert [(l["discogs_label_id"], l["name"]) for l in table("labels")] == [(None, "Svek")]


def test_largest_id_that_fits_is_kept(extract):
    table = extract(f'<release id="{2**63 - 1}"/>')
    assert table("releases")[0]["release_id"] == 2**63 - 1


@pytest.mark.parametrize("attribute", ["", 'id="x"', 'id="0"', f'id="{HUGE}"', 'id="²"'])
def test_release_without_usable_id_is_an_error(tmp_path, make_xml_gz, attribute):
    dump = make_xml_gz(tmp_path / "releases.xml.gz", "releases", f"<release {attribute}/>")
    with pytest.raises(SourceError):
        extract_discogs_releases.run(dump, tmp_path / "snap")
    assert read_manifest(tmp_path / "snap", "discogs_release")["error_positions"] == [1]


def test_label_rows_need_an_id_or_a_name_and_are_unique(extract):
    table = extract(
        '<release id="1"><artists><artist><id>3</id></artist><artist><id>3</id></artist></artists>'
        '<labels><label/><label name=" " catno="X" id=""/><label id="5"/>'
        '<label name="Svek" catno="" id="5"/><label name="Svek" id="5"/>'
        '<label name="Svek" catno="SK032" id="5"/></labels>'
        "<styles><style> Techno </style><style>Techno</style><style/><style> </style></styles>"
        "<country> </country></release>")
    assert [(l["discogs_label_id"], l["name"], l["catalog_number"]) for l in table("labels")] == [
        (5, None, None), (5, "Svek", None), (5, "Svek", "SK032")]
    assert [a["discogs_id"] for a in table("artists")] == [3]
    assert [s["value"] for s in table("styles")] == ["Techno"]
    assert table("releases")[0]["country"] is None


def test_empty_tables_keep_their_schema(tmp_path, make_xml_gz):
    dump = make_xml_gz(tmp_path / "releases.xml.gz", "releases", BARE)
    extract_discogs_releases.run(dump, tmp_path / "snap")
    parts = {name: pq.read_table(part_paths(tmp_path / "snap", "discogs_release", name)[0])
             for name in ("releases", "artists", "labels", "styles")}
    assert parts["artists"].schema.names == ["release_id", "discogs_id"]
    assert parts["labels"].schema.names == [
        "release_id", "discogs_label_id", "name", "catalog_number"]
    assert parts["styles"].schema.names == ["release_id", "value", "kind"]
    assert [parts["releases"].schema.field(name).type for name in
            ("release_id", "master_id", "year", "unofficial")] == [
        pa.int64(), pa.int64(), pa.int32(), pa.bool_()]


@pytest.mark.parametrize("value", [str(2**63), HUGE, TOO_LONG, "0", "²"])
def test_unusable_musicbrainz_label_link_is_skipped(extract_labels, value):
    table = extract_labels([{"id": "L1", "name": "Svek", "relations": [
        url(f"https://www.discogs.com/label/{value}"), url("https://www.discogs.com/label/5")]}])
    assert table("links") == [{"mbid": "L1", "discogs_label_id": 5}]


def test_musicbrainz_label_without_id_is_an_error(tmp_path, make_tar_xz):
    dump = make_tar_xz(tmp_path / "label.tar.xz", "mbdump/label", [{"name": "Svek"}])
    with pytest.raises(SourceError):
        extract_mb_labels.run(dump, tmp_path / "snap")
    assert read_manifest(tmp_path / "snap", "mb_label")["error_positions"] == [1]
