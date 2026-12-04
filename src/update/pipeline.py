"""Run named stages once each, remembering in a state file which are done.

A failure stops the run and is recorded; nothing retries it. Running again with
the same state file continues from the failed stage. One lock, shared by every
run under the same directory, keeps two updates from overlapping.
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator


class AlreadyRunning(RuntimeError):
    """Another update holds the lock."""


class Finished(Exception):
    """Raised by a stage when the remaining ones have nothing to do."""


@dataclass
class Context:
    # Kept in the state file, so that a resumed run decides as the first one did.
    values: dict
    run_dir: Path


@dataclass(frozen=True)
class Stage:
    name: str
    run: Callable[[Context], None]


@dataclass
class State:
    stages: dict[str, dict] = field(default_factory=dict)
    values: dict = field(default_factory=dict)
    finished: str | None = None


def lock_path(state_path: Path) -> Path:
    return Path(state_path).parent.parent / "update.lock"


@contextmanager
def lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise AlreadyRunning(f"another update holds {path}") from error
        yield


def load(state_path: Path) -> State:
    path = Path(state_path)
    return State(**json.loads(path.read_text(encoding="utf-8"))) if path.exists() else State()


def save(state: State, state_path: Path) -> None:
    path = Path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state.__dict__, indent=1), encoding="utf-8")
    os.replace(temporary, path)


def execute(stages: list[Stage], state_path: Path) -> State:
    state_path = Path(state_path)
    with lock(lock_path(state_path)):
        state = load(state_path)
        context = Context(state.values, state_path.parent)
        for stage in stages:
            if state.finished:
                break
            if state.stages.get(stage.name, {}).get("status") == "done":
                continue
            started = time.monotonic()
            record = {"status": "done"}
            print(f"stage {stage.name}", flush=True)
            try:
                state_path.parent.mkdir(parents=True, exist_ok=True)
                stage.run(context)
            except Finished as reason:
                state.finished = str(reason)
                print(f"finished: {reason}", flush=True)
            except BaseException as error:
                record = {"status": "failed", "detail": f"{type(error).__name__}: {error}"}
                raise
            finally:
                record["seconds"] = round(time.monotonic() - started, 1)
                state.stages[stage.name] = record
                save(state, state_path)
        return state
