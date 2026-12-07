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
