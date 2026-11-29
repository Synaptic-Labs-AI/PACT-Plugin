"""Guards over the real bench/tasks suite and over bench test collection.

test_validate.py proves the validator's logic on synthetic tasks; it never runs
the real suite. test_track_b.py pins the six task ids. Neither would notice a
rotted gold patch or hidden test, which is what these two guards add.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tasks import validate

BENCH = Path(__file__).resolve().parents[1]
ROOT = BENCH.parent
TASKS = BENCH / "tasks"
TASK_IDS = {
    "notes-api-crud",
    "invoice-rounding-bug",
    "jwt-auth",
    "discount-strategy-refactor",
    "oauth-pkce-flow",
    "job-queue-retries",
}
# A collection skip prints as "SKIPPED [N] <file>:<line>: <reason>". Under
# --collect-only the summary line does NOT include a skipped count, so the
# SKIPPED lines are the only place a skipped module is visible.
SKIPPED = re.compile(r"^SKIPPED \[(\d+)\] (.+)$", re.MULTILINE)


def test_real_track_b_tasks_validate(capsys: pytest.CaptureFixture[str]) -> None:
    """Run seed/hidden/gold validation over the six real tasks; a rotted task must red this."""
    rc = validate.main(["--root", str(TASKS)])
    report = json.loads(capsys.readouterr().out)
    tasks = report["tasks"]
    assert {task["id"] for task in tasks} == TASK_IDS
    failing = [task for task in tasks if task["status"] != "pass"]
    assert rc == 0 and not failing, failing


def test_no_bench_test_is_skipped_at_collection() -> None:
    """A missing dependency must not turn a whole module into a skipped line CI reads as clean.

    The child runs under the same interpreter as this suite, so in CI (which
    runs the suite on bench/.venv) it sees the bench lock's install shape. -rs prints the skip
    reasons; the return code is asserted separately. The child runs from the repository root,
    so it reads pyproject.toml, whose addopts already block pytest-randomly. The argv still
    passes -p no:randomly: when this test runs inside the plugin suite's session, that suite's
    child-pytest census (pact-plugin/tests/child_pytest_census.py) checks each pytest child's
    argv, not its config file, and refuses a child whose argv leaves pytest-randomly loadable.
    """
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:randomly", "bench/tests", "--collect-only", "-q", "-rs"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    skipped = SKIPPED.findall(output)
    assert not skipped, (
        "bench/tests collection skipped tests; a skipped module is not coverage "
        f"(a missing dependency is the usual cause): {skipped}"
    )
