"""Bench's CI checks core's verbatim floor-tag tests do not cover.

scripts/common_floor_tag.py and tests/test_common_floor_tag.py are core's
files, copied byte for byte (the front door's canary-watch compares the
script), so what core's tests miss is pinned here instead [opensrm-nzs2.4]. Decisions: nthlayer docs/superpowers/decisions/
dependency-pinning-and-release-cadence.md and canary-alerting-and-floor-script.md.

- The canary runs the whole suite, narrowed by the floor-equality guard's
  deselect and nothing else: core's test refuses a second `--deselect` but
  not `-k`, `--ignore`, a narrower path or `|| true`, any of which would cut
  the canary's only signal while it stays green.
- Nothing else switches the canary's pytest step off: no `if:` on it, no
  continue-on-error on the job or a step.
- Ruff and pytest run, blocking, in the required test job: the main ruleset
  requires only the `test (3.x)` checks, so the lint job alone would not block
  a merge.
- Each floor step, run as GitHub runs it, hands `ref=v<floor>` to the checkout
  and fails on a refused floor: with no ref, or an empty one, the checkout
  would take common's default branch.
- Every job installs the sibling checkout: `--no-sources`, or UV_NO_SOURCES,
  would test a published common instead.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"
CANARY = ROOT / ".github" / "workflows" / "common-main-canary.yml"
FLOOR_GUARD = (
    "tests/test_dependency_declarations.py::test_declared_floor_is_the_version_under_test"
)


def _jobs(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]


def _pytest_runs(job: dict) -> list[list[str]]:
    return [
        shlex.split(step["run"]) for step in job["steps"]
        if "pytest" in step.get("run", "")
    ]


def test_the_canary_runs_the_whole_suite_but_the_floor_guard():
    (job,) = _jobs(CANARY).values()
    assert _pytest_runs(job) == [
        ["uv", "run", "pytest", "tests/", "--tb=short", "--deselect", FLOOR_GUARD]
    ]


def test_no_canary_failure_is_swallowed():
    workflow = yaml.safe_load(CANARY.read_text(encoding="utf-8"))
    (job,) = workflow["jobs"].values()
    (pytest_step,) = [s for s in job["steps"] if "pytest" in s.get("run", "")]
    assert "if" not in pytest_step
    assert "continue-on-error" not in job
    assert [s for s in job["steps"] if "continue-on-error" in s] == []


def test_ruff_and_pytest_block_in_the_required_test_job():
    job = _jobs(CI)["test"]
    runs = [step.get("run", "").strip() for step in job["steps"]]
    assert runs.index("uv run ruff check src/ tests/") < runs.index("uv run pytest -q")
    # On the job or any of its steps, either key would let a red run pass.
    for part in (job, *job["steps"]):
        assert "continue-on-error" not in part
        assert "if" not in part


@pytest.mark.parametrize("path", [CI, CANARY], ids=["ci", "canary"])
def test_no_env_narrows_pytest_or_drops_the_sibling(path):
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    parts = [workflow]
    for job in workflow["jobs"].values():
        parts += [job, *job["steps"]]
    names = {name for part in parts for name in part.get("env", {})}
    # UV_NO_SOURCES_PACKAGE drops the source of one named package.
    assert names.isdisjoint({"PYTEST_ADDOPTS", "UV_NO_SOURCES", "UV_NO_SOURCES_PACKAGE"})


@pytest.mark.parametrize(
    ("path", "job_name", "python"),
    [
        (CI, "test", "${{ matrix.python-version }}"),
        (CI, "lint", "3.12"),
        (CANARY, "canary", "${{ matrix.python-version }}"),
    ],
)
def test_every_job_installs_the_sibling_checkout(path, job_name, python):
    runs = [step.get("run", "").strip() for step in _jobs(path)[job_name]["steps"]]
    syncs = [run for run in runs if run.startswith("uv sync")]
    assert syncs == [f"uv sync --extra dev --python {python}"]


def _run_floor_step(job_name: str, tmp_path: Path, dependency: str):
    """Run a job's floor step in CI's layout, with the shell GitHub gives it.

    A `run:` with no `shell:` is `bash -e {0}` (GitHub Actions workflow syntax,
    jobs.<job_id>.steps[*].shell), so nothing here sets pipefail. The step's
    `shell:` or a `defaults:` above it would change that.
    """
    workflow = yaml.safe_load(CI.read_text(encoding="utf-8"))
    job = workflow["jobs"][job_name]
    (step,) = [s for s in job["steps"] if s.get("id") == "floor"]
    assert "shell" not in step
    assert "defaults" not in workflow
    assert "defaults" not in job
    checkout = tmp_path / "nthlayer-bench"
    (checkout / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "common_floor_tag.py", checkout / "scripts")
    (checkout / "pyproject.toml").write_text(
        f'[project]\nname = "x"\ndependencies = ["{dependency}"]\n', encoding="utf-8"
    )
    script, output = tmp_path / "step.sh", tmp_path / "output"
    script.write_text(step["run"], encoding="utf-8")
    output.touch()
    result = subprocess.run(
        ["bash", "-e", str(script)],
        cwd=tmp_path, env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True, text=True, check=False,
    )
    return result, output.read_text(encoding="utf-8")


@pytest.mark.parametrize("job_name", ["test", "lint"])
def test_the_floor_step_hands_the_tag_to_the_checkout(job_name, tmp_path):
    dependency = "nthlayer-common>=6.7.8,<7.0.0"
    (floor,) = [s.version for s in Requirement(dependency).specifier if s.operator == ">="]
    result, output = _run_floor_step(job_name, tmp_path, dependency)
    assert result.returncode == 0, result.stderr
    assert output == f"ref=v{floor}\n"


@pytest.mark.parametrize("job_name", ["test", "lint"])
def test_a_refused_floor_fails_the_step(job_name, tmp_path):
    # No >= clause: valid PEP 508, but it declares no floor to check out.
    result, output = _run_floor_step(job_name, tmp_path, "nthlayer-common<7.0.0")
    assert result.returncode != 0
    assert output == ""
