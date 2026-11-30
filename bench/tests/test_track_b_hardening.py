"""Pins for the final Track B hardening pass.

Each test is written so it can fail: revert the behaviour in bench/runner/track_b.py
and the matching test here reds. The runner tests live apart from
test_track_b.py and from test_track_b_results.py (committed-artifact validation).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from runner import track_b


def _task(hidden: Path) -> track_b.Task:
    return track_b.Task(
        id="probe",
        directory=hidden.parent,
        fixture=hidden.parent,
        hidden_tests=hidden,
        prompt=hidden.parent / "prompt.md",
        timeout_seconds=60,
    )


def test_sentinel_is_reread_after_the_wait_loop(tmp_path: Path) -> None:
    sentinel = tmp_path / "DONE"
    deadline_passed = time.time() - 1
    sentinel.write_text("DONE\n", encoding="utf-8")
    # The loop saw nothing, but DONE appeared between the last poll and the deadline.
    assert track_b._finalise_completion(sentinel, False, deadline_passed) == (True, False)
    # Control: with no file, a passed deadline is still a timeout; a loop sighting wins.
    assert track_b._finalise_completion(tmp_path / "absent", False, deadline_passed) == (False, True)
    assert track_b._finalise_completion(tmp_path / "absent", True, deadline_passed) == (True, False)


def test_temp_root_refuses_repo_root_memory_and_files(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        track_b._checked_temp_root(str(track_b.REPO / "bench"))
    memory_root = tmp_path / "memory-root"
    (memory_root / ".claude").mkdir(parents=True)
    (memory_root / ".claude" / "CLAUDE.md").write_text("operator memory\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        track_b._checked_temp_root(str(memory_root / "child"))
    plain_file = tmp_path / "a-file"
    plain_file.write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit):
        track_b._checked_temp_root(str(plain_file))
    clean = tmp_path / "clean"
    clean.mkdir()
    assert track_b._checked_temp_root(str(clean)) == clean.resolve()


def test_matrix_exit_code_counts_measured_outcomes() -> None:
    # Both sides of the boundary: all-timeout is a completed run, a lone error is a failure.
    assert track_b._matrix_exit_code([{"status": "timeout"}]) == 0
    assert track_b._matrix_exit_code([{"status": "hidden_fail"}, {"status": "error"}]) == 0
    assert track_b._matrix_exit_code([{"status": "error"}]) == 1
    assert track_b._matrix_exit_code([]) == 1


# One report per outcome the shared parser must tell apart, with the counts it must give.
REPORTS = {
    "passed": ('<testsuite><testcase name="a"/></testsuite>', {"passed": 1, "failed": 0, "skipped": 0, "xfailed": 0}),
    "failure": (
        '<testsuite><testcase name="a"><failure/></testcase></testsuite>',
        {"passed": 0, "failed": 1, "skipped": 0, "xfailed": 0},
    ),
    "error": (
        '<testsuite><testcase name="a"><error/></testcase></testsuite>',
        {"passed": 0, "failed": 1, "skipped": 0, "xfailed": 0},
    ),
    "failure_and_error": (
        '<testsuite><testcase name="a"><failure/></testcase>'
        '<testcase name="b"><error/></testcase></testsuite>',
        {"passed": 0, "failed": 2, "skipped": 0, "xfailed": 0},
    ),
    "xfail": (
        '<testsuite><testcase name="a"><skipped type="pytest.xfail"/></testcase></testsuite>',
        {"passed": 0, "failed": 0, "skipped": 0, "xfailed": 1},
    ),
    "skip": (
        '<testsuite><testcase name="a"><skipped type="pytest.skip"/></testcase></testsuite>',
        {"passed": 0, "failed": 0, "skipped": 1, "xfailed": 0},
    ),
    "mixed": (
        '<testsuite><testcase name="a"/><testcase name="b"><failure/></testcase>'
        '<testcase name="c"><error/></testcase><testcase name="d"><skipped type="pytest.xfail"/>'
        "</testcase><testcase name=\"e\"><skipped type=\"pytest.skip\"/></testcase></testsuite>",
        {"passed": 1, "failed": 2, "skipped": 1, "xfailed": 1},
    ),
    # A report carrying a DTD or entity is refused before parsing: it counts as nothing run.
    "dtd": (
        '<?xml version="1.0"?><!DOCTYPE t [<!ENTITY p "x">]>'
        '<testsuite><testcase name="a"/></testsuite>',
        {"passed": 0, "failed": 0, "skipped": 0, "xfailed": 0},
    ),
}


@pytest.mark.parametrize("name", sorted(REPORTS))
def test_shared_junit_parser_counts_each_outcome(tmp_path: Path, name: str) -> None:
    """The one JUnit parser (runner/verdict.py) tells xfail from skip and counts failure and
    error alike; a DTD report counts as nothing run."""
    from runner import verdict

    xml, expected = REPORTS[name]
    report = tmp_path / f"{name}.xml"
    report.write_text(xml, encoding="utf-8")
    assert verdict.junit_counts(report) == expected


def test_runner_and_validator_count_through_the_shared_parser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both callers use verdict.junit_counts, so they cannot disagree: the runner re-exports
    it, and the validator's wrapper must delegate to it rather than parse on its own."""
    from runner import verdict
    from tasks import validate

    assert track_b._junit_counts is verdict.junit_counts
    marker = {"passed": 7, "failed": 0, "skipped": 0, "xfailed": 0}
    monkeypatch.setattr(verdict, "junit_counts", lambda report: marker)
    assert validate._junit_counts(tmp_path / "any.xml") is marker


