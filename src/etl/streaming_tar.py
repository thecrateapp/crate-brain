"""Helpers for low-memory, optionally parallel MusicBrainz tar.xz reads."""
from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any, Iterator


def iter_jsonl_member(
    path: Path,
    member_name: str,
    *,
    start_after: int = 0,
    xz_threads: int = 0,
) -> Iterator[tuple[int, dict[str, Any]]]:
    """Yield JSONL rows from one tar member without extracting the archive.

    ``xz_threads=0`` delegates decompression to ``xz -T0``. Multi-block
    MusicBrainz archives can then use several decoder workers while the tar
    member and its JSON records remain streamed. Set it to 1 to use Python's
    built-in single-threaded LZMA reader.
    """
    if xz_threads < 0:
        raise ValueError("xz_threads must be zero (all available) or positive")
    executable = shutil.which("xz") if xz_threads != 1 else None
    if executable:
        process = subprocess.Popen(
            [executable, f"-T{xz_threads}", "-dc", "--", str(path)],
            stdout=subprocess.PIPE,
        )
        assert process.stdout is not None
        try:
            yield from _records_from_tar_stream(
                process.stdout, member_name, start_after=start_after
            )
            return_code = process.wait()
            if return_code:
                raise subprocess.CalledProcessError(return_code, process.args)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()
            process.stdout.close()
    else:
        with tarfile.open(path, mode="r|xz") as archive:
            yield from _records_from_archive(
                archive, member_name, start_after=start_after
            )


def _records_from_tar_stream(stream, member_name: str, *, start_after: int):
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        yield from _records_from_archive(archive, member_name, start_after=start_after)


def _records_from_archive(archive, member_name: str, *, start_after: int):
    found = False
    for member in archive:
        if member.name.lstrip("./") != member_name or not member.isfile():
            continue
        found = True
        stream = archive.extractfile(member)
        if stream is None:
            break
        with stream:
            for line_no, line in enumerate(stream, start=1):
                if line_no <= start_after or not line.strip():
                    continue
                row = json.loads(line)
                if isinstance(row, dict):
                    yield line_no, row
        # Continue through the archive trailer so the external xz process can
        # finish and report CRC/decompression errors instead of being SIGPIPE'd.
    if not found:
        raise FileNotFoundError(f"Archive does not contain {member_name}")
