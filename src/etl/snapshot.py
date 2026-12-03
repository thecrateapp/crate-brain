"""Resumable Parquet snapshots of one source, checkpointed by a manifest.

A batch is durable only once the manifest cites its parts: parts are written to
a temporary name and renamed first, then the manifest is replaced the same way.
A crash in between leaves an uncited part that is ignored and later overwritten.

A source without a dump cannot resume. :class:`SnapshotWriter` discards the current
one as soon as it starts; :func:`replacing_writer` keeps it until the new one is done.
"""
from __future__ import annotations

import json
import os
import resource
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import pyarrow as pa
import pyarrow.parquet as pq

MANIFEST = "manifest.json"
MAX_ERROR_POSITIONS = 100


class SourceError(RuntimeError):
    """A source cannot be imported or read as it is."""


def read_manifest(root: Path, source: str) -> dict | None:
    path = Path(root) / source / MANIFEST
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def part_paths(root: Path, source: str, table: str) -> list[Path]:
    """Return only the parts the manifest cites."""
    manifest = read_manifest(root, source)
    if manifest is None:
        return []
    return [Path(root) / source / name for name in manifest["parts"].get(table, [])]


def run_extraction(writer: "SnapshotWriter",
                   records: Callable[[int, Callable[[int], None]], Iterable[tuple[int, Any]]],
                   convert: Callable[[Any], dict[str, list[dict]] | None]) -> dict:
    """Feed ``records(resume_after, on_error)`` into ``writer`` and finish it.

    ``convert`` returns the table rows of one record, or ``None`` if it is bad.
    """
    if writer.completed:
        print(f"{writer.source}: already complete", flush=True)
        return read_manifest(writer.directory.parent, writer.source)
    for position, record in records(writer.resume_after, writer.error):
        rows = convert(record)
        if rows is None:
            writer.error(position)
            rows = {}
        writer.add(position, rows)
    return writer.finish(writer.position)


def _replace_durably(temporary: Path, target: Path) -> None:
    with temporary.open("rb") as handle:
        os.fsync(handle.fileno())
    os.replace(temporary, target)


def _write_manifest(directory: Path, manifest: dict) -> None:
    temporary = directory / f"{MANIFEST}.tmp"
    temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    _replace_durably(temporary, directory / MANIFEST)


