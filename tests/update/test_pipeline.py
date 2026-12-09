"""The resumable update: stages, lock, reuse of unchanged sources and pruning."""
from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

import pytest

from src.update import download, pipeline, run
from src.update.sources import DumpFile, Release


def recording(calls, name, fail_times=0):
    failures = [fail_times]

    def stage(context):
        calls.append(name)
        if failures[0]:
            failures[0] -= 1
            raise RuntimeError(f"{name} failed")

    return pipeline.Stage(name, stage)


def test_completed_stages_are_skipped_on_resume(tmp_path):
    calls: list[str] = []
    stages = [recording(calls, "a"), recording(calls, "b", fail_times=1)]
    state = tmp_path / "update" / "day" / "state.json"
    with pytest.raises(RuntimeError):
        pipeline.execute(stages, state)
    assert json.loads(state.read_text())["stages"]["b"]["status"] == "failed"
    result = pipeline.execute(stages, state)
    assert calls == ["a", "b", "b"]
    assert result.stages["b"]["status"] == "done"


def test_a_failure_is_not_retried_by_itself(tmp_path):
    calls: list[str] = []
    with pytest.raises(RuntimeError):
        pipeline.execute([recording(calls, "a", fail_times=5)], tmp_path / "u" / "d" / "state.json")
    assert calls == ["a"]


def test_second_run_cannot_take_the_lock(tmp_path):
    state = tmp_path / "update" / "day" / "state.json"
    calls: list[str] = []
    with pipeline.lock(pipeline.lock_path(state)), pytest.raises(pipeline.AlreadyRunning):
        pipeline.execute([recording(calls, "a")], state)
    assert calls == []


def test_a_finished_run_stops_there_even_when_resumed(tmp_path):
    calls: list[str] = []

    def done(context):
        calls.append("discover")
        raise pipeline.Finished("nothing new")

    stages = [pipeline.Stage("discover", done), recording(calls, "later")]
    state = tmp_path / "u" / "d" / "state.json"
    assert pipeline.execute(stages, state).finished == "nothing new"
    pipeline.execute(stages, state)
    assert calls == ["discover"]


class World:
    """A data directory with fake sources: each extraction writes a tiny snapshot."""

    def __init__(self, root):
        self.data, self.executed = root / "data", []
        self.versions = dict.fromkeys(("musicbrainz", "discogs", "wikidata", "listenbrainz"), "a")
        self.fail_download = None
        self.library = True
        self.probes = 0
        self.published: list[str] = []
        self.content = "first"

    def releases(self):
        files = {
            "musicbrainz": [f"{n}.tar.xz" for n in ("artist", "release-group", "release", "label", "work", "event")],
            "discogs": [f"discogs_20261201_{k}.xml.gz" for k in ("artists", "masters", "releases")],
            "wikidata": ["latest-all.json.bz2"],
            "listenbrainz": ["listenbrainz-statistics.tar.zst"],
        }
        return {source: Release(source, self.versions[source], tuple(
            DumpFile(name, f"https://x/{name}", "sha256", f"{self.versions[source]}-{name}", name)
            for name in names)) for source, names in files.items()}

    def fetch(self, dump):
        self.executed.append(f"download:{dump.target}")
        if dump.target == self.fail_download:
            raise download.DownloadError("lost")
        self.data.mkdir(parents=True, exist_ok=True)
        (self.data / dump.target).write_text(dump.digest)
        download._register(self.data, dump)

    def module(self, module, arguments, log):
        short = module.rsplit(".", 1)[1]
        self.executed.append(short)
        options = dict(zip(arguments[::2], arguments[1::2]))
        if short.startswith("extract_"):
            extractor = next((e for e in run.EXTRACTORS if e.module == module), None)
            for source in extractor.outputs if extractor else ("local_library",):
                directory = Path(options["--snapshot-dir"]) / source
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "part-0.parquet").write_text(f"{source} {self.content}")
                (directory / "manifest.json").write_text(json.dumps({"completed": True}))
        elif short == "build_canonical":
            (Path(options["--snapshot-dir"]) / "canonical").mkdir(parents=True)
        else:
            catalog = self.data / "processed" / "catalog"
            catalog.mkdir(parents=True, exist_ok=True)
            (catalog / "catalog.sqlite").write_text(self.content)

    def probe(self):
        self.probes += 1
        return self.library

    def update(self, day, *, publish=True, publisher=None, library="auto"):
        settings = run.Settings(self.data, date.fromisoformat(day), publish=publish,
                                library=library)
        tools = run.Tools(
            discover=self.releases, download=self.fetch, run_module=self.module,
            library_available=self.probe,
            publish=publisher or (lambda catalog: self.published.append(catalog.read_text())))
        self.executed = []
        return pipeline.execute(run.build_stages(settings, tools), settings.state_path)

    def new_dumps(self, content, *sources):
        self.content = content
        for source in sources or self.versions:
            self.versions[source] = content

    def snapshot(self, day):
        return self.data / "processed" / "snapshots" / "auto" / day

    def last(self):
        return json.loads((self.data / "processed" / "update" / "last.json").read_text())

    def extracted(self):
        return [step for step in self.executed if step.startswith("extract_")]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_a_first_update_downloads_extracts_builds_and_publishes(world):
    world.update("2027-01-05")
    steps = [step for step in world.executed if not step.startswith("download:")]
    assert steps == [e.module.rsplit(".", 1)[1] for e in run.EXTRACTORS] + [
        "extract_local_library", "build_canonical", "build"]
    assert world.published == ["first"]
    assert world.last()["snapshot"].endswith("auto/2027-01-05")


