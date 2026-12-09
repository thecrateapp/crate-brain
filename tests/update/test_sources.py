"""Finding the newest verifiable dump of each source, without the network."""
from __future__ import annotations

from datetime import date

import httpx
import pytest

from src.update import sources

MB = "https://data.metabrainz.org/pub/musicbrainz/data/json-dumps/"
WD = "https://dumps.wikimedia.org/wikidatawiki/entities/"
MB_NAMES = ("artist", "release-group", "release", "label", "work", "event")


def pages(content: dict[str, str]):
    def fetch(url: str) -> str:
        if url not in content:
            raise sources.NotFound(url)
        return content[url]
    return fetch


def discogs_url(day: str) -> str:
    return f"https://data.discogs.com/?download=data%2F{day[:4]}%2Fdiscogs_{day}_CHECKSUM.txt"


def discogs_sums(day: str) -> str:
    return "".join(f"{letter * 64}  discogs_{day}_{kind}.xml.gz\n" for letter, kind in
                   (("a", "artists"), ("b", "labels"), ("c", "masters"), ("d", "releases")))


def musicbrainz_pages(names=MB_NAMES):
    sums = "".join(f"{'a' * 64} *{name}.tar.xz\n" for name in names)
    return {f"{MB}LATEST": "20261202-001001\n", f"{MB}20261202-001001/SHA256SUMS": sums}


def test_musicbrainz_checksum_lines_with_asterisk():
    release = sources.musicbrainz(pages(musicbrainz_pages()))
    assert (release.source, release.version) == ("musicbrainz", "20261202-001001")
    assert [f.target for f in release.files] == [f"{name}.tar.xz" for name in MB_NAMES]
    first = release.files[0]
    assert (first.algorithm, first.digest) == ("sha256", "a" * 64)
    assert first.url == f"{MB}20261202-001001/artist.tar.xz"


LB = "https://data.metabrainz.org/pub/musicbrainz/listenbrainz/fullexport/"
OLD, NEW = "listenbrainz-dump-2759-20261101-000003-full", "listenbrainz-dump-2789-20261115-000003-full"


def listenbrainz_pages(*directories, digest=None, missing=()):
    """An index of ``directories`` and, for each, a statistics archive with its checksum."""
    content = {LB: "".join(f'<a href="{directory}/">{directory}/</a>\n'
                           for directory in directories)}
    for directory in directories:
        stamp = directory.split("-", 3)[3].removesuffix("-full")
        name = f"listenbrainz-statistics-dump-{stamp}.tar.zst"
        if directory not in missing:
            content[f"{LB}{directory}/{name}.sha256"] = digest or f"{'c' * 64}\n"
    return content


def test_the_newest_full_export_is_chosen():
    release = sources.listenbrainz(pages(listenbrainz_pages(OLD, NEW)))
    assert (release.source, release.version) == ("listenbrainz", "20261115-000003")
    (archive,) = release.files
    name = "listenbrainz-statistics-dump-20261115-000003.tar.zst"
    assert (archive.name, archive.url) == (name, f"{LB}{NEW}/{name}")
    assert (archive.algorithm, archive.digest) == ("sha256", "c" * 64)
    assert archive.target == "listenbrainz-statistics.tar.zst"


def test_an_export_still_being_written_gives_way_to_the_previous_one():
    release = sources.listenbrainz(pages(listenbrainz_pages(OLD, NEW, missing={NEW})))
    assert release.version == "20261101-000003"


def test_a_bare_digest_file_verifies_the_archive():
    named = f"{'d' * 64}  listenbrainz-statistics-dump-20261115-000003.tar.zst\n"
    for text in (f"{'d' * 64}\n", f"{'d' * 64}", named):
        release = sources.listenbrainz(pages(listenbrainz_pages(NEW, digest=text)))
        assert release.files[0].digest == "d" * 64


