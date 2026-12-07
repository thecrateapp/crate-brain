"""The service image installs exactly what the service imports."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest

from src.service.app import parser

ROOT = Path(__file__).resolve().parents[2]


def lines(name: str) -> set[str]:
    text = (ROOT / name).read_text(encoding="utf-8")
    return {line.strip() for line in text.splitlines()
            if line.strip() and not line.startswith("#")}


def _name(requirement: str) -> str:
    return re.match(r"[A-Za-z0-9._-]+", requirement).group().lower().replace("_", "-")


def installed_closure(name: str) -> set[str]:
    """Distributions pip installs for a requirements file, without optional extras."""
    pending = [_name(line) for line in lines(name)]
    found: set[str] = set()
    while pending:
        distribution = pending.pop()
        if distribution in found:
            continue
        try:
            requires = metadata.requires(distribution) or []
        except metadata.PackageNotFoundError:
            continue
        found.add(distribution)
        pending += [_name(item) for item in requires if "extra ==" not in item]
    return found


_IMPORT_WITH_ONLY = """
import importlib, json, sys
blocked = set(json.loads(sys.argv[2]))
class Absent:
    def find_spec(self, name, path=None, target=None):
        if name.split('.')[0] in blocked:
            raise ModuleNotFoundError(f'not in the image: {name}', name=name)
sys.meta_path.insert(0, Absent())
importlib.import_module(sys.argv[1])
"""


def import_with_only(module: str, distributions: set[str]) -> subprocess.CompletedProcess:
    """Import ``module`` as if only ``distributions`` were installed.

    Optional imports of those distributions may then fail, as they would in the image.
    """
    blocked = [name for name, owners in metadata.packages_distributions().items()
               if not {owner.lower().replace("_", "-") for owner in owners} & distributions]
    return subprocess.run([sys.executable, "-c", _IMPORT_WITH_ONLY, module, json.dumps(blocked)],
                          cwd=ROOT, capture_output=True, text=True)


def test_service_requirements_are_a_subset_with_the_same_bounds():
    assert lines("requirements-service.txt") <= lines("requirements.txt")


@pytest.mark.parametrize("module", ["src.service.app", "src.publish.activate"])
def test_service_imports_with_only_what_the_image_installs(module):
    result = import_with_only(module, installed_closure("requirements-service.txt"))
    assert result.returncode == 0, result.stderr[-1500:]


def test_the_import_check_notices_a_missing_requirement():
    closure = installed_closure("requirements-service.txt") - {"fastapi"}
    assert "not in the image: fastapi" in import_with_only("src.service.app", closure).stderr


def test_the_image_serves_the_mounted_catalog_without_privileges():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert '"--host", "0.0.0.0"' in dockerfile
    assert "/catalog/catalog.sqlite" in dockerfile and "/state/misses.jsonl" in dockerfile
    assert re.search(r"^USER (?!root)\S+", dockerfile, re.MULTILINE)


def test_the_image_exposes_metrics_on_its_own_port():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^EXPOSE 8077 9200$", dockerfile, re.MULTILINE)
    for argument in ('"--metrics-host", "0.0.0.0"', '"--metrics-port", "9200"',
                     '"--status-file", "/catalog/status/status.json"'):
        assert argument in dockerfile


def test_base_image_is_pinned_by_digest():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM python:3\.14-slim@sha256:[0-9a-f]{64}$", dockerfile, re.MULTILINE)


def test_data_and_history_stay_out_of_the_image():
    assert {"data/", ".venv/", ".git/", "eval/"} <= lines(".dockerignore")


def test_host_defaults_to_loopback():
    assert parser().parse_args([]).host == "127.0.0.1"
