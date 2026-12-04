"""Resumable, verified dump downloads that never lose the file in use."""
from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from src.update import download
from src.update.download import DownloadError, fetch_file
from src.update.sources import DumpFile

NEW = b"new dump " * 1000


def dump(content=NEW, name="artist.tar.xz", target=None, digest=None):
    return DumpFile(name, f"https://example.invalid/{name}", "sha256",
                    digest or hashlib.sha256(content).hexdigest(), target or name)


class Server:
    """Serves ``content``, honouring ranges, and remembers what was asked."""

    def __init__(self, content=NEW, *, honour_range=True, drop_after=None):
        self.content, self.honour_range, self.drop_after = content, honour_range, drop_after
        self.ranges: list[str | None] = []
        self.client = httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        wanted = request.headers.get("range")
        self.ranges.append(wanted)
        start = int(wanted.split("=")[1].rstrip("-")) if wanted and self.honour_range else 0
        if wanted and self.honour_range and start >= len(self.content):
            return httpx.Response(416)
        body = self.content[start:]
        headers = {"content-length": str(len(body))}
        if self.drop_after is not None:
            def broken(sent=body[:self.drop_after]):
                yield sent
                raise httpx.ReadError("dropped")
            return httpx.Response(200, headers=headers, content=broken())
        # Streamed, as a network response is: bytes given outright count as already read.
        return httpx.Response(206 if start else 200, headers=headers, content=iter([body]))


def old_dump(tmp_path, name="artist.tar.xz"):
    (tmp_path / name).write_bytes(b"old")
    return tmp_path / name


def parts(tmp_path):
    return sorted(path.name for path in (tmp_path / "downloads").glob("*.part"))


def test_downloads_verifies_and_replaces(tmp_path):
    target = old_dump(tmp_path)
    server = Server()
    assert fetch_file(dump(), tmp_path, server.client, margin_bytes=0) == target
    assert target.read_bytes() == NEW and parts(tmp_path) == []
    assert server.ranges == [None]


def test_wrong_digest_keeps_the_old_file(tmp_path):
    target = old_dump(tmp_path)
    with pytest.raises(DownloadError, match="digest"):
        fetch_file(dump(digest="0" * 64), tmp_path, Server().client, margin_bytes=0)
    assert target.read_bytes() == b"old" and parts(tmp_path) == []


def test_interrupted_download_keeps_the_old_file_and_the_part(tmp_path):
    target = old_dump(tmp_path)
    with pytest.raises(DownloadError):
        fetch_file(dump(), tmp_path, Server(drop_after=100).client, margin_bytes=0)
    assert target.read_bytes() == b"old" and len(parts(tmp_path)) == 1


def test_a_part_is_resumed_with_a_range(tmp_path):
    with pytest.raises(DownloadError):
        fetch_file(dump(), tmp_path, Server(drop_after=100).client, margin_bytes=0)
    server = Server()
    fetch_file(dump(), tmp_path, server.client, margin_bytes=0)
    assert server.ranges == ["bytes=100-"]
    assert (tmp_path / "artist.tar.xz").read_bytes() == NEW


def test_bytes_are_stored_as_sent_even_when_labelled_compressed(tmp_path):
    seen = []

    def handler(request):
        seen.append(request.headers["accept-encoding"])
        return httpx.Response(200, headers={"content-encoding": "gzip"}, content=iter([NEW]))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        fetch_file(dump(), tmp_path, client, margin_bytes=0)
    assert seen == ["identity"] and (tmp_path / "artist.tar.xz").read_bytes() == NEW


def test_a_server_ignoring_the_range_restarts_the_part(tmp_path):
    with pytest.raises(DownloadError):
        fetch_file(dump(), tmp_path, Server(drop_after=100).client, margin_bytes=0)
    fetch_file(dump(), tmp_path, Server(honour_range=False).client, margin_bytes=0)
    assert (tmp_path / "artist.tar.xz").read_bytes() == NEW


def test_a_complete_part_needs_no_more_bytes(tmp_path):
    (tmp_path / "downloads").mkdir()
    wanted = dump()
    (tmp_path / "downloads" / f"{wanted.name}.{wanted.digest[:12]}.part").write_bytes(NEW)
    fetch_file(wanted, tmp_path, Server().client, margin_bytes=0)
    assert (tmp_path / "artist.tar.xz").read_bytes() == NEW


def test_changed_upstream_starts_a_new_part(tmp_path):
    with pytest.raises(DownloadError):
        fetch_file(dump(), tmp_path, Server(drop_after=100).client, margin_bytes=0)
    newer = NEW + b"more"
    server = Server(newer)
    fetch_file(dump(newer), tmp_path, server.client, margin_bytes=0)
    assert server.ranges == [None] and parts(tmp_path) == []
    assert (tmp_path / "artist.tar.xz").read_bytes() == newer


def test_not_enough_space_requests_nothing(tmp_path):
    server = Server()
    with pytest.raises(DownloadError, match="space"):
        fetch_file(dump(), tmp_path, server.client, margin_bytes=10**18)
    assert server.ranges == []


def test_a_length_beyond_the_free_space_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(download, "free_bytes", lambda path: 500)
    with pytest.raises(DownloadError, match="space"):
        fetch_file(dump(), tmp_path, Server().client, margin_bytes=0)
    assert parts(tmp_path) == []


def test_a_registered_dump_is_not_downloaded_again(tmp_path):
    fetch_file(dump(), tmp_path, Server().client, margin_bytes=0)
    server = Server()
    fetch_file(dump(), tmp_path, server.client, margin_bytes=10**18)
    assert server.ranges == []


def test_an_unregistered_file_with_the_right_digest_is_kept(tmp_path):
    (tmp_path / "artist.tar.xz").write_bytes(NEW)
    server = Server()
    fetch_file(dump(), tmp_path, server.client, margin_bytes=0)
    assert server.ranges == []
    registry = json.loads((tmp_path / "downloads" / "registry.json").read_text())
    assert registry["artist.tar.xz"]["digest"] == dump().digest


def test_a_new_discogs_month_deletes_the_older_dump_of_that_kind_only(tmp_path):
    for name in ("discogs_20261101_artists.xml.gz", "discogs_20261101_releases.xml.gz"):
        old_dump(tmp_path, name)
    fetch_file(dump(name="discogs_20261201_artists.xml.gz"), tmp_path, Server().client,
               margin_bytes=0)
    assert sorted(path.name for path in tmp_path.glob("discogs_*")) == [
        "discogs_20261101_releases.xml.gz", "discogs_20261201_artists.xml.gz"]


def test_a_failed_discogs_download_deletes_nothing(tmp_path):
    old = old_dump(tmp_path, "discogs_20261101_artists.xml.gz")
    with pytest.raises(DownloadError):
        fetch_file(dump(name="discogs_20261201_artists.xml.gz", digest="0" * 64), tmp_path,
                   Server().client, margin_bytes=0)
    assert old.exists()