def test_nothing_new_builds_nothing(world):
    world.update("2027-01-05")
    state = world.update("2027-02-02")
    assert world.executed == [] and state.finished == "nothing new"
    assert not world.snapshot("2027-02-02").exists()


def test_unchanged_source_with_same_extractor_is_linked(world):
    world.update("2027-01-05")
    world.new_dumps("second", "wikidata")
    world.update("2027-02-02")
    assert world.extracted() == ["extract_wikidata", "extract_local_library"]
    old = world.snapshot("2027-01-05") / "mb_artist" / "part-0.parquet"
    new = world.snapshot("2027-02-02") / "mb_artist" / "part-0.parquet"
    assert os.stat(new).st_ino == os.stat(old).st_ino


def test_changed_extractor_forces_extraction(world, monkeypatch):
    world.update("2027-01-05")
    real = run.fingerprint
    monkeypatch.setattr(run, "fingerprint", lambda module: real(module) + (
        "changed" if module == "src.etl.extract_mb_artists" else ""))
    world.update("2027-02-02")
    assert world.extracted() == ["extract_mb_artists", "extract_local_library"]


def test_failed_download_stops_before_any_build(world):
    world.fail_download = "release.tar.xz"
    with pytest.raises(download.DownloadError):
        world.update("2027-01-05")
    assert not any(step.startswith(("extract", "build")) for step in world.executed)
    assert world.published == []


def test_a_source_without_a_verifiable_dump_keeps_the_previous_one(world):
    world.update("2027-01-05")
    world.new_dumps("second", "musicbrainz", "discogs")
    full = world.releases
    world.releases = lambda: {**full(), "wikidata": None}
    world.update("2027-02-02")
    assert "extract_wikidata" not in world.executed
    assert (world.snapshot("2027-02-02") / "wikidata_term" / "part-0.parquet").exists()


def test_an_unreachable_library_reuses_the_previous_one(world):
    world.update("2027-01-05")
    world.new_dumps("second")
    world.library = False
    world.update("2027-02-02")
    assert "extract_local_library" not in world.executed
    assert (world.snapshot("2027-02-02") / "local_library" / "part-0.parquet").read_text() == (
        "local_library first")


def test_a_required_library_that_is_unreachable_without_a_previous_one_stops(world):
    world.library = False
    with pytest.raises(RuntimeError, match="library"):
        world.update("2027-01-05", library="required")
    assert world.published == [] and "build" not in world.executed


def test_a_catalog_builds_without_any_library_by_default(world):
    # A new user has no Crate and no Postgres: the dumps alone make the catalog.
    world.library = False
    world.update("2027-01-05")

    assert "extract_local_library" not in world.executed
    assert world.executed[-2:] == ["build_canonical", "build"]
    assert world.published == ["first"]
    assert not (world.snapshot("2027-01-05") / "local_library").exists()


def test_library_off_neither_reads_nor_probes_it_even_when_it_is_reachable(world):
    world.update("2027-01-05", library="off")

    assert "extract_local_library" not in world.executed
    assert world.probes == 0
    assert not (world.snapshot("2027-01-05") / "local_library").exists()
    assert world.published == ["first"]


def test_library_off_does_not_carry_over_a_previous_library(world):
    world.update("2027-01-05")
    world.new_dumps("second")
    world.update("2027-02-02", library="off")

    assert not (world.snapshot("2027-02-02") / "local_library").exists()


def test_the_library_mode_comes_from_the_command_line_or_the_environment(monkeypatch):
    monkeypatch.delenv("CRATE_BRAIN_LIBRARY", raising=False)
    assert run.parser().parse_args([]).library == "auto"
    assert run.parser().parse_args(["--no-library"]).library == "off"
    assert run.parser().parse_args(["--library", "required"]).library == "required"
    monkeypatch.setenv("CRATE_BRAIN_LIBRARY", "required")
    assert run.parser().parse_args([]).library == "required"
    # The flag beats the environment.
    assert run.parser().parse_args(["--no-library"]).library == "off"


def test_a_failed_publication_is_not_recorded_and_resumes_without_rebuilding(world):
    world.update("2027-01-05")
    world.new_dumps("second")

    def refuse(catalog):
        raise ConnectionError("server away")

    with pytest.raises(ConnectionError):
        world.update("2027-02-02", publisher=refuse)
    assert world.last()["snapshot"].endswith("2027-01-05")
    world.update("2027-02-02")
    assert world.executed == [] and world.published == ["first", "second"]
    assert world.last()["snapshot"].endswith("2027-02-02")


def test_no_publish_still_records_the_run(world):
    world.update("2027-01-05", publish=False)
    assert world.published == []
    assert world.update("2027-02-02").finished == "nothing new"


