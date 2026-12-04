"""Guards over the real bench/tasks suite and over bench test collection.

test_validate.py proves the validator's logic on synthetic tasks; it never runs
the real suite. test_track_b.py pins the six task ids. Neither would notice a
rotted gold patch or hidden test, which is what these guards add, with one
check of the oauth-pkce-flow gold patch's own error handling.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from runner import track_b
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


def test_no_bench_test_file_has_three_blank_lines_in_a_row() -> None:
    # The CI bench lint leg selects only F401 and F821, so nothing else stops the drift.
    offenders = [
        f"{path.name}:{text[:match.start()].count(chr(10)) + 2}"
        for path in sorted(Path(__file__).parent.glob("*.py"))
        for text in [path.read_text(encoding="utf-8")]
        for match in re.finditer(r"\n[ \t]*\n[ \t]*\n[ \t]*\n", text)
    ]
    assert offenders == []


def test_oauth_gold_patch_refuses_a_non_ascii_state_with_oauth_error(tmp_path: Path) -> None:
    """The reference solution must reject a hostile callback state the same way it rejects a
    wrong one: OAuthError, not the TypeError secrets.compare_digest raises on non-ASCII str."""
    task = track_b.TASKS / "oauth-pkce-flow"
    work = tmp_path / "work"
    shutil.copytree(task / "fixture", work)
    env = track_b.git_env()
    subprocess.run([*track_b.GIT, "init", "-q"], cwd=work, env=env, check=True)
    subprocess.run([*track_b.GIT, "apply", str(task / "gold.patch")], cwd=work, env=env, check=True)
    probe = (
        "from oauth_pkce import OAuthClient, OAuthError, StubAuthServer\n"
        "client = OAuthClient(StubAuthServer(), client_id='c', redirect_uri='https://x/cb',"
        " authorize_url='https://x/auth')\n"
        "client.begin_authorization()\n"
        "try:\n"
        "    client.exchange_callback('https://x/cb?code=abc&state=%C3%A9t%C3%A9')\n"
        "except OAuthError as exc:\n"
        "    print('OAuthError', exc.error)\n"
    )
    result = subprocess.run([sys.executable, "-c", probe], cwd=work, capture_output=True, text=True)
    assert result.stdout.strip() == "OAuthError invalid_state", result.stdout + result.stderr


# A prompt that tells the agent to add tests ("Add pytest tests under `tests/`", "add tests for
# the new behavior"); "Adding new tests is welcome" is an invitation, not a requirement.
ASKS_FOR_TESTS = re.compile(r"\badd (?:pytest )?tests\b", re.IGNORECASE)
GOLD_ADDS_TEST = re.compile(r"^\+\+\+ b/tests/test_[^/\s]+\.py$", re.MULTILINE)


def test_a_gold_patch_adds_the_tests_its_prompt_asks_for() -> None:
    """The reference solution is the top-score calibration point, so it must do what its prompt
    requires, including the tests: a rubric marks a solution with no new tests down."""
    asking = {
        task.name
        for task in TASKS.iterdir()
        if (task / "prompt.md").is_file()
        and ASKS_FOR_TESTS.search(" ".join((task / "prompt.md").read_text(encoding="utf-8").split()))
    }
    assert asking == {"notes-api-crud", "invoice-rounding-bug", "jwt-auth", "discount-strategy-refactor"}
    missing = sorted(
        name for name in asking if not GOLD_ADDS_TEST.search((TASKS / name / "gold.patch").read_text(encoding="utf-8"))
    )
    assert not missing, f"gold patches that add no test file although their prompt asks for tests: {missing}"


def _rename_retry_fields(work: Path) -> None:
    # Keep the schedule and the retry limit under names the prompt never gives them.
    jobs, runner = work / "jobqueue" / "jobs.py", work / "jobqueue" / "runner.py"
    jobs_src, runner_src = jobs.read_text(encoding="utf-8"), runner.read_text(encoding="utf-8")
    assert "next_run_at" in jobs_src and "job.max_retries" in runner_src
    jobs.write_text(jobs_src.replace("next_run_at", "due_at").replace("max_retries", "retry_limit"), encoding="utf-8")
    runner.write_text(
        runner_src.replace("next_run_at", "due_at")
        .replace("job.max_retries", "job.retry_limit")
        .replace("max_retries=max_retries,", "retry_limit=max_retries,"),
        encoding="utf-8",
    )


def _clock_steps_backwards(work: Path) -> None:
    # Every timestamp is earlier than the one before: a wall clock stepped back.
    service = work / "notes_api" / "service.py"
    source = service.read_text(encoding="utf-8")
    old = 'return datetime.now(timezone.utc).isoformat(timespec="microseconds")'
    assert source.count(old) == 1
    service.write_text(
        source.replace(old, 'return f"2026-01-01T00:00:00.{999999 - next(_id_counter):06d}+00:00"'),
        encoding="utf-8",
    )


def _stamps_in_whole_seconds(work: Path) -> None:
    # Second-resolution stamps: the prompt says updated_at is refreshed, not how precisely.
    service = work / "notes_api" / "service.py"
    source = service.read_text(encoding="utf-8")
    old = 'isoformat(timespec="microseconds")'
    assert source.count(old) == 1
    service.write_text(source.replace(old, 'isoformat(timespec="seconds")'), encoding="utf-8")


def _rounds_claims_at_a_late_fraction(work: Path) -> None:
    # Round iat/exp instead of truncating ("whole seconds" allows either), on a clock that always
    # reads 0.75 s past a whole second, so rounding moves exp one second into the future.
    module = work / "authsvc" / "tokens.py"
    source = module.read_text(encoding="utf-8")
    edits = (
        ('"iat": int(issued_at),', '"iat": round(issued_at),'),
        ('"exp": int(issued_at + float(ttl_seconds)),', '"exp": round(issued_at + float(ttl_seconds)),'),
        ("return time.time() if now is None else float(now)", "return (int(time.time()) + 0.75) if now is None else float(now)"),
    )
    for old, new in edits:
        assert source.count(old) == 1, old
        source = source.replace(old, new)
    module.write_text(source, encoding="utf-8")


@pytest.mark.parametrize(
    ("task_id", "variant"),
    [
        ("job-queue-retries", _rename_retry_fields),
        ("notes-api-crud", _clock_steps_backwards),
        ("notes-api-crud", _stamps_in_whole_seconds),
        ("jwt-auth", _rounds_claims_at_a_late_fraction),
    ],
)
def test_hidden_tests_accept_a_solution_the_prompt_allows(
    task_id, variant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hidden test may read only what its prompt names and must not depend on the wall clock:
    the gold solution, reshaped in a way the prompt allows, passes under the runner's own
    verifier (its ini, confcutdir and environment) with the verdict rule, every one of the
    task's hidden_test_count tests run and passed."""
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    task = track_b.load_task(TASKS / task_id)
    work = tmp_path / "work"
    shutil.copytree(task.fixture, work)
    env = track_b.git_env()
    subprocess.run([*track_b.GIT, "init", "-q"], cwd=work, env=env, check=True)
    subprocess.run([*track_b.GIT, "apply", str(task.directory / "gold.patch")], cwd=work, env=env, check=True)
    variant(work)
    result = track_b.run_hidden_tests(task, work, tmp_path / "run")
    assert result["verdict"] == "pass" and result["passed"] is True, result.get("output_tail")
    assert result["counts"] == {"passed": task.hidden_test_count, "failed": 0, "skipped": 0, "xfailed": 0}


