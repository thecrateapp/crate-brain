"""The CI workflows keep their promises: no data or secrets, immutable image tags."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def workflow(name: str) -> dict:
    document = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    # YAML 1.1 reads the key `on` as the boolean True.
    document["on"] = document.pop(True, document.get("on"))
    return document


def text(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def steps(name: str, job: str) -> list[dict]:
    return workflow(name)["jobs"][job]["steps"]


def test_ci_runs_the_suite_without_data_or_secrets():
    source = text("tests.yml")
    assert set(re.findall(r"secrets\.(\w+)", source)) <= {"GITHUB_TOKEN"}
    assert "data/" not in source and "download-artifact" not in source
    python = next(step["with"]["python-version"] for step in steps("tests.yml", "pytest")
                  if "setup-python" in step.get("uses", ""))
    assert re.search(rf"^FROM python:{re.escape(str(python))}-slim", (ROOT / "Dockerfile").read_text(),
                     re.MULTILINE)
    assert workflow("tests.yml")["permissions"] == {"contents": "read"}


def test_tests_can_run_on_their_own_and_be_reused():
    triggers = workflow("tests.yml")["on"]
    assert {"pull_request", "push", "workflow_dispatch", "workflow_call"} <= set(triggers)
    assert triggers["push"]["branches"] == ["main"]


def test_image_workflow_builds_only_after_the_tests():
    jobs = workflow("build-image.yml")["jobs"]
    assert jobs["test"]["uses"] == "./.github/workflows/tests.yml"
    assert jobs["build"]["needs"] == "test"
    assert jobs["merge"]["needs"] == "build"


def test_image_tags_are_immutable():
    source = text("build-image.yml")
    assert source.count("type=sha,prefix=,format=long") == 1
    tag_types = set(re.findall(r"type=(\w+)", source))
    assert not tag_types & {"ref", "raw", "semver", "pep440", "schedule", "edge"}, tag_types
    assert not re.search(r":(latest|stable)\b", source)


def test_image_workflow_builds_both_architectures():
    matrix = workflow("build-image.yml")["jobs"]["build"]["strategy"]["matrix"]["include"]
    assert {(item["platform"], item["runner"]) for item in matrix} == {
        ("linux/amd64", "ubuntu-latest"), ("linux/arm64", "ubuntu-24.04-arm")}


def test_only_build_jobs_can_write_packages():
    document = workflow("build-image.yml")
    assert document["permissions"] == {"contents": "read"}
    writers = {name for name, job in document["jobs"].items()
               if job.get("permissions", {}).get("packages") == "write"}
    assert writers == {"build", "merge"}


def test_image_is_published_only_from_main_and_by_hand():
    triggers = workflow("build-image.yml")["on"]
    assert set(triggers) == {"push", "workflow_dispatch"}
    assert triggers["push"]["branches"] == ["main"]
    assert {"Dockerfile", "src/**", "requirements-service.txt"} <= set(triggers["push"]["paths"])


def test_a_manual_run_cannot_publish_from_another_branch():
    jobs = workflow("build-image.yml")["jobs"]
    for name in ("build", "merge"):
        assert jobs[name]["if"] == "github.ref == 'refs/heads/main'", name


def test_the_merge_job_refuses_to_move_an_existing_tag():
    merge = steps("build-image.yml", "merge")
    names = [step.get("name", "") for step in merge]
    guard = next(index for index, name in enumerate(names) if "already published" in name)
    create = next(index for index, name in enumerate(names) if "Create the manifest list" in name)
    assert guard < create
    assert "imagetools inspect" in merge[guard]["run"] and "exit 1" in merge[guard]["run"]


def test_merge_job_reports_the_digest_to_pin():
    source = text("build-image.yml")
    assert "GITHUB_STEP_SUMMARY" in source and "imagetools inspect" in source


@pytest.mark.parametrize("name", ["tests.yml", "build-image.yml"])
def test_actions_use_a_major_version_tag(name):
    for used in re.findall(r"uses:\s*(\S+)", text(name)):
        assert used.startswith("./") or re.search(r"@v\d+$", used), used