def test_a_digest_file_that_is_not_a_digest_cannot_be_used():
    assert sources.listenbrainz(pages(listenbrainz_pages(NEW, digest="<html>oops</html>"))) is None


def test_no_listenbrainz_dump_is_none():
    assert sources.listenbrainz(pages({})) is None
    assert sources.listenbrainz(pages({LB: "<html>nothing here</html>"})) is None
    assert sources.listenbrainz(pages(listenbrainz_pages(NEW, missing={NEW}))) is None


def test_the_musicbrainz_release_lists_work_and_event():
    release = sources.musicbrainz(pages(musicbrainz_pages()))
    assert {"work.tar.xz", "event.tar.xz"} <= {f.target for f in release.files}


@pytest.mark.parametrize("missing", ("work", "event"))
def test_musicbrainz_without_work_or_event_cannot_be_used(missing):
    names = tuple(name for name in MB_NAMES if name != missing)
    assert sources.musicbrainz(pages(musicbrainz_pages(names))) is None


def test_musicbrainz_missing_an_archive_cannot_be_used():
    assert sources.musicbrainz(pages(musicbrainz_pages(MB_NAMES[:3]))) is None


def test_discogs_takes_the_current_month():
    release = sources.discogs(pages({discogs_url("20261201"): discogs_sums("20261201")}),
                              date(2026, 12, 4))
    assert release.version == "20261201"
    assert [f.name for f in release.files] == [
        f"discogs_20261201_{kind}.xml.gz" for kind in ("artists", "masters", "releases")]
    assert release.files[0].target == release.files[0].name
    assert release.files[0].url == ("https://data.discogs.com/?download="
                                    "data%2F2026%2Fdiscogs_20261201_artists.xml.gz")


@pytest.mark.parametrize("today,previous", [(date(2026, 12, 1), "20261101"),
                                            (date(2027, 1, 1), "20261201")])
def test_discogs_falls_back_to_previous_month(today, previous):
    release = sources.discogs(pages({discogs_url(previous): discogs_sums(previous)}), today)
    assert release.version == previous


def test_discogs_without_checksums_cannot_be_used():
    assert sources.discogs(pages({discogs_url("20261201"): "<html>nothing</html>"}),
                           date(2026, 12, 4)) is None


def wikidata_pages(listed: dict[str, str]):
    index = "".join(f'<a href="{day}/">{day}/</a>\n' for day in listed)
    found = {WD: index}
    for day, kind in listed.items():
        found[f"{WD}{day}/wikidata-{day}-sha1sums.txt"] = (
            f"{'e' * 40}  wikidata-{day}-{kind}.json.bz2\n")
    return found


def test_wikidata_takes_the_newest_dump_its_checksums_cover():
    release = sources.wikidata(pages(wikidata_pages(
        {"20261123": "all", "20261130": "all", "20261202": "lexemes"})))
    assert release.version == "20261130"
    [dump] = release.files
    assert (dump.target, dump.algorithm, dump.digest) == ("latest-all.json.bz2", "sha1", "e" * 40)
    assert dump.url == f"{WD}20261130/wikidata-20261130-all.json.bz2"


def test_wikidata_without_a_covering_checksum_is_none():
    assert sources.wikidata(pages(wikidata_pages({"20261202": "lexemes"}))) is None


def test_a_server_error_is_not_mistaken_for_a_missing_dump():
    def fetch(url):
        raise sources.FetchError("503")
    with pytest.raises(sources.FetchError):
        sources.discogs(fetch, date(2026, 12, 4))


@pytest.mark.parametrize("status,error", [(404, sources.NotFound), (403, sources.NotFound),
                                          (503, sources.FetchError)])
def test_http_fetch_tells_missing_from_broken(status, error):
    seen = []

    def handler(request):
        seen.append(request.headers["user-agent"])
        return httpx.Response(status)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(error) as raised:
            sources.http_fetch(client)("https://example.invalid/x")
    assert type(raised.value) is error
    assert seen == [sources.USER_AGENT]
