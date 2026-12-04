"""Sending a catalogue: the checksum goes last, and the server's verdict decides."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from src.publish.activate import activate_once
from src.publish.push import PushError, push
from src.update import run as update

VERSION = "2027-03-01"
NAME = f"catalog-{VERSION}.sqlite"


@pytest.fixture
def catalog(tmp_path):
    path = tmp_path / "local" / NAME
    path.parent.mkdir()
    path.write_bytes(b"catalog " * 100)
    (path.parent / "catalog.sqlite").symlink_to(NAME)
    return path.parent / "catalog.sqlite"


class Rsync:
    """Stands in for rsync: records uploads and plays the server's status file."""

    def __init__(self, state=None, *, fail_on=None, previous=None, version=VERSION):
        self.state, self.fail_on, self.previous = state, fail_on, previous
        self.version = version
        self.uploaded: list[str] = []
        self.sent: dict[str, str] = {}
        self.destinations: list[str] = []

    def __call__(self, command, **options):
        source, destination = command[-2], command[-1]
        if source.endswith("status/status.json"):
            return self._status(Path(destination))
        self.uploaded.append(source)
        self.destinations.append(destination)
        if self.fail_on and source.endswith(self.fail_on):
            return subprocess.CompletedProcess(command, 23, "", "broken pipe")
        if source.endswith(".sha256"):
            self.sent["checksum"] = Path(source).read_text()
        return subprocess.CompletedProcess(command, 0, "", "")

    def _status(self, destination):
        done = any(path.endswith(".sha256") for path in self.uploaded)
        status = ({"version": self.version, "state": self.state, "detail": "why", "at": "later"}
                  if done and self.state else self.previous)
        if status is None:
            return subprocess.CompletedProcess([], 23, "", "no such file")
        destination.write_text(json.dumps(status))
        return subprocess.CompletedProcess([], 0, "", "")


def test_checksum_is_sent_only_after_the_catalog(catalog):
    rsync = Rsync("active")
    assert push(catalog, "dest:", run=rsync, poll_s=0).state == "active"
    assert [Path(source).name for source in rsync.uploaded] == [NAME, f"{NAME}.sha256"]
    assert rsync.destinations == [f"dest:incoming/{NAME}", f"dest:incoming/{NAME}.sha256"]
    digest = hashlib.sha256(catalog.read_bytes()).hexdigest()
    assert rsync.sent["checksum"] == f"{digest}  {NAME}\n"


def test_failed_upload_sends_no_checksum(catalog):
    rsync = Rsync("active", fail_on=NAME)
    with pytest.raises(PushError, match="broken pipe"):
        push(catalog, "dest:", run=rsync, poll_s=0)
    assert len(rsync.uploaded) == 1


@pytest.mark.parametrize("state", ["rejected", "rolled_back"])
def test_bad_activation_is_an_error(catalog, state):
    with pytest.raises(PushError, match=state):
        push(catalog, "dest:", run=Rsync(state), poll_s=0)


def test_no_answer_is_an_error(catalog):
    with pytest.raises(PushError, match="no answer"):
        push(catalog, "dest:", run=Rsync(), poll_s=0, timeout_s=0)


def test_an_earlier_verdict_on_the_same_version_is_not_taken_as_the_answer(catalog):
    stale = {"version": VERSION, "state": "rolled_back", "detail": "", "at": "earlier"}
    with pytest.raises(PushError, match="no answer"):
        push(catalog, "dest:", run=Rsync(previous=stale), poll_s=0, timeout_s=0)


def test_a_verdict_on_another_version_is_not_the_answer(catalog):
    with pytest.raises(PushError, match="no answer"):
        push(catalog, "dest:", run=Rsync("active", version="2027-01-01"), poll_s=0, timeout_s=0)


def test_only_dated_catalogs_are_sent(tmp_path):
    (tmp_path / "scratch.sqlite").write_bytes(b"x")
    rsync = Rsync("active")
    with pytest.raises(PushError, match="dated"):
        push(tmp_path / "scratch.sqlite", "dest:", run=rsync)
    assert rsync.uploaded == []


def test_the_update_publishes_only_with_a_target():
    assert update.server_publisher({}) is None
    assert callable(update.server_publisher({"CRATE_BRAIN_PUSH_TARGET": "dest:"}))


@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync is not installed")
def test_end_to_end_between_local_directories(catalog, tmp_path):
    server = tmp_path / "server"
    (server / "incoming").mkdir(parents=True)
    stop = threading.Event()

    def served():
        return (server / "catalog.sqlite").readlink().name[len("catalog-"):-len(".sqlite")]

    def activator():
        while not stop.wait(0.05):
            activate_once(server, served, timeout_s=5)

    thread = threading.Thread(target=activator)
    thread.start()
    try:
        assert push(catalog, str(server), poll_s=0.05, timeout_s=20).state == "active"
    finally:
        stop.set()
        thread.join()
    assert (server / "catalog.sqlite").read_bytes() == catalog.read_bytes()
