"""Download one dump, verify it and only then replace the file in use.

The partial file is named after the expected digest, so bytes of two different
dumps are never joined. Replacing is permanent: the previous dump of that target
(for Discogs, the earlier months of that kind) is deleted once the new one has
been verified. A registry remembers what each target holds.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import httpx

from src.update.sources import USER_AGENT, DumpFile

# Left free beyond the download: the snapshot and catalogue of an update need it.
MARGIN_BYTES = 40 * 10**9
DISCOGS_TARGET = re.compile(r"discogs_\d{8}_([a-z]+)\.xml\.gz")


class DownloadError(RuntimeError):
    """The dump was not replaced."""


def free_bytes(directory: Path) -> int:
    return shutil.disk_usage(directory).free


def _require_space(directory: Path, needed: int, margin: int) -> None:
    free = free_bytes(directory)
    if free < needed + margin:
        raise DownloadError(f"not enough space in {directory}: {free:,} bytes free, "
                            f"{needed + margin:,} needed")


def _digest(path: Path, algorithm: str) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, algorithm).hexdigest()


def registry_path(data_dir: Path) -> Path:
    return Path(data_dir) / "downloads" / "registry.json"


def read_registry(data_dir: Path) -> dict[str, dict]:
    path = registry_path(data_dir)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _register(data_dir: Path, dump: DumpFile) -> None:
    registry = read_registry(data_dir)
    registry[dump.target] = {"name": dump.name, "algorithm": dump.algorithm,
                             "digest": dump.digest,
                             "size": (data_dir / dump.target).stat().st_size}
    path = registry_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(registry, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def is_current(dump: DumpFile, data_dir: Path) -> bool:
    """Whether the target already holds this dump, hashing it if nobody recorded it."""
    data_dir = Path(data_dir)
    target = data_dir / dump.target
    if not target.is_file():
        return False
    known = read_registry(data_dir).get(dump.target)
    if known and known["size"] == target.stat().st_size:
        return known["digest"] == dump.digest
    if _digest(target, dump.algorithm) != dump.digest:
        return False
    _register(data_dir, dump)
    return True


def _receive(dump: DumpFile, part: Path, client: httpx.Client, margin: int) -> None:
    have = part.stat().st_size if part.exists() else 0
    # The dumps are already compressed, and the digest is of the bytes as stored.
    headers = {"user-agent": USER_AGENT, "accept-encoding": "identity",
               **({"range": f"bytes={have}-"} if have else {})}
    with client.stream("GET", dump.url, headers=headers, follow_redirects=True) as response:
        if have and response.status_code == 416:
            return  # Nothing left to send; the digest decides whether the part is whole.
        if response.status_code not in (200, 206):
            raise DownloadError(f"{dump.url}: {response.status_code}")
        resumed = response.status_code == 206
        length = int(response.headers.get("content-length", 0))
        _require_space(part.parent, length, margin)
        with part.open("ab" if resumed else "wb") as handle:
            # As received: regrouping into larger chunks would lose the last one
            # of an interrupted download.
            for chunk in response.iter_raw():
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())


def _drop_superseded(data_dir: Path, target: str) -> None:
    kind = DISCOGS_TARGET.fullmatch(target)
    if not kind:
        return  # Fixed names are replaced by the rename itself.
    for path in data_dir.glob(f"discogs_*_{kind.group(1)}.xml.gz"):
        if path.name != target and DISCOGS_TARGET.fullmatch(path.name):
            path.unlink()
            print(f"Deleted superseded dump {path}", flush=True)


def fetch_file(dump: DumpFile, data_dir: Path, client: httpx.Client, *,
               margin_bytes: int = MARGIN_BYTES) -> Path:
    """Make ``data_dir/<target>`` hold ``dump``; the previous file survives any failure."""
    data_dir = Path(data_dir)
    target = data_dir / dump.target
    if is_current(dump, data_dir):
        return target
    downloads = data_dir / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    part = downloads / f"{dump.name}.{dump.digest[:12]}.part"
    for stale in downloads.glob(f"{dump.name}.*.part"):
        if stale != part:
            stale.unlink()
    _require_space(downloads, 0, margin_bytes)
    try:
        _receive(dump, part, client, margin_bytes)
    except (httpx.HTTPError, OSError) as error:
        raise DownloadError(f"{dump.name} was interrupted: {error}") from error
    if _digest(part, dump.algorithm) != dump.digest:
        part.unlink()
        raise DownloadError(f"{dump.name}: {dump.algorithm} digest does not match")
    os.replace(part, target)
    _register(data_dir, dump)
    _drop_superseded(data_dir, dump.target)
    return target