class SnapshotWriter:
    """Write one source. Bad records are limited to ``max_error_ratio`` of the position
    reached, or of the records reported through :meth:`count_decoded` when
    ``errors_over_decoded`` is set, for sources that decode only some of their input.
    """

    def __init__(self, root: Path, source: str, dump: Path | None,
                 schemas: dict[str, pa.Schema], batch_records: int = 50_000,
                 max_error_ratio: float = 0.001, errors_over_decoded: bool = False) -> None:
        self.directory = Path(root) / source
        self.directory.mkdir(parents=True, exist_ok=True)
        self.source = source
        self.schemas = schemas
        self.batch_records = batch_records
        self.max_error_ratio = max_error_ratio
        self.errors_over_decoded = errors_over_decoded
        if dump is None:
            self._discard()
        self.dump = None if dump is None else {"name": Path(dump).name,
                                               "size": Path(dump).stat().st_size}
        manifest = read_manifest(root, source)
        if manifest is not None and manifest["dump"] != self.dump:
            raise SourceError(
                f"{self.directory} was built from {manifest['dump']}, not {self.dump}; "
                "use another snapshot directory")
        manifest = manifest or {}
        self.parts: dict[str, list[str]] = {
            table: list(manifest.get("parts", {}).get(table, [])) for table in schemas}
        self.resume_after: int = manifest.get("position", 0)
        self.completed: bool = manifest.get("completed", False)
        self.errors: int = manifest.get("errors", 0)
        self.error_positions: list[int] = list(manifest.get("error_positions", []))
        self.decoded: int = manifest.get("decoded", 0)
        self._buffer: dict[str, list[dict]] = {table: [] for table in schemas}
        self._last_flush = self.resume_after
        self.position: int = self.resume_after

    def add(self, position: int, rows: dict[str, list[dict]]) -> None:
        """Record the rows of one input record; ``position`` is that record."""
        self.position = max(self.position, position)
        for table, values in rows.items():
            self._buffer[table].extend(values)
        if position - self._last_flush >= self.batch_records:
            self._flush(position, completed=False)

    def count_decoded(self) -> None:
        """Count one record handed to the decoder, before knowing whether it is bad."""
        self.decoded += 1

    def error(self, position: int) -> None:
        self.position = max(self.position, position)
        self.errors += 1
        if len(self.error_positions) < MAX_ERROR_POSITIONS:
            self.error_positions.append(position)

    def finish(self, position: int) -> dict:
        examined = self.decoded if self.errors_over_decoded else position
        # Errors with nothing examined come from a manifest without a count: fail.
        too_many = self.errors > 0 and (
            examined == 0 or self.errors / examined > self.max_error_ratio)
        for table, schema in self.schemas.items():
            if not self.parts[table] and not self._buffer[table]:
                self._write_part(table, schema.empty_table())
        manifest = self._flush(position, completed=not too_many)
        peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        decoded = f"{self.decoded:,} decoded, " if self.errors_over_decoded else ""
        print(f"{self.source}: {position:,} records, {decoded}{self.errors:,} errors, "
              f"peak memory {peak_mb:,.0f} MB", flush=True)
        if too_many:
            raise SourceError(
                f"{self.source}: {self.errors} bad records in {examined} exceed "
                f"{self.max_error_ratio:.1%}; delete {self.directory} to retry")
        return manifest

    def _discard(self) -> None:
        (self.directory / MANIFEST).unlink(missing_ok=True)
        for pattern in ("*.parquet", "*.tmp"):
            for path in self.directory.glob(pattern):
                path.unlink()

    def _write_part(self, table: str, data: pa.Table) -> None:
        name = f"{table}-{len(self.parts[table]):05d}.parquet"
        temporary = self.directory / f"{name}.tmp"
        pq.write_table(data, temporary)
        _replace_durably(temporary, self.directory / name)
        self.parts[table].append(name)

    def _flush(self, position: int, completed: bool) -> dict:
        for table, schema in self.schemas.items():
            if self._buffer[table]:
                self._write_part(table, pa.Table.from_pylist(self._buffer[table], schema=schema))
                self._buffer[table] = []
        manifest = {
            "source": self.source, "dump": self.dump, "parts": self.parts,
            "position": position, "errors": self.errors,
            "error_positions": self.error_positions, "completed": completed,
        }
        if self.errors_over_decoded:
            manifest["decoded"] = self.decoded
        _write_manifest(self.directory, manifest)
        self._last_flush = position
        self.completed = completed
        return manifest


@contextmanager
def replacing_writer(root: Path, source: str, schemas: dict[str, pa.Schema],
                     batch_records: int = 50_000) -> Iterator[SnapshotWriter]:
    """A writer for a source without a dump that replaces the current one only when done.

    The new parts go into a subdirectory of ``<root>/<source>``. Leaving the block with
    the writer finished replaces the source manifest in one step, citing them, and then
    removes the parts the previous manifest cited. Any other exit removes the new parts
    and leaves the previous source as it was. A killed process leaves its subdirectory
    behind, cited by nothing.
    """
    directory = Path(root) / source
    directory.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix=f"{source}-", dir=directory))
    try:
        writer = SnapshotWriter(directory, run.name, None, schemas, batch_records)
        yield writer
        if not writer.completed:
            raise SourceError(f"{source} under {root} was not finished; nothing replaced")
    except BaseException:
        shutil.rmtree(run, ignore_errors=True)
        if not any(directory.iterdir()):
            directory.rmdir()
        raise
    previous = read_manifest(root, source)
    manifest = read_manifest(directory, run.name)
    manifest["source"] = source
    manifest["parts"] = {table: [f"{run.name}/{name}" for name in names]
                         for table, names in manifest["parts"].items()}
    (run / MANIFEST).unlink()
    _write_manifest(directory, manifest)
    if previous is not None:
        _remove_parts(directory, previous)


def _remove_parts(directory: Path, manifest: dict) -> None:
    """Delete the parts a replaced manifest cited, and the subdirectories left empty."""
    for names in manifest["parts"].values():
        for name in names:
            path = directory / name
            path.unlink(missing_ok=True)
            if path.parent != directory and path.parent.is_dir() and not any(path.parent.iterdir()):
                path.parent.rmdir()
