"""Send a catalogue to the server and wait for it to be activated.

The target is an rsync destination, local or remote, given in
``CRATE_BRAIN_PUSH_TARGET``; it only ever receives files. The catalogue goes to
``incoming/`` and its checksum after it, which tells the activator the transfer is
complete. The verdict is read back from ``status/status.json``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

from src.catalog.names import DATED
from src.publish.activate import CHECKSUM, INCOMING, STATUS, Status

TARGET_VARIABLE = "CRATE_BRAIN_PUSH_TARGET"
# Seconds without data after which rsync gives up.
IDLE_TIMEOUT = 600


class PushError(RuntimeError):
    """The server did not take the catalogue into service."""


Runner = Callable[..., subprocess.CompletedProcess]


def _rsync(run: Runner, source: str, destination: str) -> subprocess.CompletedProcess:
    return run(["rsync", "--partial", "--times", f"--timeout={IDLE_TIMEOUT}", source,
                destination], capture_output=True, text=True)


def _upload(run: Runner, source: Path, destination: str) -> None:
    result = _rsync(run, str(source), destination)
    if result.returncode:
        raise PushError(f"sending {source.name} failed ({result.returncode}): {result.stderr}")


def _read_status(run: Runner, base: str, directory: Path) -> dict | None:
    copy = directory / "status.json"
    copy.unlink(missing_ok=True)
    result = _rsync(run, base + STATUS.as_posix(), str(copy))
    if result.returncode or not copy.exists():
        return None  # Not written yet, or the server cannot be reached right now.
    try:
        return json.loads(copy.read_text(encoding="utf-8"))
    except ValueError:
        return None


def push(catalog: Path, target: str, *, run: Runner = subprocess.run,
         timeout_s: float = 1800, poll_s: float = 10) -> Status:
    catalog = Path(catalog).resolve()
    if not DATED.fullmatch(catalog.name):
        raise PushError(f"only a dated catalog can be sent, not {catalog.name}")
    version = catalog.name.removeprefix("catalog-").removesuffix(".sqlite")
    base = target if target.endswith((":", "/")) else f"{target}/"
    with catalog.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    with tempfile.TemporaryDirectory(prefix="push-") as work:
        work = Path(work)
        # A verdict already there is about an earlier transfer.
        earlier = _read_status(run, base, work)
        _upload(run, catalog, f"{base}{INCOMING}/{catalog.name}")
        signal = work / f"{catalog.name}{CHECKSUM}"
        signal.write_text(f"{digest}  {catalog.name}\n", encoding="utf-8")
        _upload(run, signal, f"{base}{INCOMING}/{signal.name}")
        deadline = time.monotonic() + timeout_s
        while True:
            status = _read_status(run, base, work)
            if status and status != earlier and status.get("version") == version:
                break
            if time.monotonic() >= deadline:
                raise PushError(f"no answer about {version} after {timeout_s:.0f} s")
            time.sleep(poll_s)
    result = Status(version, status["state"], status.get("detail", ""))
    if result.state != "active":
        raise PushError(f"{version} was {result.state}: {result.detail}")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path,
                        default=Path("data/processed/catalog/catalog.sqlite"))
    args = parser.parse_args()
    target = os.environ.get(TARGET_VARIABLE)
    if not target:
        parser.error(f"set {TARGET_VARIABLE} to the rsync destination of the server")
    status = push(args.catalog, target)
    print(f"{status.version} is {status.state} on the server")


if __name__ == "__main__":
    main()
