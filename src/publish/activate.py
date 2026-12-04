"""Verify catalogues received in ``incoming/`` and put them into service.

``incoming/<file>.sha256`` says that ``<file>`` has been sent completely. The file
is activated only if its digest matches; the link is swapped atomically, and put
back if the service does not report the new version in time. After an activation
only the new catalogue and the one it replaced remain: **older ones are deleted**.
The outcome goes to ``status/status.json``, which the sender reads back.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal

import httpx

from src.catalog.names import CURRENT, DATED

INCOMING = "incoming"
CHECKSUM = ".sha256"
STATUS = Path("status") / "status.json"
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Status:
    version: str
    state: Literal["active", "rejected", "rolled_back"]
    detail: str = ""


def _report(root: Path, status: Status) -> Status:
    path = root / STATUS
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(
        {**asdict(status), "at": datetime.now().astimezone().isoformat()}), encoding="utf-8")
    os.replace(temporary, path)
    LOGGER.info("%s: %s %s", status.version, status.state, status.detail)
    return status


def _digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _swap(root: Path, target: str | None) -> None:
    """Point the current link at ``target``, atomically; ``None`` removes it."""
    current = root / CURRENT
    if target is None:
        current.unlink(missing_ok=True)
        return
    temporary = root / f".{CURRENT}.link"
    temporary.unlink(missing_ok=True)
    os.symlink(target, temporary)
    os.replace(temporary, current)


def _served(root: Path) -> str | None:
    current = root / CURRENT
    return os.readlink(current) if current.is_symlink() else None


def _healthy(health: Callable[[], str], version: str, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            if health() == version:
                return True
        except Exception as error:  # Whatever fails, the service has not confirmed it.
            LOGGER.warning("health check failed: %s", error)
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)


def _prune(root: Path, keep: set[str]) -> None:
    for path in root.iterdir():
        if DATED.fullmatch(path.name) and path.name not in keep and not path.is_symlink():
            path.unlink()
            LOGGER.info("deleted old catalog %s", path.name)


def prepare(root: Path) -> None:
    """Create the directories the sender writes to and reads from."""
    for directory in (Path(root) / INCOMING, Path(root) / STATUS.parent):
        directory.mkdir(parents=True, exist_ok=True)


def activate_once(root: Path, health: Callable[[], str], *,
                  timeout_s: float = 60) -> Status | None:
    """Handle the first completely received catalogue, if there is one."""
    root = Path(root)
    signals = sorted((root / INCOMING).glob(f"*{CHECKSUM}"))
    if not signals:
        return None
    signal = signals[0]
    name = signal.name[:-len(CHECKSUM)]
    received = signal.with_name(name)
    version = name.removeprefix("catalog-").removesuffix(".sqlite")

    def reject(detail: str) -> Status:
        received.unlink(missing_ok=True)
        signal.unlink(missing_ok=True)
        return _report(root, Status(version, "rejected", detail))

    if not DATED.fullmatch(name):
        return reject("not a dated catalog name")
    if not received.is_file() or received.is_symlink():
        return reject("the catalog was not received")
    expected = (signal.read_text(encoding="utf-8").split() or [""])[0]
    if _digest(received) != expected:
        return reject("sha256 does not match")
    target = root / name
    if target.exists():
        if _digest(target) != expected:
            return reject("another catalog already has this name")
        received.unlink()
    else:
        os.chmod(received, 0o644)
        os.replace(received, target)
    signal.unlink()
    previous = _served(root)
    _swap(root, name)
    if not _healthy(health, version, timeout_s):
        _swap(root, previous)
        if previous != name:
            target.unlink()
        return _report(root, Status(version, "rolled_back",
                                    f"the service did not report it within {timeout_s:.0f} s"))
    if previous != name:
        _prune(root, {name, previous or name})
    return _report(root, Status(version, "active"))


def health_of(url: str) -> Callable[[], str]:
    def health() -> str:
        response = httpx.get(url, timeout=10)
        response.raise_for_status()
        return response.json()["catalog_version"]
    return health


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--health-url", required=True)
    parser.add_argument("--interval", type=float, default=30)
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    health = health_of(args.health_url)
    prepare(args.root)
    while True:
        try:
            activate_once(args.root, health, timeout_s=args.timeout)
        except OSError as error:
            LOGGER.error("activation failed: %s", error)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
