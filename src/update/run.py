"""Update the catalogue from new dumps: one resumable command.

Stages: find the newest verifiable dumps; download them (replacing the old files
for good); extract each source into a new snapshot, linking the ones whose dump
and extractor are unchanged; export the library; build the canonical tables and the
catalogue (which refuses to lose coverage); publish; keep the two newest automatic
snapshots. A failure stops the run and leaves the served catalogue as it was;
continue it with ``--resume``.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Callable

import httpx

from src.etl import extract_local_library
from src.etl.snapshot import read_manifest
from src.publish import push
from src.update import download, pipeline, sources
from src.update.sources import DumpFile, Release

AUTO = "auto"
KEEP_SNAPSHOTS = 2
# Written in a snapshot once its run has finished.
COMPLETED = "completed.json"
DATED = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class Extractor:
    name: str
    module: str
    outputs: tuple[str, ...]
    # Pattern under the data directory; the newest match is read.
    dump: str


def _extractor(name: str, module: str, dump: str, *outputs: str) -> Extractor:
    return Extractor(name, f"src.etl.{module}", outputs or (name,), dump)


EXTRACTORS = (
    _extractor("mb_label", "extract_mb_labels", "label.tar.xz"),
    _extractor("mb_artist", "extract_mb_artists", "artist.tar.xz"),
    _extractor("mb_release_group", "extract_mb_release_groups", "release-group.tar.xz"),
    _extractor("mb_release", "extract_mb_releases", "release.tar.xz"),
    _extractor("mb_work", "extract_mb_works", "work.tar.xz"),
    _extractor("mb_event", "extract_mb_events", "event.tar.xz"),
    _extractor("discogs_artist", "extract_discogs_artists", "discogs_*_artists.xml.gz"),
    _extractor("discogs_master", "extract_discogs_masters", "discogs_*_masters.xml.gz"),
    _extractor("discogs_release", "extract_discogs_releases", "discogs_*_releases.xml.gz"),
    _extractor("wikidata", "extract_wikidata", "latest-all.json.bz2",
               "wikidata_artist", "wikidata_term"),
    _extractor("listenbrainz", "extract_listenbrainz", sources.LISTENBRAINZ_TARGET,
               "lb_artist", "lb_recording"),
)
# A file of each downloaded source. When a source has no verifiable dump the one already
# here is kept; with none here the update stops at the download, before extracting anything.
SOURCE_FILES = {"musicbrainz": "artist.tar.xz", "discogs": "discogs_*_artists.xml.gz",
                "wikidata": "latest-all.json.bz2", "listenbrainz": sources.LISTENBRAINZ_TARGET}


LIBRARY_MODES = ("auto", "off", "required")
LIBRARY_VARIABLE = "CRATE_BRAIN_LIBRARY"


@dataclass(frozen=True)
class Settings:
    data: Path
    today: date
    publish: bool = True
    # The Crate library only adds a priority mark and local tracks; the catalogue is
    # built from the public dumps alone.
    #   auto      use it when its database answers, else reuse the previous snapshot's
    #             copy, else go without
    #   off       never read it, and carry none over
    #   required  as ``auto``, but stop when there is no library at all
    library: str = "auto"

    @property
    def state_path(self) -> Path:
        return self.data / "processed" / "update" / self.today.isoformat() / "state.json"

    @property
    def last_path(self) -> Path:
        """What the last completed run was built from."""
        return self.data / "processed" / "update" / "last.json"

    @property
    def snapshots(self) -> Path:
        return self.data / "processed" / "snapshots" / AUTO

    @property
    def snapshot(self) -> Path:
        return self.snapshots / self.today.isoformat()

    @property
    def catalog_dir(self) -> Path:
        return self.data / "processed" / "catalog"


@dataclass(frozen=True)
class Tools:
    """Everything an update does outside this process, so that tests can replace it."""
    discover: Callable[[], dict[str, Release | None]]
    download: Callable[[DumpFile], object]
    # Runs ``python -m module``; returns its peak memory in MB, if known.
    run_module: Callable[[str, list[str], Path], object]
    library_available: Callable[[], bool]
    publish: Callable[[Path], object] | None = None


def source_files(module: str) -> list[Path]:
    """The file of ``module`` and of every ``src`` module it imports, transitively."""
    pending, found = [module], {}
    while pending:
        name = pending.pop()
        if name in found:
            continue
        spec = importlib.util.find_spec(name)
        if spec is None or spec.origin is None:
            continue
        found[name] = Path(spec.origin)
        for node in ast.walk(ast.parse(found[name].read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("src"):
                pending.append(node.module)
                pending += [f"{node.module}.{alias.name}" for alias in node.names
                            if _is_module(f"{node.module}.{alias.name}")]
    return sorted(found.values())


def _is_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def fingerprint(module: str) -> str:
    digest = hashlib.sha256()
    for path in source_files(module):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def dump_path(data: Path, pattern: str) -> Path:
    matches = sorted(data.glob(pattern))
    if not matches:
        raise FileNotFoundError(f"no dump matches {data / pattern}")
    return matches[-1]


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _write_json(path: Path, content: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(content, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def _previous_snapshot(settings: Settings) -> Path | None:
    recorded = _read_json(settings.last_path).get("snapshot")
    return Path(recorded) if recorded and Path(recorded).is_dir() else None


def _completed(snapshot: Path | None, source: str) -> bool:
    manifest = read_manifest(snapshot, source) if snapshot else None
    return bool(manifest and manifest["completed"])


def _link(previous: Path, snapshot: Path, source: str) -> None:
    """Hard link a source of the previous snapshot: its files are never rewritten."""
    target = snapshot / source
    if target.exists():
        shutil.rmtree(target)  # A link left half made by a failed run of this snapshot.
    shutil.copytree(previous / source, target, copy_function=os.link)
    print(f"{source}: unchanged, linked from {previous.name}", flush=True)


def prune_snapshots(directory: Path, keep: int = KEEP_SNAPSHOTS) -> None:
    """Delete every dated automatic snapshot but the ``keep`` newest completed ones.

    Leftovers of failed runs go too; they must never push out a completed one.
    Anything not named like a date is left alone.
    """
    dated = sorted((path for path in directory.iterdir()
                    if DATED.fullmatch(path.name) and path.is_dir() and not path.is_symlink()),
                   reverse=True)
    kept = [path for path in dated if (path / COMPLETED).exists()][:keep]
    for path in dated:
        if path not in kept:
            shutil.rmtree(path)
            print(f"Deleted old snapshot {path}", flush=True)


def build_stages(settings: Settings, tools: Tools) -> list[pipeline.Stage]:
    snapshot = settings.snapshot

    def launch(context: pipeline.Context, stage: str, module: str, arguments: list[str]) -> None:
        log = context.run_dir / f"{stage.replace(':', '_')}.log"
        peak = tools.run_module(module, arguments, log)
        if peak is not None:
            context.values.setdefault("peak_mb", {})[stage] = peak

    def discover(context: pipeline.Context) -> None:
        releases = tools.discover()
        for source, release in releases.items():
            print(f"{source}: {release.version if release else 'no verifiable dump'}", flush=True)
        digests = {f.target: f.digest for release in releases.values() if release
                   for f in release.files}
        code = {e.name: fingerprint(e.module) for e in EXTRACTORS}
        last = _read_json(settings.last_path)
        if last and last["code"] == code and all(
                last["digests"].get(target) == digest for target, digest in digests.items()):
            raise pipeline.Finished("nothing new")
        context.values.update(
            releases={source: asdict(r) if r else None for source, r in releases.items()},
            digests={**last.get("digests", {}), **digests}, code=code)

    def fetch(source: str) -> pipeline.Stage:
        def stage(context: pipeline.Context) -> None:
            release = context.values["releases"].get(source)
            if release is None:
                if not any(settings.data.glob(SOURCE_FILES[source])):
                    raise RuntimeError(
                        f"{source}: there is no verifiable dump to download and none here; "
                        "every source is required")
                print(f"{source}: keeping the dump already here", flush=True)
                return
            for item in release["files"]:
                tools.download(DumpFile(**item))
        return pipeline.Stage(f"download:{source}", stage)

    def extract(extractor: Extractor) -> pipeline.Stage:
        name = f"extract:{extractor.name}"

        def stage(context: pipeline.Context) -> None:
            dump = dump_path(settings.data, extractor.dump)
            known = download.read_registry(settings.data).get(dump.name, {})
            entry = {"dump": {"name": dump.name, "size": dump.stat().st_size,
                              "digest": known.get("digest")},
                     "code": fingerprint(extractor.module)}
            previous = _previous_snapshot(settings)
            built = _read_json(previous / "fingerprints.json") if previous else {}
            snapshot.mkdir(parents=True, exist_ok=True)
            if (built.get(extractor.name) == entry
                    and all(_completed(previous, source) for source in extractor.outputs)):
                for source in extractor.outputs:
                    _link(previous, snapshot, source)
            else:
                launch(context, name, extractor.module,
                       ["--snapshot-dir", str(snapshot), "--dump", str(dump)])
            made = _read_json(snapshot / "fingerprints.json")
            _write_json(snapshot / "fingerprints.json", {**made, extractor.name: entry})
        return pipeline.Stage(name, stage)

    def library(context: pipeline.Context) -> None:
        if settings.library == "off":
            print("library: off; building from the public dumps alone", flush=True)
            return
        if tools.library_available():
            launch(context, "library", extract_local_library.__name__,
                   ["--snapshot-dir", str(snapshot)])
            return
        previous = _previous_snapshot(settings)
        if _completed(previous, extract_local_library.SOURCE):
            _link(previous, snapshot, extract_local_library.SOURCE)
            return
        if settings.library == "required":
            raise RuntimeError("the library database is unreachable and there is no previous "
                               "library snapshot to reuse")
        print("library: no database and no earlier copy; building from the public dumps "
              "alone (--library required makes this an error)", flush=True)

    def canonical(context: pipeline.Context) -> None:
        launch(context, "canonical", "src.merge.build_canonical",
               ["--snapshot-dir", str(snapshot)])

    def catalog(context: pipeline.Context) -> None:
        # The build compares coverage with the served catalogue before publishing.
        launch(context, "catalog", "src.catalog.build",
               ["--canonical", str(snapshot / "canonical"),
                "--out-dir", str(settings.catalog_dir)])

    def publish(context: pipeline.Context) -> None:
        if not settings.publish or tools.publish is None:
            reason = ("--no-publish" if not settings.publish
                      else f"{push.TARGET_VARIABLE} is not set")
            print(f"not publishing to the server: {reason}", flush=True)
            return
        tools.publish(settings.catalog_dir / "catalog.sqlite")

    def finish(context: pipeline.Context) -> None:
        built = {"digests": context.values["digests"], "code": context.values["code"],
                 "snapshot": str(snapshot)}
        _write_json(snapshot / COMPLETED, built)
        _write_json(settings.last_path, built)
        prune_snapshots(settings.snapshots)

    return [pipeline.Stage("discover", discover),
            *(fetch(source) for source in SOURCE_FILES),
            *(extract(extractor) for extractor in EXTRACTORS),
            pipeline.Stage("library", library), pipeline.Stage("canonical", canonical),
            pipeline.Stage("catalog", catalog), pipeline.Stage("publish", publish),
            pipeline.Stage("finish", finish)]


def run_module(module: str, arguments: list[str], log: Path) -> int:
    """Run ``python -m module`` into ``log``; return its peak memory in MB."""
    with log.open("w", encoding="utf-8") as handle:
        process = subprocess.Popen([sys.executable, "-m", module, *arguments], stdout=handle,
                                   stderr=subprocess.STDOUT)
        _, status, usage = os.wait4(process.pid, 0)
    process.returncode = os.waitstatus_to_exitcode(status)
    if process.returncode:
        tail = log.read_text(encoding="utf-8", errors="replace")[-2_000:]
        raise RuntimeError(f"{module} failed with {process.returncode}; see {log}\n{tail}")
    return usage.ru_maxrss // 1024


def discover_all(client: httpx.Client, today: date) -> dict[str, Release | None]:
    fetch = sources.http_fetch(client)
    return {"musicbrainz": sources.musicbrainz(fetch),
            "discogs": sources.discogs(fetch, today),
            "wikidata": sources.wikidata(fetch),
            "listenbrainz": sources.listenbrainz(fetch)}


def check_report(data: Path, releases: dict[str, Release | None],
                 size_of: Callable[[str], int | None], free: int) -> str:
    """What an update would download, without downloading or hashing anything."""
    registry = download.read_registry(data)
    lines, total = [], 0
    for source, release in releases.items():
        if release is None:
            lines.append(f"{source}: no verifiable dump; the one here would be kept")
            continue
        lines.append(f"{source}: {release.version}")
        for item in release.files:
            known = registry.get(item.target, {})
            if known.get("digest") == item.digest and (data / item.target).is_file():
                lines.append(f"  {item.name}: up to date")
                continue
            size = size_of(item.url)
            total += size or 0
            shown = "unknown size" if size is None else f"{size / 1e9:.2f} GB"
            note = ("; a file is already there and would be hashed first"
                    if (data / item.target).is_file() else "")
            lines.append(f"  {item.name}: {shown}{note}")
    lines.append(f"to download, at most: {total / 1e9:.1f} GB; free: {free / 1e9:.1f} GB")
    return "\n".join(lines)


def _size_of(client: httpx.Client) -> Callable[[str], int | None]:
    def size_of(url: str) -> int | None:
        try:
            response = client.head(url, headers={"user-agent": sources.USER_AGENT,
                                                 "accept-encoding": "identity"},
                                   follow_redirects=True)
        except httpx.HTTPError:
            return None
        length = response.headers.get("content-length")
        return int(length) if response.status_code == 200 and length else None
    return size_of


def library_available(dsn: str) -> bool:
    import psycopg
    try:
        psycopg.connect(dsn, connect_timeout=10).close()
    except psycopg.OperationalError:
        return False
    return True


def server_publisher(environment: dict[str, str]) -> Callable[[Path], object] | None:
    """Send to the server named in the environment; without one, publication stays local."""
    target = environment.get(push.TARGET_VARIABLE)
    return (lambda catalog: push.push(catalog, target)) if target else None


def parser() -> argparse.ArgumentParser:
    arguments = argparse.ArgumentParser(description=__doc__)
    arguments.add_argument("--data", type=Path, default=Path("data"))
    arguments.add_argument("--check", action="store_true",
                           help="only report what would be downloaded")
    arguments.add_argument("--resume", metavar="YYYY-MM-DD", type=date.fromisoformat,
                           help="continue the failed run of that day")
    arguments.add_argument("--no-publish", action="store_true",
                           help="do not send the catalogue to the server")
    arguments.add_argument(
        "--library", choices=LIBRARY_MODES, dest="library",
        default=os.environ.get(LIBRARY_VARIABLE, "auto"),
        help="how to use the Crate library, which only marks priority and adds local "
             f"tracks: auto (default; ${LIBRARY_VARIABLE} sets another default), off, or "
             "required (stop when there is none)")
    arguments.add_argument("--no-library", action="store_const", const="off", dest="library",
                           help="same as --library off: build from the public dumps alone")
    return arguments


def main() -> None:
    command = parser()
    args = command.parse_args()
    with httpx.Client(timeout=httpx.Timeout(120, connect=30)) as client:
        if args.check:
            releases = discover_all(client, date.today())
            print(check_report(args.data, releases, _size_of(client),
                               download.free_bytes(args.data)))
            return
        settings = Settings(args.data, args.resume or date.today(), publish=not args.no_publish,
                            library=args.library)
        if args.resume and not settings.state_path.exists():
            command.error(f"there is no run of {args.resume} to resume")
        if not args.resume and settings.state_path.exists():
            command.error(f"{settings.today} already has a run; continue it with "
                          f"--resume {settings.today}")
        dsn = os.environ.get("CRATE_DATABASE_URL", extract_local_library.DEFAULT_DSN)
        tools = Tools(
            discover=lambda: discover_all(client, date.today()),
            download=lambda item: download.fetch_file(item, settings.data, client),
            run_module=run_module, library_available=lambda: library_available(dsn),
            publish=server_publisher(dict(os.environ)))
        pipeline.execute(build_stages(settings, tools), settings.state_path)


if __name__ == "__main__":
    main()
