"""Activating a received catalogue: verified, atomic, rolled back when unhealthy."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from src.publish.activate import activate_once, prepare

OLDER, OLD, NEW = "2027-01-01", "2027-02-01", "2027-03-01"


def name(version):
    return f"catalog-{version}.sqlite"


def serve(root: Path, version: str) -> None:
    link = root / "catalog.sqlite"
    if link.is_symlink():
        link.unlink()
    link.symlink_to(name(version))


def install(root: Path, *versions: str) -> None:
    for version in versions:
        (root / name(version)).write_text(version)
    serve(root, versions[-1])


def receive(root: Path, version: str, *, content: str | None = None, digest: str | None = None,
            with_checksum: bool = True) -> None:
    incoming = root / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    content = content or version
    (incoming / name(version)).write_text(content)
    if with_checksum:
        (incoming / f"{name(version)}.sha256").write_text(
            f"{digest or hashlib.sha256(content.encode()).hexdigest()}  {name(version)}\n")


def served(root: Path) -> str:
    return os.readlink(root / "catalog.sqlite")


def catalogs(root: Path) -> list[str]:
    return sorted(path.name for path in root.glob("catalog-*.sqlite"))


def healthy(root: Path):
    return lambda: served(root)[len("catalog-"):-len(".sqlite")]


def status(root: Path) -> dict:
    return json.loads((root / "status" / "status.json").read_text())


@pytest.fixture
def root(tmp_path):
    install(tmp_path, OLD)
    return tmp_path


def test_file_without_checksum_is_left_alone(root):
    receive(root, NEW, with_checksum=False)
    assert activate_once(root, healthy(root)) is None
    assert (root / "incoming" / name(NEW)).exists() and served(root) == name(OLD)


def test_preparing_creates_the_directories_the_sender_writes_to(tmp_path):
    prepare(tmp_path)
    assert (tmp_path / "incoming").is_dir() and (tmp_path / "status").is_dir()


def test_nothing_received_does_nothing(root):
    assert activate_once(root, healthy(root)) is None


def test_a_verified_catalog_is_activated(root):
    receive(root, NEW)
    result = activate_once(root, healthy(root))
    assert (result.version, result.state) == (NEW, "active")
    assert served(root) == name(NEW) and list((root / "incoming").iterdir()) == []
    assert (status(root)["version"], status(root)["state"]) == (NEW, "active")
    assert (root / name(NEW)).stat().st_mode & 0o044 == 0o044


def test_checksum_mismatch_is_rejected_and_served_version_stays(root):
    receive(root, NEW, digest="0" * 64)
    assert activate_once(root, healthy(root)).state == "rejected"
    assert served(root) == name(OLD) and catalogs(root) == [name(OLD)]
    assert list((root / "incoming").iterdir()) == []


def test_unhealthy_service_is_rolled_back(root):
    receive(root, NEW)
    result = activate_once(root, lambda: OLD, timeout_s=0)
    assert result.state == "rolled_back"
    assert served(root) == name(OLD) and catalogs(root) == [name(OLD)]
    assert status(root)["state"] == "rolled_back"


def test_a_health_check_that_fails_counts_as_unhealthy(root):
    receive(root, NEW)

    def broken():
        raise ConnectionError("down")

    assert activate_once(root, broken, timeout_s=0).state == "rolled_back"
    assert served(root) == name(OLD)


def test_the_first_activation_can_be_rolled_back_to_nothing(tmp_path):
    receive(tmp_path, NEW)
    assert activate_once(tmp_path, lambda: "none", timeout_s=0).state == "rolled_back"
    assert not (tmp_path / "catalog.sqlite").is_symlink() and catalogs(tmp_path) == []


def test_activation_keeps_new_and_previous_only(tmp_path):
    install(tmp_path, OLDER, OLD)
    (tmp_path / "keep-me.sqlite").write_text("by hand")
    receive(tmp_path, NEW)
    activate_once(tmp_path, healthy(tmp_path))
    assert catalogs(tmp_path) == [name(OLD), name(NEW)]
    assert (tmp_path / "keep-me.sqlite").exists()


def test_sending_the_served_catalog_again_changes_nothing(root):
    receive(root, OLD)
    assert activate_once(root, healthy(root)).state == "active"
    assert served(root) == name(OLD) and catalogs(root) == [name(OLD)]


def test_a_different_file_under_an_existing_name_never_replaces_it(root):
    receive(root, OLD, content="another")
    assert activate_once(root, healthy(root)).state == "rejected"
    assert (root / name(OLD)).read_text() == OLD


@pytest.mark.parametrize("filename", ["evil.sqlite", "catalog.sqlite", "catalog-latest.sqlite"])
def test_only_dated_catalog_names_are_accepted(root, filename):
    (root / "incoming").mkdir()
    (root / "incoming" / filename).write_text("x")
    (root / "incoming" / f"{filename}.sha256").write_text(
        f"{hashlib.sha256(b'x').hexdigest()}  {filename}\n")
    assert activate_once(root, healthy(root)).state == "rejected"
    assert served(root) == name(OLD) and (root / name(OLD)).read_text() == OLD
    assert list((root / "incoming").iterdir()) == []


def test_a_checksum_without_its_file_is_rejected(root):
    receive(root, NEW)
    (root / "incoming" / name(NEW)).unlink()
    assert activate_once(root, healthy(root)).state == "rejected"
    assert served(root) == name(OLD)