def test_validator_refuses_a_dtd_report(tmp_path: Path) -> None:
    from tasks import validate

    report = tmp_path / "dtd.xml"
    report.write_text(REPORTS["dtd"][0], encoding="utf-8")
    assert validate._junit_counts(report) == {"passed": 0, "failed": 0, "skipped": 0, "xfailed": 0}


def test_verifier_dir_refuses_a_planted_symlink(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (run_dir / "verifier").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(RuntimeError, match="symlink"):
        track_b._write_verifier_ini(run_dir)
    assert not (elsewhere / "pytest.ini").exists()


def test_seed_drops_cache_artifacts(tmp_path: Path) -> None:
    fixture = tmp_path / "fixture"
    (fixture / "__pycache__").mkdir(parents=True)
    (fixture / "__pycache__" / "x.pyc").write_text("x", encoding="utf-8")
    (fixture / ".pytest_cache").mkdir()
    (fixture / ".pytest_cache" / "state").write_text("x", encoding="utf-8")
    (fixture / "module.pyc").write_text("x", encoding="utf-8")
    (fixture / "keep.py").write_text("x", encoding="utf-8")
    workspace = tmp_path / "workspace"
    track_b.seed_workspace(fixture, workspace)
    assert (workspace / "keep.py").is_file()
    assert not (workspace / "__pycache__").exists()
    assert not (workspace / ".pytest_cache").exists()
    assert not (workspace / "module.pyc").exists()


def test_completed_non_pass_attempt_is_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    hidden = tmp_path / "skip" / "hidden_tests"
    hidden.mkdir(parents=True)
    (hidden / "test_skip.py").write_text(
        "import pytest\n\n@pytest.mark.skip(reason='nothing ran')\ndef test_nothing():\n    pass\n",
        encoding="utf-8",
    )
    result = track_b.run_hidden_tests(_task(hidden), tmp_path / "ws", tmp_path / "run")
    assert result["passed"] is False
    assert result["attempts"] == 1
    assert len(result["attempt_records"]) == 1


def _wait_for(path: Path, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if path.exists():
            return
        time.sleep(0.05)
    raise AssertionError(f"{path} was not written")


def test_kill_session_kills_a_grandchild(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
    try:
        _wait_for(pid_file)
        grandchild = int(pid_file.read_text(encoding="utf-8"))
        track_b._kill_session(parent.pid)
        parent.wait(timeout=5)
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        raise AssertionError("grandchild survived the session kill")
    finally:
        parent.kill()
        parent.wait(timeout=5)


def test_dry_run_retry_errors_does_not_rewrite_the_raw_file(tmp_path: Path) -> None:
    out = tmp_path / "out"
    run_dir = out / "rid"
    run_dir.mkdir(parents=True)
    results = run_dir / "results.jsonl"
    results.write_text(
        json.dumps({"task": "notes-api-crud", "condition": "pact", "sample": 1, "status": "error"})
        + "\n"
        # A final line cut off mid-write: the reader skips it, and a dry run must not drop it.
        + '{"task": "notes-api-',
        encoding="utf-8",
    )
    before = results.read_bytes()
    args = argparse.Namespace(
        samples=1,
        jobs=1,
        tasks="notes-api-crud",
        conditions="pact",
        timeout=1,
        model="m",
        probe=str(tmp_path / "probe"),
        out=str(out),
        run_id="rid",
        temp_root=str(tmp_path / "temp"),
        retry_errors=True,
        dry_run=True,
    )
    assert track_b.run_matrix(args) == 0
    assert results.read_bytes() == before


def test_resume_refuses_a_different_model() -> None:
    with pytest.raises(SystemExit, match="refusing to resume"):
        track_b._check_resume_model([{"model": "old-model"}], "new-model")
    track_b._check_resume_model([{"model": "same-model"}], "same-model")
    # A legacy row with no recorded model cannot be checked and is allowed.
    track_b._check_resume_model([{"status": "error"}], "new-model")


def test_summary_row_marks_rows_without_a_recorded_session_cap() -> None:
    rows = [
        {"task": "a", "condition": "pact", "status": "success", "session_timeout_seconds": 1800},
        # A measured legacy row with no cap: an error row is unmeasured and not counted here.
        {"task": "a", "condition": "pact", "status": "hidden_fail"},
    ]
    summary = track_b._summary_row("a", "pact", rows)
    assert summary["session_timeout_seconds"] == [1800]
    assert summary["session_timeout_seconds_missing"] == 1


def test_seed_refuses_a_fixture_shipped_settings_file(tmp_path: Path) -> None:
    fixture = tmp_path / "fixture"
    (fixture / ".claude").mkdir(parents=True)
    (fixture / ".claude" / "settings.json").write_text('{"hooks": {}}\n', encoding="utf-8")
    with pytest.raises(RuntimeError, match="memory or project settings"):
        track_b.seed_workspace(fixture, tmp_path / "workspace")


def test_summary_document_points_at_its_sibling_scorecard() -> None:
    document = track_b._summary_document(
        run_id="run-1",
        provenance={"plugin_version": "4.8.38", "plugin_sha": "abc"},
        model="m",
        samples=1,
        n_runs=1,
        overall=[],
        rows=[],
        timeouts=[],
        verifier_reruns=[],
        caveats=[],
    )
    assert document["scorecard"] == "scorecard.json"
    assert not Path(document["scorecard"]).is_absolute()
