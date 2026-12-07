"""The Makefile is the front door for a new user: what each target would run, never run here.

Every check uses ``make -n``, which prints the commands without executing them. The real
targets download about 145 GB, so nothing here may start one.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(shutil.which("make") is None, reason="needs make")


def dry_run(*arguments: str) -> str:
    result = subprocess.run(
        ["make", "-n", *arguments], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_help_lists_every_public_target():
    text = (ROOT / "Makefile").read_text()
    targets = {"setup", "check", "catalog", "catalog-publish", "serve", "test", "image"}

    for target in targets:
        assert f"\n{target}:" in text, target
    assert ".PHONY:" in text
    listing = dry_run("help")
    for target in targets:
        assert target in listing


def test_a_new_user_builds_from_the_public_dumps_alone_and_publishes_nothing():
    commands = dry_run("catalog")

    assert "-m src.update.run" in commands
    assert "--library off" in commands
    assert "--no-publish" in commands


def test_the_owner_can_use_the_library_and_publish_through_variables():
    commands = dry_run("catalog-publish", "LIBRARY=auto")

    assert "--library auto" in commands
    assert "--no-publish" not in commands


def test_check_only_reports_and_never_downloads():
    commands = dry_run("check")

    assert "--check" in commands
    assert "--no-publish" not in commands


def test_the_data_directory_can_move():
    assert "--data /big/disk" in dry_run("check", "DATA=/big/disk")


def test_setup_installs_into_a_local_virtualenv():
    commands = dry_run("setup")

    assert "-m venv .venv" in commands
    assert "pip install -r requirements.txt" in commands


def test_serve_reads_the_catalog_the_build_wrote():
    commands = dry_run("serve")

    assert "-m src.service.app" in commands
    assert "data/processed/catalog/catalog.sqlite" in commands


def test_no_target_deletes_anything():
    text = (ROOT / "Makefile").read_text()

    assert " rm " not in text and "rm -" not in text
    assert "clean:" not in text
