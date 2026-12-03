"""Shared fixtures: tiny synthetic dumps shaped like the real sources."""
from __future__ import annotations

import gzip
import io
import json
import tarfile
from pathlib import Path

import pytest


def _make_tar_xz(path: Path, member: str, lines: list[dict | str]) -> Path:
    payload = "".join(
        (line if isinstance(line, str) else json.dumps(line, ensure_ascii=False)) + "\n"
        for line in lines
    ).encode("utf-8")
    info = tarfile.TarInfo(member)
    info.size = len(payload)
    with tarfile.open(path, "w:xz") as archive:
        archive.addfile(info, io.BytesIO(payload))
    return path


def _make_xml_gz(path: Path, root: str, body: str) -> Path:
    with gzip.open(path, "wb") as handle:
        handle.write(f"<{root}>{body}</{root}>".encode("utf-8"))
    return path


@pytest.fixture
def make_tar_xz():
    return _make_tar_xz


@pytest.fixture
def make_xml_gz():
    return _make_xml_gz


@pytest.fixture
def empty_profile() -> dict:
    return {
        "artist": "X",
        "origin": {"city": None, "country": None},
        "era": {"active_decades": [], "peak_era": None},
        "genres": [],
        "scene": [],
        "labels": [],
        "language": None,
        "mood": [],
        "rhythm": {"tempo_profile": None, "feel": []},
        "sonic_traits": [],
        "sonic_peers": [],
    }