def test_pruning_keeps_two_auto_snapshots_and_ignores_manual_ones(world):
    snapshots = world.data / "processed" / "snapshots"
    (snapshots / "phase2b" / "2026-12-03").mkdir(parents=True)
    (snapshots / "auto" / "notes").mkdir(parents=True)
    for day in ("2027-01-05", "2027-02-01", "2027-03-01"):
        world.new_dumps(day)
        world.update(day)
    remaining = {str(path.relative_to(snapshots)) for path in snapshots.glob("*/*")}
    assert remaining == {"auto/2027-02-01", "auto/2027-03-01", "auto/notes", "phase2b/2026-12-03"}


def test_pruning_never_trades_a_completed_snapshot_for_a_failed_one(world):
    world.update("2027-01-05")
    world.new_dumps("second")

    def failing(module, arguments, log):
        if module == "src.merge.build_canonical":
            raise RuntimeError("merge broke")
        World.module(world, module, arguments, log)

    world.module = failing
    with pytest.raises(RuntimeError, match="merge broke"):
        world.update("2027-02-01")
    del world.module
    assert world.snapshot("2027-02-01").is_dir()
    world.new_dumps("third")
    world.update("2027-03-01")
    snapshots = sorted(path.name for path in world.snapshot("x").parent.iterdir())
    assert snapshots == ["2027-01-05", "2027-03-01"]


def test_check_reports_what_would_be_downloaded_and_touches_nothing(world):
    releases = world.releases()
    world.fetch(releases["wikidata"].files[0])
    (world.data / "artist.tar.xz").write_text("unregistered")
    before = sorted(path.name for path in world.data.rglob("*"))
    report = run.check_report(world.data, {**releases, "discogs": None},
                              lambda url: 2 * 10**9, 50 * 10**9)
    assert "latest-all.json.bz2: up to date" in report
    assert "artist.tar.xz: 2.00 GB; a file is already there" in report
    assert "discogs: no verifiable dump" in report
    assert "to download, at most: 14.0 GB; free: 50.0 GB" in report
    assert sorted(path.name for path in world.data.rglob("*")) == before


def test_check_counts_the_archive_in_the_required_disk(world):
    releases = {source: release for source, release in world.releases().items()
                if source == "listenbrainz"}
    archive = 25 * 10**9
    report = run.check_report(world.data, releases, lambda url: archive, 114 * 10**9)
    assert "listenbrainz: a" in report
    assert "listenbrainz-statistics.tar.zst: 25.00 GB" in report
    assert "to download, at most: 25.0 GB; free: 114.0 GB" in report


def test_a_missing_archive_stops_the_update_before_extracting(world):
    full = world.releases
    world.releases = lambda: {**full(), "listenbrainz": None}
    with pytest.raises(RuntimeError, match="listenbrainz"):
        world.update("2027-01-05")
    assert not any(step.startswith(("extract", "build")) for step in world.executed)
    assert world.published == []


def test_a_truncated_archive_stops_the_update_before_extracting(world):
    world.fail_download = "listenbrainz-statistics.tar.zst"
    with pytest.raises(download.DownloadError):
        world.update("2027-01-05")
    assert not any(step.startswith(("extract", "build")) for step in world.executed)
    assert world.published == []


def test_a_listenbrainz_archive_already_here_is_kept_when_none_is_found(world):
    world.update("2027-01-05")
    world.new_dumps("second", "musicbrainz", "discogs", "wikidata")
    full = world.releases
    world.releases = lambda: {**full(), "listenbrainz": None}
    world.update("2027-02-02")
    assert "extract_listenbrainz" not in world.executed
    assert (world.snapshot("2027-02-02") / "lb_artist" / "part-0.parquet").exists()


def test_discovery_asks_for_the_listenbrainz_archive_too(monkeypatch):
    asked = []
    for name in ("musicbrainz", "wikidata", "listenbrainz"):
        monkeypatch.setattr(run.sources, name, lambda fetch, name=name: asked.append(name))
    monkeypatch.setattr(run.sources, "discogs", lambda fetch, today: asked.append("discogs"))
    monkeypatch.setattr(run.sources, "http_fetch", lambda client: None)
    found = run.discover_all(None, date(2027, 1, 5))
    assert sorted(asked) == ["discogs", "listenbrainz", "musicbrainz", "wikidata"]
    assert set(found) == set(asked)


def test_a_failing_module_run_reports_its_log(tmp_path):
    with pytest.raises(RuntimeError, match="src.etl.no_such_module"):
        run.run_module("src.etl.no_such_module", [], tmp_path / "stage.log")
    assert (tmp_path / "stage.log").read_text()


def test_the_fingerprint_follows_the_modules_an_extractor_imports():
    assert run.fingerprint("src.etl.extract_mb_artists") != run.fingerprint(
        "src.etl.extract_mb_labels")
    files = {path.name for path in run.source_files("src.etl.extract_discogs_releases")}
    assert {"extract_discogs_releases.py", "extract_discogs_masters.py", "discogs_xml.py",
            "snapshot.py"} <= files
