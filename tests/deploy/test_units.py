"""The deployment example and the scheduled update keep their promises."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"


def unit(name: str) -> str:
    return (DEPLOY / "systemd" / name).read_text(encoding="utf-8")


def test_update_unit_never_restarts_itself():
    assert "Restart=" not in unit("crate-brain-update.service")


def test_update_unit_runs_the_update_without_letting_the_machine_sleep():
    service = unit("crate-brain-update.service")
    assert "systemd-inhibit --what=sleep:idle" in service
    assert "-m src.update.run" in service and "EnvironmentFile=" in service


def test_timer_is_monthly_and_catches_up():
    timer = unit("crate-brain-update.timer")
    assert re.search(r"^OnCalendar=\*-\*-\d{2} ", timer, re.MULTILINE)
    assert "Persistent=true" in timer


def test_no_server_addresses_in_deploy_files():
    for path in DEPLOY.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8").replace("0.0.0.0", "")
            assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", text), path


@pytest.fixture(scope="module")
def compose():
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    result = subprocess.run(
        ["docker", "compose", "-f", str(DEPLOY / "compose.example.yml"), "config", "--format",
         "json"], capture_output=True, text=True,
        env={**os.environ, "CRATE_BRAIN_CATALOG_DIR": "/srv/catalog",
             "CRATE_BRAIN_UID": "1234", "CRATE_BRAIN_GID": "1234",
             "CRATE_BRAIN_IMAGE": "registry.example/crate-brain:abc@sha256:" + "0" * 64})
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["services"]


def test_example_uses_an_explicit_image_reference():
    text = (DEPLOY / "compose.example.yml").read_text(encoding="utf-8")
    assert text.count("image: ${CRATE_BRAIN_IMAGE:?}") == 2
    assert "crate-brain:latest" not in text


def test_example_healthcheck_waits_for_the_first_catalog():
    text = (DEPLOY / "compose.example.yml").read_text(encoding="utf-8")
    assert "retries:" in text and "start_period:" in text


def catalog_mount(service):
    return next(volume for volume in service["volumes"] if volume["target"] == "/catalog")


def test_api_service_publishes_no_port_and_mounts_read_only(compose):
    api = compose["crate-brain"]
    assert "ports" not in api and catalog_mount(api)["read_only"] is True


def test_activator_writes_the_catalog_as_the_receiving_account(compose):
    activator = compose["crate-brain-activator"]
    assert catalog_mount(activator).get("read_only", False) is False
    assert activator["user"] == "1234:1234" and "ports" not in activator
    assert activator["image"] == compose["crate-brain"]["image"]
    assert activator["command"][:3] == ["python", "-m", "src.publish.activate"]
    assert "http://crate-brain:8077/v1/health" in activator["command"]
