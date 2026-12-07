"""Find the newest verifiable dump of each public source.

A source answers with a :class:`Release`, or ``None`` when no dump with a
published checksum covering it can be found. A server that fails is an error, not
a missing dump. Requests identify themselves with a generic user agent.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable

import httpx

USER_AGENT = "catalog-dump-updater/1.0"
MUSICBRAINZ = "https://data.metabrainz.org/pub/musicbrainz/data/json-dumps/"
MUSICBRAINZ_ARCHIVES = ("artist", "release-group", "release", "label", "work", "event")
DISCOGS = "https://data.discogs.com/?download=data%2F"
# The labels dump is not extracted.
DISCOGS_KINDS = ("artists", "masters", "releases")
WIKIDATA = "https://dumps.wikimedia.org/wikidatawiki/entities/"
WIKIDATA_TARGET = "latest-all.json.bz2"
# Dated Wikidata directories looked into, newest first; a month holds about eight.
WIKIDATA_DEPTH = 8
LISTENBRAINZ = "https://data.metabrainz.org/pub/musicbrainz/listenbrainz/fullexport/"
LISTENBRAINZ_TARGET = "listenbrainz-statistics.tar.zst"
# Full exports looked into, newest first: the newest may still be being written.
LISTENBRAINZ_DEPTH = 4
LISTENBRAINZ_DIRECTORY = re.compile(
    r'href="(listenbrainz-dump-(\d+)-(\d{8})-(\d{6})-full)/"')

Fetch = Callable[[str], str]


class FetchError(RuntimeError):
    """A page could not be read."""


class NotFound(FetchError):
    """The page does not exist."""


@dataclass(frozen=True)
class DumpFile:
    name: str
    url: str
    algorithm: str
    digest: str
    # File name under the data directory.
    target: str


@dataclass(frozen=True)
class Release:
    source: str
    version: str
    files: tuple[DumpFile, ...]


def http_fetch(client: httpx.Client) -> Fetch:
    def fetch(url: str) -> str:
        try:
            response = client.get(url, headers={"user-agent": USER_AGENT},
                                  follow_redirects=True)
        except httpx.HTTPError as error:
            raise FetchError(f"{url}: {error}") from error
        # Storage buckets answer 403 for objects that are not there.
        if response.status_code in (403, 404):
            raise NotFound(f"{url}: {response.status_code}")
        if response.status_code != 200:
            raise FetchError(f"{url}: {response.status_code}")
        return response.text
    return fetch


def _checksums(text: str, length: int) -> dict[str, str]:
    """``name -> digest`` from lines of ``<hex>  <name>`` or ``<hex> *<name>``."""
    pattern = re.compile(rf"^([0-9a-f]{{{length}}})\s+\*?(\S+)\s*$", re.MULTILINE)
    return {name: digest for digest, name in pattern.findall(text)}


def musicbrainz(fetch: Fetch) -> Release | None:
    try:
        version = fetch(MUSICBRAINZ + "LATEST").strip()
        if not re.fullmatch(r"\d{8}-\d{6}", version):
            return None
        base = f"{MUSICBRAINZ}{version}/"
        digests = _checksums(fetch(base + "SHA256SUMS"), 64)
    except NotFound:
        return None
    names = [f"{archive}.tar.xz" for archive in MUSICBRAINZ_ARCHIVES]
    if any(name not in digests for name in names):
        return None
    return Release("musicbrainz", version, tuple(
        DumpFile(name, base + name, "sha256", digests[name], name) for name in names))


def discogs(fetch: Fetch, today: date) -> Release | None:
    """This month's dump, else last month's."""
    this_month = today.replace(day=1)
    for month in (this_month, (this_month - timedelta(days=1)).replace(day=1)):
        day = month.strftime("%Y%m%d")
        base = f"{DISCOGS}{month.year}%2F"
        try:
            digests = _checksums(fetch(f"{base}discogs_{day}_CHECKSUM.txt"), 64)
        except NotFound:
            continue
        names = [f"discogs_{day}_{kind}.xml.gz" for kind in DISCOGS_KINDS]
        if all(name in digests for name in names):
            # The file does not name its algorithm; the digest length is SHA-256's.
            return Release("discogs", day, tuple(
                DumpFile(name, base + name, "sha256", digests[name], name) for name in names))
    return None


def _bare_digest(text: str, name: str) -> str | None:
    """The SHA-256 of ``name`` from a checksum file: a bare digest, or ``<digest> <name>``."""
    match = re.fullmatch(r"\s*([0-9a-f]{64})(?:\s+\*?(\S+))?\s*", text)
    if match is None or match.group(2) not in (None, name):
        return None
    return match.group(1)


def listenbrainz(fetch: Fetch) -> Release | None:
    """The statistics archive of the newest full export that has one and its checksum."""
    try:
        index = fetch(LISTENBRAINZ)
    except NotFound:
        return None
    exports = sorted(set(LISTENBRAINZ_DIRECTORY.findall(index)),
                     key=lambda found: (found[2], found[3], int(found[1])), reverse=True)
    for directory, _, day, clock in exports[:LISTENBRAINZ_DEPTH]:
        name = f"listenbrainz-statistics-dump-{day}-{clock}.tar.zst"
        base = f"{LISTENBRAINZ}{directory}/"
        try:
            digest = _bare_digest(fetch(f"{base}{name}.sha256"), name)
        except NotFound:
            continue
        if digest:
            return Release("listenbrainz", f"{day}-{clock}", (DumpFile(
                name, base + name, "sha256", digest, LISTENBRAINZ_TARGET),))
    return None


def wikidata(fetch: Fetch) -> Release | None:
    """The newest dated entity dump that its own checksum file covers."""
    try:
        index = fetch(WIKIDATA)
    except NotFound:
        return None
    days = sorted(set(re.findall(r'href="(\d{8})/"', index)), reverse=True)
    for day in days[:WIKIDATA_DEPTH]:
        try:
            digests = _checksums(fetch(f"{WIKIDATA}{day}/wikidata-{day}-sha1sums.txt"), 40)
        except NotFound:
            continue
        name = f"wikidata-{day}-all.json.bz2"
        if name in digests:
            return Release("wikidata", day, (DumpFile(
                name, f"{WIKIDATA}{day}/{name}", "sha1", digests[name], WIKIDATA_TARGET),))
    return None