def _readme_prose() -> str:
    """bench/tasks/README.md without its headings, whitespace collapsed, so a sentence wrapped
    across lines still matches and a heading cannot satisfy a pinned phrase."""
    text = (TASKS / "README.md").read_text(encoding="utf-8")
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    return " ".join(body.split())


@pytest.mark.parametrize(
    ("required", "forbidden"),
    [
        (
            [
                "notes-api-crud open with a PASS/FAIL gate on the hidden and seed tests and then score five weighted dimensions",
                "job-queue-retries and oauth-pkce-flow review the final repository only, take the mean of eight dimensions",
            ],
            ["then score eight dimensions"],
        ),
        (
            [
                "the verifier runs pytest with `-P`, so the working directory is not on the import path",
                "its bootstrap appends the workspace to `sys.path` instead",
            ],
            ["on the verifier running from the workspace root"],
        ),
        (
            [
                "Copy hidden_tests in and run them with the verifier's own command, `bench/runner/verdict.py` `verifier_command`, not a plain pytest run",
                "Apply gold.patch to the fixture copy and run hidden_tests the same way",
            ],
            ["Copy hidden_tests in, run pytest"],
        ),
        (
            ["Only the seed runs keep pytest's ini search walking up from the temp dir"],
            ["pytest's ini search still walks up from the temp dir"],
        ),
    ],
    ids=["rubric-dimensions", "hidden-test-imports", "manual-steps-use-verifier", "stray-ini-seed-only"],
)
def test_tasks_readme_states_how_the_tasks_and_the_verifier_work(required, forbidden) -> None:
    """The tasks README's claims about the rubrics, the hidden tests' imports and the verifier
    are pinned to what the code does; a reverted sentence fails its own arm."""
    prose = _readme_prose()
    for phrase in required:
        assert phrase in prose, phrase
    for phrase in forbidden:
        assert phrase not in prose, phrase
    assert "def verifier_command(" in (BENCH / "runner" / "verdict.py").read_text(encoding="utf-8")
