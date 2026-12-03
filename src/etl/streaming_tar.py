"""Helpers for low-memory, optionally parallel MusicBrainz tar.xz reads."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any, Callable, Iterator

import msgspec

READ_BUFFER = 1 << 20


def iter_jsonl_member(
    path: Path,
    member_name: str,
    *,
    start_after: int = 0,
    xz_threads: int = 0,
    on_error: Callable[[int], None] | None = None,
    decode: Callable[[bytes], Any] | None = None,
) -> Iterator[tuple[int, Any]]:
    """Yield JSONL rows from one tar member without extracting the archive.

    ``xz_threads=0`` delegates decompression to ``xz -T0``. Multi-block
    MusicBrainz archives can then use several decoder workers while the tar
    member and its JSON records remain streamed. Set it to 1 to use Python's
    built-in single-threaded LZMA reader.

    ``decode`` replaces the default JSON-object decoding, for example with a
    typed msgspec decoder. With ``on_error``, a line that cannot be decoded is
    reported by line number and skipped; without it, invalid input raises.
    """
    if xz_threads < 0:
        raise ValueError("xz_threads must be zero (all available) or positive")
    options = {"start_after": start_after, "on_error": on_error, "decode": decode}
    executable = shutil.which("xz") if xz_threads != 1 else None
    if executable:
        process = subprocess.Popen(
            [executable, f"-T{xz_threads}", "-dc", "--", str(path)],
            stdout=subprocess.PIPE,
        )
        assert process.stdout is not None
        try:
            yield from _records_from_tar_stream(process.stdout, member_name, **options)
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
            yield from _records_from_archive(archive, member_name, **options)


def _records_from_tar_stream(stream, member_name: str, **options):
    with tarfile.open(fileobj=stream, mode="r|", bufsize=READ_BUFFER) as archive:
        yield from _records_from_archive(archive, member_name, **options)


def _records_from_archive(archive, member_name: str, *, start_after: int, on_error, decode):
    found = False
    for member in archive:
        if member.name.lstrip("./") != member_name or not member.isfile():
            continue
        found = True
        stream = archive.extractfile(member)
        if stream is None:
            break
        with io.BufferedReader(stream, READ_BUFFER) as lines:
            for line_no, line in enumerate(lines, start=1):
                if line_no <= start_after or not line.strip():
                    continue
                try:
                    row = json.loads(line) if decode is None else decode(line)
                except (ValueError, msgspec.DecodeError):
                    if on_error is None:
                        raise
                    on_error(line_no)
                    continue
                if decode is None and not isinstance(row, dict):
                    if on_error is not None:
                        on_error(line_no)
                    continue
                yield line_no, row
        # Continue through the archive trailer so the external xz process can
        # finish and report CRC/decompression errors instead of being SIGPIPE'd.
    if not found:
        raise FileNotFoundError(f"Archive does not contain {member_name}")
