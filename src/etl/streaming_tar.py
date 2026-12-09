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


def iter_jsonl_member_zstd(
    path: Path,
    member_suffix: str,
    *,
    start_after: int = 0,
    on_error: Callable[[int], None] | None = None,
    decode: Callable[[bytes], Any] | None = None,
) -> Iterator[tuple[int, Any]]:
    """Yield JSONL rows from the tar.zst member whose name ends in ``member_suffix``.

    The archive is decompressed as a stream, never extracted: ListenBrainz names its
    members under a dated directory, so the member is found by the end of its path
    (``statistics/artists_all_time.jsonl``). Reading stops with the member, so the rest of
    a multi-gigabyte archive is not decompressed. ``start_after``, ``on_error`` and
    ``decode`` work as in :func:`iter_jsonl_member`.
    """
    import zstandard

    with path.open("rb") as handle:
        stream = zstandard.ZstdDecompressor().stream_reader(handle, read_across_frames=True)
        with tarfile.open(fileobj=stream, mode="r|", bufsize=READ_BUFFER) as archive:
            yield from _records_from_archive(
                archive, member_suffix, start_after=start_after, on_error=on_error,
                decode=decode, suffix=True, stop_after=True)


def _records_from_tar_stream(stream, member_name: str, **options):
    with tarfile.open(fileobj=stream, mode="r|", bufsize=READ_BUFFER) as archive:
        yield from _records_from_archive(archive, member_name, **options)


def _is_member(name: str, wanted: str, suffix: bool) -> bool:
    name = name.lstrip("./")
    # A suffix starts at a path component: ``statistics/a.jsonl`` is not ``xstatistics/a.jsonl``.
    return name == wanted or (suffix and name.endswith(f"/{wanted}"))


def _records_from_archive(archive, member_name: str, *, start_after: int, on_error, decode,
                          suffix: bool = False, stop_after: bool = False):
    found = False
    for member in archive:
        if not _is_member(member.name, member_name, suffix) or not member.isfile():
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
        if stop_after:
            break
        # Continue through the archive trailer so the external xz process can
        # finish and report CRC/decompression errors instead of being SIGPIPE'd.
    if not found:
        raise FileNotFoundError(f"Archive does not contain {member_name}")
