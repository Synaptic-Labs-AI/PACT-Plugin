"""Status ladder, population, verdict module and re-verification driver for Track B.

Covers the measured/unmeasured split (error, no_verdict, exited_incomplete), the archived
replacement of a retried attempt, the committed rerun shape, the shared verdict rule and the
re-verification integrity checks.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from fifo_watchdog import fifo_watchdog

from runner import reverify, track_b, verdict


@pytest.fixture(autouse=True)
def _no_host_survivors(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real survivor census lists every orphan of this uid, other test workers' included;
    rows here are judged on their own evidence, and the census has its own tests."""
    monkeypatch.setattr(track_b, "processes_left_behind", lambda before, *args, **kwargs: [])

GOOD = '<testsuite><testcase name="a"/></testsuite>'


def _counts(passed: int = 0, skipped: int = 0, failed: int = 0) -> dict[str, int]:
    return {"passed": passed, "failed": failed, "skipped": skipped, "xfailed": 0}


# --- verdict module ---------------------------------------------------------------------


def test_is_pass_needs_every_clause() -> None:
    assert verdict.is_pass(0, _counts(passed=1))
    assert not verdict.is_pass(1, _counts(passed=1))
    assert not verdict.is_pass(None, _counts(passed=1))
    assert not verdict.is_pass(0, _counts(passed=0))
    assert not verdict.is_pass(0, _counts(passed=1, skipped=1))
    assert not verdict.is_pass(0, _counts(passed=1), verdict.REPORT_UNPARSEABLE)
    assert not verdict.is_pass(0, _counts(passed=1, failed=1))
    assert not verdict.is_pass(0, {**_counts(passed=1), "xfailed": 1})
    # The expected count: exactly that many tests in the report, whatever their outcome.
    assert verdict.is_pass(0, _counts(passed=2), expected_tests=2)
    assert not verdict.is_pass(0, _counts(passed=2), expected_tests=3)
    assert not verdict.is_pass(0, _counts(passed=2), expected_tests=1)


def test_read_junit_names_each_report_state(tmp_path: Path) -> None:
    assert verdict.read_junit(tmp_path / "absent.xml") == (verdict.empty_counts(), verdict.REPORT_MISSING)
    broken = tmp_path / "broken.xml"
    broken.write_text("<testsuite><testcase name=", encoding="utf-8")
    assert verdict.read_junit(broken) == (verdict.empty_counts(), verdict.REPORT_UNPARSEABLE)
    dtd = tmp_path / "dtd.xml"
    dtd.write_text('<!DOCTYPE t [<!ENTITY x "y">]><testsuite/>', encoding="utf-8")
    assert verdict.read_junit(dtd) == (verdict.empty_counts(), verdict.REPORT_REFUSED)
    good = tmp_path / "good.xml"
    good.write_text(GOOD, encoding="utf-8")
    assert verdict.read_junit(good) == (_counts(passed=1), verdict.REPORT_OK)


def test_read_junit_refuses_a_link_a_fifo_and_an_oversized_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = tmp_path / "good.xml"
    good.write_text(GOOD, encoding="utf-8")
    link = tmp_path / "link.xml"
    link.symlink_to(good)
    assert verdict.read_junit(link) == (verdict.empty_counts(), verdict.REPORT_UNREADABLE)
    fifo = tmp_path / "fifo.xml"
    os.mkfifo(fifo)
    with fifo_watchdog(fifo):
        assert verdict.read_junit(fifo) == (verdict.empty_counts(), verdict.REPORT_UNREADABLE)
    monkeypatch.setattr(verdict, "REPORT_READ_LIMIT", len(GOOD) - 1)
    assert verdict.read_junit(good) == (verdict.empty_counts(), verdict.REPORT_UNREADABLE)
    monkeypatch.setattr(verdict, "REPORT_READ_LIMIT", len(GOOD))
    assert verdict.read_junit(good) == (_counts(passed=1), verdict.REPORT_OK)


def test_runner_and_validator_share_one_verdict_module() -> None:
    from tasks import validate

    assert track_b.verifier_command is verdict.verifier_command
    assert validate.verdict is verdict
    assert "track_b" not in vars(validate)


# --- run_hidden_tests evidence ------------------------------------------------------------


def _hidden_task(tmp_path: Path) -> track_b.Task:
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (hidden / "test_ok.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    return track_b.Task("probe", tmp_path, tmp_path, hidden, tmp_path / "prompt.md", 60, hidden_test_count=1)


def _report_of(command: list[str]) -> Path:
    return Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml=")))


def test_every_attempt_timing_out_is_no_verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()

    def always_timeout(command: list[str], timeout: int, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(track_b.prepare, "run_process_group", always_timeout)
    result = track_b.run_hidden_tests(_hidden_task(tmp_path), workspace, tmp_path / "run")
    assert result["verdict"] == "no_verdict"
    assert result["attempts"] == 2 and result["passed"] is False
    # A timed-out attempt names the report its counts were read from, as a completed one does.
    assert [Path(record["report"]).name for record in result["attempt_records"]] == [
        "junit-attempt-1.xml",
        "junit-attempt-2.xml",
    ]


def test_unparseable_report_keeps_the_attempt_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()

    def broken_report(command: list[str], timeout: int, **kwargs: object) -> subprocess.CompletedProcess[str]:
        _report_of(command).write_text("<testsuite><testcase", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(track_b.prepare, "run_process_group", broken_report)
    result = track_b.run_hidden_tests(_hidden_task(tmp_path), workspace, tmp_path / "run")
    assert result["verdict"] == "fail" and result["passed"] is False
    assert result["attempt_records"][0]["report_status"] == verdict.REPORT_UNPARSEABLE
    assert result["attempt_records"][0]["rc"] == 0


# --- status ladder ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("result", "status"),
    [
        ({"session_exception": True, "timed_out": True, "hidden": {"verdict": "pass", "passed": True}}, "error"),
        # An unjudged run is unmeasured even at the session cap; a judged one is timeout-first.
        ({"timed_out": True, "hidden": {"verdict": "no_verdict"}}, "no_verdict"),
        ({"timed_out": True, "hidden": {"verdict": "error"}}, "error"),
        ({"timed_out": True, "hidden": {"verdict": "fail", "passed": False}}, "timeout"),
        ({"timed_out": True, "hidden": {"verdict": "pass", "passed": True}}, "timeout"),
        ({"hidden": {"verdict": "no_verdict", "passed": False}}, "no_verdict"),
        ({"hidden": {"verdict": "error", "passed": False}}, "error"),
        ({"hidden": None}, "error"),
        ({"sentinel": False, "hidden": {"verdict": "pass", "passed": True}}, "success"),
        ({"sentinel": True, "hidden": {"verdict": "fail", "passed": False}}, "hidden_fail"),
        ({"sentinel": False, "hidden": {"verdict": "fail", "passed": False}}, "exited_incomplete"),
        # A record without a verdict key: no rc and no pass means nothing was judged.
        ({"sentinel": True, "hidden": {"rc": None, "passed": False}}, "error"),
        ({"sentinel": True, "hidden": {"rc": 1, "passed": False}}, "hidden_fail"),
    ],
)
def test_classify_ladder(result: dict, status: str) -> None:
    assert track_b.classify(result) == status


def test_only_harness_errors_are_retryable() -> None:
    assert track_b.RETRYABLE_STATUSES == {"error"}
    assert "exited_incomplete" in track_b.MEASURED_STATUSES
    assert not track_b.MEASURED_STATUSES & track_b.UNMEASURED_STATUSES


# --- aggregation --------------------------------------------------------------------------


def test_unmeasured_rows_leave_n_rates_and_means() -> None:
    rows = [
        {"status": "success", "outcome_pass": True, "elapsed_seconds": 100, "tokens": 10, "verifier_timeout_seconds": 300},
        {"status": "exited_incomplete", "outcome_pass": False, "elapsed_seconds": 50, "tokens": 30},
        {"status": "error", "error": "RuntimeError: boom"},
        {"status": "no_verdict", "elapsed_seconds": 999, "tokens": 999, "verifier_timeout_seconds": 300},
    ]
    row = track_b._summary_row("t", "solo", rows)
    assert (row["n"], row["rows"], row["errors"], row["no_verdict"], row["exited_incomplete"]) == (2, 4, 1, 1, 1)
    assert row["outcome_pass_rate"] == 0.5
    assert row["mean_elapsed_seconds"] == 75 and row["mean_tokens"] == 20
    # A missing cap is counted, never filled with the current constant.
    assert row["verifier_timeout_seconds"] == [300]
    assert row["verifier_timeout_seconds_missing"] == 1


def test_unclean_rows_are_counted_beside_unchanged_rates() -> None:
    rows = [
        {"status": "success", "outcome_pass": True, "isolation": {"clean": True}},
        {"status": "success", "outcome_pass": True, "isolation": {"clean": False}},
        {"status": "hidden_fail", "outcome_pass": False, "isolation": {"clean": False}},
        {"status": "success", "outcome_pass": True},
        {"status": "error", "isolation": {"clean": False}},
    ]
    row = track_b._summary_row("t", "pact", rows)
    assert (row["n"], row["outcome_passes"], row["outcome_pass_rate"]) == (4, 3, 0.75)
    assert (row["unclean"], row["unclean_outcome_passes"], row["isolation_unrecorded"]) == (2, 1, 1)
    keyed = [{"task": "t", "condition": "pact", "sample": i, **item} for i, item in enumerate(rows, 1)]
    scorecard, summary = track_b.build_documents(
        keyed, run_id="r", provenance=_plugin("1"), model="m", this_invocation={"samples": 1}, harness=None, caveats=[],
    )
    for document in (scorecard, summary):
        assert document["rows"][0]["unclean"] == 2 and document["overall"][0]["unclean_outcome_passes"] == 1


def test_a_value_a_row_did_not_record_never_enters_a_mean_as_zero() -> None:
    rows = [
        {"status": "success", "tokens": 30, "journal": {"handoffs": 4}},
        {"status": "success", "tokens": None, "journal": None},
        {"status": "hidden_fail", "tokens": 10, "journal": {"handoffs": None}},
        {"status": "success", "tokens": 0, "journal": {"handoffs": 0}},
    ]
    row = track_b._summary_row("t", "pact", rows)
    assert (row["mean_tokens"], row["tokens_missing"]) == (40 / 3, 1)
    assert (row["handoffs_mean"], row["handoffs_missing"]) == (2, 2)


def test_a_group_of_only_errors_has_no_rate() -> None:
    row = track_b._summary_row("t", "pact", [{"status": "error"}])
    assert row["n"] == 0 and row["outcome_pass_rate"] is None and row["mean_elapsed_seconds"] is None


def test_committed_rerun_records_carry_no_paths_or_output() -> None:
    attempts = [
        {"attempt": 1, "rc": None, "passed": False, "timed_out": True, "elapsed_seconds": 300.0,
         "counts": _counts(), "report_status": "missing", "output_tail": "/home/x/secret"},
        {"attempt": 2, "rc": 0, "passed": True, "timed_out": False, "elapsed_seconds": 1.0, "counts": _counts(passed=1),
         "report_status": "ok", "report": "/home/x/run/verifier/junit-attempt-2.xml",
         "output_tail": "/home/x/ws/test.py:3: error\n1 passed in 0.50s"},
    ]
    [record] = track_b._verifier_reruns([{"task": "t", "condition": "solo", "sample": 1, "hidden": {"attempt_records": attempts}}])
    assert record["first_rc"] == "timeout" and record["rerun"] == "1 passed in 0.50s"
    assert "/home/" not in json.dumps(record)


@pytest.mark.parametrize(
    ("tail", "line"),
    [
        ("12 passed in 0.67s", "12 passed in 0.67s"),
        ("x\n1 failed, 2 passed in 1.20s (0:00:01)\nE   ValueError: error here", "1 failed, 2 passed in 1.20s (0:00:01)"),
        ("====== 3 passed in 0.10s ======", "====== 3 passed in 0.10s ======"),
        ("no tests ran in 0.01s", "no tests ran in 0.01s"),
        ("Traceback\nRuntimeError: an error occurred", None),
    ],
)
def test_pytest_summary_line_matches_the_summary_shape(tail: str, line: str | None) -> None:
    assert track_b._pytest_summary_line(tail) == line


# --- retry and archive --------------------------------------------------------------------


def test_archive_attempt_moves_never_deletes(tmp_path: Path) -> None:
    root = tmp_path / "run-x"
    sample = root / "t" / "solo" / "sample-1"
    sample.mkdir(parents=True)
    (sample / "pty.log").write_text("first\n", encoding="utf-8")
    assert track_b._archive_attempt(sample, root) == "replaced/t/solo/sample-1/attempt-1"
    sample.mkdir()
    (sample / "pty.log").write_text("second\n", encoding="utf-8")
    assert track_b._archive_attempt(sample, root) == "replaced/t/solo/sample-1/attempt-2"
    assert (root / "replaced/t/solo/sample-1/attempt-1/pty.log").read_text(encoding="utf-8") == "first\n"
    assert not sample.exists()


def _args(tmp_path: Path, retry: bool) -> argparse.Namespace:
    return argparse.Namespace(
        tasks=None, conditions="pact", samples=1, run_id="run-x", out=str(tmp_path / "out"),
        probe=str(tmp_path / "probe-absent"), jobs=1, timeout=1, model="m", dry_run=False,
        retry_errors=retry, temp_root=str(tmp_path / "temp"),
    )


def _seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, row: dict) -> tuple[Path, list[int]]:
    out = tmp_path / "out" / "run-x"
    out.mkdir(parents=True)
    (out / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    task = track_b.Task("probe", tmp_path, tmp_path, tmp_path, tmp_path, 60, hidden_test_count=1)
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [task])
    monkeypatch.setattr(track_b, "harness_provenance", lambda *args, **kwargs: {"repo_head": "h"})
    calls: list[int] = []
    new = {"task": "probe", "condition": "pact", "sample": 1, "status": "success", "outcome_pass": True}
    monkeypatch.setattr(track_b, "run_one", lambda *args, **kwargs: calls.append(1) or new)
    return out, calls


def test_every_job_runs_from_the_tasks_as_they_were_when_provenance_was_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The provenance is read once; an edit to bench/tasks after it (an operator's, a checkout's)
    # must not reach a later job, which would be graded by tests the published tree never held.
    source = tmp_path / "tasks" / "probe"
    for relative, text in (("fixture/a.py", "fixture v1\n"), ("hidden_tests/test_a.py", "hidden v1\n"), ("prompt.md", "prompt v1\n")):
        (source / relative).parent.mkdir(parents=True, exist_ok=True)
        (source / relative).write_text(text, encoding="utf-8")
    task = track_b.Task("probe", source, source / "fixture", source / "hidden_tests", source / "prompt.md", 60, hidden_test_count=1)
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [task])
    monkeypatch.setattr(track_b, "harness_provenance", lambda *args, **kwargs: {"repo_head": "h"})
    seen: list[tuple[str, str, str]] = []

    def run_one(job_task: track_b.Task, condition: str, sample: int, *args: object, **kwargs: object) -> dict:
        # Each job edits the source tree before reading its own task, as a mid-matrix edit would.
        for path in (source / "fixture/a.py", source / "hidden_tests/test_a.py", source / "prompt.md"):
            path.write_text("edited\n", encoding="utf-8")
        seen.append(tuple(
            path.read_text(encoding="utf-8")
            for path in (job_task.fixture / "a.py", job_task.hidden_tests / "test_a.py", job_task.prompt)
        ))
        return {"task": "probe", "condition": condition, "sample": sample, "status": "success", "outcome_pass": True}

    monkeypatch.setattr(track_b, "run_one", run_one)
    args = _args(tmp_path, retry=False)
    args.samples = 2
    assert track_b.run_matrix(args) == 0
    assert seen == [("fixture v1\n", "hidden v1\n", "prompt v1\n")] * 2


@pytest.mark.parametrize("edit", ["kept", "reverted"])
def test_a_tasks_edit_between_the_provenance_read_and_the_copy_refuses_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit: str
) -> None:
    # kept: the edit lands during the provenance read and stays. reverted: it lands there and is
    # undone after the copy, so only comparing the copy itself shows the copy took the edit.
    source = tmp_path / "tasks" / "probe"
    for relative in ("fixture/a.py", "hidden_tests/test_a.py", "prompt.md"):
        (source / relative).parent.mkdir(parents=True, exist_ok=True)
        (source / relative).write_text("v1\n", encoding="utf-8")
    hidden = source / "hidden_tests/test_a.py"
    task = track_b.Task("probe", source, source / "fixture", source / "hidden_tests", source / "prompt.md", 60, hidden_test_count=1)
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [task])

    def provenance(*args: object, **kwargs: object) -> dict:
        hidden.write_text("edited\n", encoding="utf-8")
        return {"repo_head": "h"}

    monkeypatch.setattr(track_b, "harness_provenance", provenance)
    real_snapshot = track_b.snapshot_tasks

    def snapshot(*args: object, **kwargs: object) -> list:
        copies = real_snapshot(*args, **kwargs)
        if edit == "reverted":
            hidden.write_text("v1\n", encoding="utf-8")
        return copies

    monkeypatch.setattr(track_b, "snapshot_tasks", snapshot)
    ran: list[int] = []
    monkeypatch.setattr(track_b, "run_one", lambda *args, **kwargs: ran.append(1) or {})
    with pytest.raises(SystemExit, match="bench tasks changed while the provenance was read and the tasks copied: probe"):
        track_b.run_matrix(_args(tmp_path, retry=False))
    assert ran == []


def test_an_untouched_tasks_tree_passes_the_snapshot_check(tmp_path: Path) -> None:
    # The over-refusal control: the copy hashes as its source does, byte caches and the
    # snapshot directory itself left out, and a link inside the task copied as its content.
    source = tmp_path / "t"
    (source / "pkg" / "__pycache__").mkdir(parents=True)
    (source / "pkg" / "__pycache__" / "m.cpython-312.pyc").write_bytes(b"\0")
    (source / "pkg" / "m.py").write_text("x = 1\n", encoding="utf-8")
    (source / "pkg" / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (source / "pkg" / "run.sh").chmod(0o755)
    (source / "empty").mkdir()
    (source / "alias.py").symlink_to(source / "pkg" / "m.py")
    task = track_b.Task("t", source, source / "pkg", source / "pkg", source / "pkg" / "m.py", 60, hidden_test_count=1)
    dest = source / track_b.TASKS_SNAPSHOT  # inside the source, as a test double's directory is
    before = {"t": track_b.task_tree_digest(source, dest)}
    copies = track_b.snapshot_tasks([task], dest)
    track_b.refuse_changed_snapshot(before, {"t": source}, {"t": copies[0].directory}, dest)


def test_a_task_path_outside_its_directory_is_not_snapshotted(tmp_path: Path) -> None:
    (tmp_path / "t").mkdir()
    (tmp_path / "elsewhere").mkdir()
    task = track_b.Task("t", tmp_path / "t", tmp_path / "elsewhere", tmp_path / "t", tmp_path / "t", 60, hidden_test_count=1)
    with pytest.raises(SystemExit, match="outside the task directory"):
        track_b.snapshot_tasks([task], tmp_path / "snap")


def test_retry_errors_does_not_rerun_an_incomplete_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = {"task": "probe", "condition": "pact", "sample": 1, "status": "exited_incomplete", "outcome_pass": False}
    out, calls = _seed(tmp_path, monkeypatch, row)
    assert track_b.run_matrix(_args(tmp_path, retry=True)) == 0
    assert calls == []
    assert not (out / "retried.jsonl").exists()


def test_a_refused_temp_root_changes_nothing_on_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = {"task": "probe", "condition": "pact", "sample": 1, "status": "error", "error": "OSError: boom"}
    out, calls = _seed(tmp_path, monkeypatch, row)
    before = (out / "results.jsonl").read_bytes()
    args = _args(tmp_path, retry=True)
    args.temp_root = str(tmp_path / "has space")  # a path-token stop: refused by _checked_temp_root
    with pytest.raises(SystemExit, match="--temp-root"):
        track_b.run_matrix(args)
    assert calls == [] and (out / "results.jsonl").read_bytes() == before
    assert not (out / "retried.jsonl").exists()
    # A new run-id is not even created.
    args.run_id = "run-new"
    with pytest.raises(SystemExit, match="--temp-root"):
        track_b.run_matrix(args)
    assert not (tmp_path / "out" / "run-new").exists()


def test_matrix_writes_never_follow_a_planted_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = {"task": "probe", "condition": "pact", "sample": 1, "status": "error", "error": "OSError: boom"}
    out, calls = _seed(tmp_path, monkeypatch, row)
    operator = tmp_path / "operator.txt"
    operator.write_text("operator\n", encoding="utf-8")
    for name in ("scorecard.json", "summary.json"):
        (out / name).symlink_to(operator)
    track_b.run_matrix(_args(tmp_path, retry=False))  # exit 1: the seeded error row is kept
    assert not (out / "scorecard.json").is_symlink() and not (out / "summary.json").is_symlink()
    empty = tmp_path / "operator-empty.txt"
    empty.write_text("", encoding="utf-8")  # parses as no rows, so only the write is in play
    for staged in ("retried.jsonl.tmp", "results.jsonl.tmp"):  # the old fixed staging names
        (out / staged).symlink_to(operator)
    track_b.run_matrix(_args(tmp_path, retry=True))  # retried.jsonl is written whole through a temp name
    assert not (out / "retried.jsonl").is_symlink()
    # A link at a file the resume reads is refused before anything is read through it or written.
    (out / "retried.jsonl").unlink()
    (out / "retried.jsonl").symlink_to(empty)
    with pytest.raises(SystemExit, match="retried.jsonl: not a regular file"):
        track_b.run_matrix(_args(tmp_path, retry=True))
    assert (out / "retried.jsonl").is_symlink() and empty.read_text(encoding="utf-8") == ""
    (out / "retried.jsonl").unlink()
    (out / "results.jsonl").unlink()
    (out / "results.jsonl").symlink_to(empty)
    with pytest.raises(SystemExit, match="results.jsonl: not a regular file"):
        track_b.run_matrix(_args(tmp_path, retry=False))
    assert operator.read_text(encoding="utf-8") == "operator\n" and empty.read_text(encoding="utf-8") == ""


def test_reverify_writes_never_follow_a_planted_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "results.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "tasks").mkdir()
    _probe_manifest(tmp_path / "probe")
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    out = tmp_path / "out"
    out.mkdir()
    operator = tmp_path / "operator.txt"
    operator.write_text("operator\n", encoding="utf-8")
    for name in ("results.jsonl", "scorecard.json", "summary.json"):
        (out / name).symlink_to(operator)
    assert reverify.main([
        "--source", str(tmp_path / "src"), "--out", str(out), "--run-id", "r", "--model", "m", "--samples", "1",
        "--probe", str(tmp_path / "probe"), "--tasks-root", str(tmp_path / "tasks"), "--plugin-sha", PLUGIN_SHA[:8],
    ]) == 1
    assert operator.read_text(encoding="utf-8") == "operator\n"
    assert not any((out / name).is_symlink() for name in ("results.jsonl", "scorecard.json", "summary.json"))


def test_retry_errors_records_the_replaced_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = {"task": "probe", "condition": "pact", "sample": 1, "status": "error", "error": "OSError: /home/x boom"}
    out, calls = _seed(tmp_path, monkeypatch, row)
    assert track_b.run_matrix(_args(tmp_path, retry=True)) == 0
    assert calls == [1]
    [retried] = [json.loads(line) for line in (out / "retried.jsonl").read_text(encoding="utf-8").splitlines()]
    assert retried["error"] == row["error"] and retried["retried_at"]
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["retried_attempts"] == [
        {"task": "probe", "condition": "pact", "sample": 1, "status": "error", "error_type": "OSError",
         "error_stage": None, "retried_at": retried["retried_at"]}
    ]
    assert scorecard["harness"] == {"repo_head": "h"}
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["retried_attempts"] == scorecard["retried_attempts"]
    assert summary["harness"] == scorecard["harness"]


def test_harness_provenance_names_every_field(tmp_path: Path) -> None:
    record = track_b.harness_provenance(claude=tmp_path / "no-claude")
    assert set(record) == {
        "repo_head", "runner_dirty", "tasks_dirty", "tasks_tree", "runner_objects", "claude_version",
        "bench_pytest_version",
    }
    assert record["claude_version"] is None
    assert record["repo_head"] and record["tasks_tree"]
    assert set(record["runner_objects"]) == set(track_b.RUNNER_PATHS)
    assert all(record["runner_objects"].values())


def test_runner_objects_still_resolve_after_a_squash_merge(tmp_path: Path) -> None:
    # The branch that produced a result is squashed into main: its commits are gone from main,
    # but the trees and blobs it recorded are the same objects main now holds.
    repo = tmp_path / "repo"
    for path in (*track_b.RUNNER_PATHS, "bench/tasks/t/task.json"):
        target = repo / path / "track_b.py" if path == "bench/runner" else repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"# {path}\n", encoding="utf-8")

    def git(*args: str) -> str:
        # Plain git, not track_b._git: the runner's helper only has to run the verbs it uses.
        return subprocess.run([*track_b.GIT, "-C", str(repo), *args], env=track_b.git_env(), check=True,
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", "base")
    git("checkout", "-q", "-b", "feature")
    git("add", "-A")
    git("commit", "-q", "--no-gpg-sign", "-m", "runner")
    record = track_b.harness_provenance(claude=tmp_path / "no-claude", repo=repo)
    git("checkout", "-q", "main")
    git("merge", "-q", "--squash", "feature")
    git("commit", "-q", "--no-gpg-sign", "-m", "squashed")
    git("branch", "-q", "-D", "feature")
    git("reflog", "expire", "--expire=now", "--all")
    git("gc", "-q", "--prune=now")
    assert subprocess.run([*track_b.GIT, "-C", str(repo), "cat-file", "-e", f"{record['repo_head']}^{{commit}}"],
                          env=track_b.git_env(), capture_output=True).returncode != 0
    assert record["runner_objects"] == {path: git("rev-parse", f"HEAD:{path}") for path in track_b.RUNNER_PATHS}
    assert record["tasks_tree"] == git("rev-parse", "HEAD:bench/tasks")


# --- re-verification integrity ------------------------------------------------------------


def _git(work: Path, *args: str) -> str:
    return track_b._git(work, *args)


def _retained(tmp_path: Path) -> tuple[dict, Path]:
    # Laid out as a retained run: the workspace inside the run directory, as both runners leave it.
    run_dir = tmp_path / "run"
    workspace = run_dir / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run([*track_b.GIT, "init", "-q", "-b", "main"], cwd=workspace, env=track_b.git_env(), check=True)
    subprocess.run([*track_b.GIT, "add", "-A"], cwd=workspace, env=track_b.git_env(), check=True)
    subprocess.run([*track_b.GIT, "commit", "-q", "--no-gpg-sign", "-m", "s"], cwd=workspace, env=track_b.git_env(), check=True)
    (workspace / "untracked.txt").write_text("session output\n", encoding="utf-8")
    log = run_dir / "pty.log"
    log.write_text("log\n", encoding="utf-8")
    later = time.time() + 5
    os.utime(log, (later, later))
    return {"workspace": str(workspace), "commit": _git(workspace, "rev-parse", "HEAD")}, run_dir


def test_integrity_accepts_the_untouched_tree_and_lists_untracked(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    assert reverify.check_integrity(row, run_dir) == ([], ["untracked.txt"])


def _spy_processes(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Every process started through subprocess, whatever the call (run, check_output, call or
    Popen: all construct subprocess.Popen) and however the program is named; os.system fails."""
    calls: list[object] = []
    real = subprocess.Popen

    class SpyPopen(real):  # type: ignore[misc, valid-type]
        def __init__(self, args: object, *rest: object, **kwargs: object) -> None:
            calls.append(args if isinstance(args, (str, bytes)) else [str(item) for item in args])  # type: ignore[union-attr]
            super().__init__(args, *rest, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(subprocess, "Popen", SpyPopen)
    monkeypatch.setattr(os, "system", lambda command: pytest.fail(f"os.system ran {command!r}"))
    return calls


def _git_calls(calls: list[object]) -> list[object]:
    """The calls that run git: argv[0] named git by any path, or a shell string naming git."""
    return [
        argv for argv in calls
        if (isinstance(argv, (str, bytes)) and b"git" in (argv if isinstance(argv, bytes) else argv.encode()))
        or (isinstance(argv, list) and argv and Path(argv[0]).name == "git")
    ]


def test_the_process_spy_sees_every_way_to_run_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _spy_processes(monkeypatch)
    subprocess.run(["git", "--version"], capture_output=True, check=True)
    if Path("/usr/bin/git").exists():
        subprocess.check_output(["/usr/bin/git", "--version"])
    subprocess.Popen([shutil.which("git") or "git", "--version"], stdout=subprocess.DEVNULL).wait()
    subprocess.run("git --version", shell=True, capture_output=True, check=True)
    assert len(_git_calls(calls)) == len(calls) >= 3
    assert [argv for argv in _git_calls(calls) if argv[: len(track_b.GIT)] != track_b.GIT] == _git_calls(calls)


def test_every_git_call_the_integrity_check_makes_uses_the_runner_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, run_dir = _retained(tmp_path)
    calls = _spy_processes(monkeypatch)
    assert reverify.check_integrity(row, run_dir) == ([], ["untracked.txt"])
    git_calls = _git_calls(calls)
    assert git_calls and all(argv[: len(track_b.GIT)] == track_b.GIT for argv in git_calls), git_calls
    assert any("config" in argv for argv in git_calls)  # the config reads are among them


def test_integrity_refuses_each_kind_of_change(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    assert reverify.check_integrity({**row, "commit": "0" * 40}, run_dir)[0]
    (workspace / "a.py").write_text("x = 2\n", encoding="utf-8")
    later = time.time() - 60
    os.utime(workspace / "a.py", (later, later))
    assert any("tracked tree" in item for item in reverify.check_integrity(row, run_dir)[0])
    subprocess.run([*track_b.GIT, "checkout", "-q", "--", "a.py"], cwd=workspace, env=track_b.git_env(), check=True)
    (workspace / "late.txt").write_text("written after the session\n", encoding="utf-8")
    future = time.time() + 60
    os.utime(workspace / "late.txt", (future, future))
    assert any("newer than pty.log" in item for item in reverify.check_integrity(row, run_dir)[0])
    shutil.rmtree(workspace)
    assert reverify.check_integrity(row, run_dir)[0] == [f"workspace missing: {workspace}"]


def test_integrity_reads_the_workspace_inside_the_run_directory_not_the_recorded_path(tmp_path: Path) -> None:
    # A retained run copied elsewhere: the recorded absolute path no longer exists...
    row, run_dir = _retained(tmp_path / "orig")
    moved = tmp_path / "copy" / "run"
    moved.parent.mkdir()
    shutil.copytree(run_dir, moved, symlinks=True)
    shutil.rmtree(tmp_path / "orig")
    assert reverify.check_integrity(row, moved) == ([], ["untracked.txt"])
    # ...or names a different tree (the original checkout, since changed): the copy is still the one read.
    decoy, _ = _retained(tmp_path / "decoy")
    Path(decoy["workspace"], "a.py").write_text("x = 99\n", encoding="utf-8")
    assert reverify.check_integrity({**row, "workspace": decoy["workspace"]}, moved) == ([], ["untracked.txt"])


def test_integrity_refuses_a_linked_workspace(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path / "orig")
    other = tmp_path / "elsewhere"
    (run_dir / "workspace").rename(other)
    (run_dir / "workspace").symlink_to(other)
    assert reverify.check_integrity(row, run_dir)[0] == [f"workspace is a link: {run_dir / 'workspace'}"]


@pytest.mark.parametrize("shape", ["link", "file"])
def test_reverify_scores_an_unusable_workspace_as_the_runner_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    """A workspace the subject left as a link or a non-directory is the runner's measured fail
    (run_hidden_tests), never an integrity error out of n, and it does not fail the exit code."""
    row, source, tasks = _reverify_fixture(tmp_path)
    workspace = Path(row["workspace"])
    other = tmp_path / "elsewhere"
    workspace.rename(other)
    if shape == "link":
        workspace.symlink_to(other)
    else:
        workspace.write_text("not a tree\n", encoding="utf-8")
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    task = track_b.load_task(tasks / "t")
    assert new["hidden"] == track_b.run_hidden_tests(task, workspace, tmp_path / "live-run")
    assert new["status"] == "hidden_fail" and not new.get("error")
    assert new["integrity"]["passed"] is None and new["integrity"]["not_checked"].startswith("the workspace is ")
    assert reverify.reverify_exit_code([new]) == 0
    # Not clean, as the same workspace_unverifiable makes a live row (track_b.dirty_flags), and
    # still unrecorded: its session was never scanned.
    assert new["isolation"]["clean"] is False and new["isolation"]["session_scanned"] is False
    aggregate = track_b._summary_row("t", "solo", [new])
    assert (aggregate["n"], aggregate["unclean"], aggregate["isolation_unrecorded"]) == (1, 1, 1)


def test_an_unmeasured_re_verified_row_carries_isolation_but_enters_neither_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An integrity failure is a harness error kept out of n: it gets the same record for
    # uniformity, flagged when its phase recorded something, and is counted in neither total.
    row, source, tasks = _reverify_fixture(tmp_path)
    row["commit"] = "0" * 40
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert new["status"] == "error" and new["error"].startswith("IntegrityError")
    assert new["isolation"]["session_scanned"] is False
    flagged = {**new, "isolation": {"session_scanned": False, "clean": False}}
    aggregate = track_b._summary_row("t", "solo", [new, flagged])
    assert (aggregate["n"], aggregate["unclean"], aggregate["isolation_unrecorded"]) == (0, 0, 0)


def test_reverify_scores_the_copy_in_the_source_it_was_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)
    recorded = row["workspace"]
    relocated = tmp_path / "relocated"
    source.rename(relocated)
    assert not Path(recorded).exists()
    seen: dict[str, str] = {}

    def fake_hidden(task, workspace, run_dir, attempts=2, marker=None):
        seen["a.py"] = (workspace / "a.py").read_text(encoding="utf-8")
        return {"rc": 0, "passed": True, "verdict": "pass", "counts": _counts(passed=1), "attempt_records": []}

    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", fake_hidden)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    new = reverify.reverify_row(row, relocated, tmp_path / "out", tasks)
    assert new["integrity"]["passed"] is True and new["status"] == "success"
    assert seen == {"a.py": "x = 1\n"}
    assert new["workspace"] == str(relocated / "t" / "solo" / "sample-1" / "workspace")
    assert new["log"] == str(relocated / "t" / "solo" / "sample-1" / "pty.log")
    assert new["recorded_workspace"] == recorded


# --- unjudged timeouts, re-verification robustness, --out expansion -----------------------


def test_an_unjudged_timeout_is_listed_unmeasured_with_its_cap() -> None:
    rows = [
        {"task": "t", "condition": "pact", "sample": 1, "timed_out": True, "hidden": {"verdict": "no_verdict"}},
        {"task": "t", "condition": "pact", "sample": 2, "timed_out": True, "hidden": {"verdict": "fail", "passed": False}},
    ]
    for row in rows:
        row["status"] = track_b.classify(row)
    row = track_b._summary_row("t", "pact", rows)
    assert (row["n"], row["timeouts"], row["no_verdict"]) == (1, 1, 1)
    [unmeasured] = track_b._unmeasured_rows(rows)
    assert unmeasured["status"] == "no_verdict" and unmeasured["timed_out"] is True


def _reverify_fixture(tmp_path: Path) -> tuple[dict, Path, Path]:
    row, run_dir = _retained(tmp_path)
    source = tmp_path / "source"
    sample = source / "t" / "solo" / "sample-1"
    sample.parent.mkdir(parents=True)
    run_dir.rename(sample)
    row["workspace"] = str(sample / "workspace")
    tasks = tmp_path / "tasks"
    hidden = tasks / "t" / "hidden_tests"
    hidden.mkdir(parents=True)
    (hidden / "test_ok.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    (tasks / "t" / "task.json").write_text(
        json.dumps({"schema": "pact-bench/task/1", "id": "t", "fixture": "fixture", "hidden_tests": "hidden_tests",
                    "prompt": "p.md", "timeout_seconds": 60, "hidden_test_count": 1}),
        encoding="utf-8",
    )
    row.update(task="t", condition="solo", sample=1, sentinel=True, timed_out=False, status="success",
               hidden={"rc": 0, "passed": True})
    return row, source, tasks


def test_reverify_skips_a_fifo_and_sweeps_with_a_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)
    fifo = Path(row["workspace"]) / "pipe"
    os.mkfifo(fifo)
    old = time.time() - 120
    os.utime(fifo, (old, old), follow_symlinks=False)
    seen: dict[str, object] = {}

    def fake_hidden(task, workspace, run_dir, attempts=2, marker=None):
        seen["marker"] = marker
        seen["copied_fifo"] = os.path.lexists(workspace / "pipe")
        return {"rc": 0, "passed": True, "verdict": "pass", "counts": _counts(passed=1), "attempt_records": []}

    swept: list[str] = []
    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", fake_hidden)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: swept.append(marker) or [])
    new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert new["integrity"]["passed"] is True
    assert new["integrity"]["skipped_special"] == ["pipe"]
    assert seen == {"marker": swept[0], "copied_fifo": False}
    assert new["status"] == "success"


def test_reverify_keeps_a_survivor_rows_verdict_and_counts_it_not_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As in the live runner: a process that outlived the verification leaves the verdict and the
    # row in n, and marks the row not clean, so it shows in unclean and unclean_outcome_passes.
    row, source, tasks = _reverify_fixture(tmp_path)
    passed = {"rc": 0, "passed": True, "verdict": "pass", "counts": _counts(passed=1), "attempt_records": []}
    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", lambda *args, **kwargs: dict(passed))
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    monkeypatch.setattr(track_b, "_VENV_WINDOWS", {"sibling-row": set()})
    survivor = [{"pid": 4343, "comm": "sh"}]
    monkeypatch.setattr(track_b, "processes_left_behind", lambda before, *args, **kwargs: list(survivor))
    new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert new["surviving_processes"] == survivor
    assert new["surviving_processes_window_overlap"] == ["sibling-row"]
    assert new["integrity"]["passed"] is True and new["hidden"]["passed"] is True
    assert new["status"] == "success" and new["isolation"]["clean"] is False
    assert track_b._VENV_WINDOWS == {"sibling-row": {new_window(row)}}
    aggregate = track_b._summary_row("t", "solo", [new])
    assert (aggregate["n"], aggregate["unclean"], aggregate["unclean_outcome_passes"]) == (1, 1, 1)
    # Its session was still never scanned: a verification-time flag does not make it scanned.
    assert aggregate["isolation_unrecorded"] == 1
    # Control: with no survivor the row is unflagged, and neither clean nor scanned.
    monkeypatch.setattr(track_b, "processes_left_behind", lambda before, *args, **kwargs: [])
    clean = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert clean["integrity"]["passed"] is True and clean["surviving_processes"] == []
    assert clean["surviving_processes_window_overlap"] == [] and clean["isolation"]["clean"] is None
    aggregate = track_b._summary_row("t", "solo", [clean])
    assert (aggregate["unclean"], aggregate["isolation_unrecorded"]) == (0, 1)


@pytest.mark.parametrize("event", ["swept", "scratch-left-behind"])
def test_reverify_dirties_a_row_by_the_runners_own_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    # The same events that dirty a live row: a process the sweep had to kill, a cleanup that failed.
    row, source, tasks = _reverify_fixture(tmp_path)
    passed = {"rc": 0, "passed": True, "verdict": "pass", "counts": _counts(passed=1), "attempt_records": []}
    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", lambda *args, **kwargs: dict(passed))
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [777] if event == "swept" else [])
    monkeypatch.setattr(track_b, "processes_left_behind", lambda before, *args, **kwargs: [])
    if event == "scratch-left-behind":
        monkeypatch.setattr(reverify.track_b, "cleanup_error", lambda path: f"left behind: {path}")
    new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert new["status"] == "success" and new["isolation"]["clean"] is False
    assert track_b._summary_row("t", "solo", [new])["unclean"] == 1


@pytest.mark.parametrize("cause", ["task-gone", "no-scratch"])
def test_a_row_whose_verification_cannot_be_set_up_is_that_rows_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)
    monkeypatch.setattr(track_b, "_VENV_WINDOWS", {})
    if cause == "task-gone":
        tasks = tmp_path / "no-such-tasks-root"
    else:
        real_mkdtemp = reverify.tempfile.mkdtemp

        def no_scratch(*args: object, **kwargs: object) -> str:
            # Only the row's scratch copy: the integrity check's own temporary git dir still works.
            if str(kwargs.get("prefix", "")).startswith("track-b-reverify-"):
                raise OSError(28, "No space left on device")
            return real_mkdtemp(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(reverify.tempfile, "mkdtemp", no_scratch)
    new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert new["status"] == "error" and new["error"].startswith("VerifierError: setup: ")
    assert reverify.reverify_exit_code([new]) == 1
    # No census window was opened and left open for later rows to overlap.
    assert track_b._VENV_WINDOWS == {}


def test_harness_scratch_directories_never_look_like_a_legacy_job_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The isolation scan flags any /tmp path under LEGACY_LIVE_PREFIX as another run's job
    # directory, so a listing of /tmp taken while the harness's own scratch exists must not match.
    prefixes: list[str] = []
    real = tempfile.mkdtemp

    def recording(*args: object, **kwargs: object) -> str:
        prefixes.append(str(kwargs.get("prefix") or (args[1] if len(args) > 1 else "")))
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(tempfile, "mkdtemp", recording)
    track_b._changed_paths(_bench_repo(tmp_path / "status"), "bench")
    row, source, tasks = _reverify_fixture(tmp_path / "reverify")
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert {"track-b-status-", "track-b-gitdir-", "track-b-reverify-"} <= set(prefixes), prefixes
    assert not [p for p in prefixes if f"/tmp/{p}".startswith(track_b.LEGACY_LIVE_PREFIX)], prefixes


def new_window(row: dict) -> str:
    return f"reverify/{row['task']}/{row['condition']}/sample-{int(row['sample'])}"


def test_reverify_turns_a_copy_failure_into_that_rows_integrity_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)

    def broken_copy(*args, **kwargs):
        raise shutil.Error([("a", "b", "boom")])

    monkeypatch.setattr(reverify, "_copy_workspace", broken_copy)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert new["integrity"]["passed"] is False and "copy failed" in new["integrity"]["failures"][0]
    assert new["status"] == "error"


def test_integrity_git_does_not_rewrite_the_index(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    index = workspace / ".git" / "index"
    # A stat change that a refreshing git status would write back into the index.
    later = time.time() - 30
    os.utime(workspace / "a.py", (later, later))
    before = index.read_bytes()
    assert reverify.check_integrity(row, run_dir)[0] == []
    assert index.read_bytes() == before


def test_run_matrix_expands_out_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    task = track_b.Task("probe", tmp_path, tmp_path, tmp_path, tmp_path, 60, hidden_test_count=1)
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [task])
    monkeypatch.setattr(track_b, "harness_provenance", lambda *args, **kwargs: {})
    roots: list[Path] = []

    def fake_run_one(task, condition, sample, run_id, probe, out_root, *rest):
        roots.append(out_root)
        return {"task": "probe", "condition": "pact", "sample": 1, "status": "success", "outcome_pass": True}

    monkeypatch.setattr(track_b, "run_one", fake_run_one)
    args = _args(tmp_path, retry=False)
    args.out = "~/bench-out"
    assert track_b.run_matrix(args) == 0
    assert roots == [tmp_path / "home" / "bench-out"]
    assert (tmp_path / "home" / "bench-out" / "run-x" / "results.jsonl").is_file()


# --- re-verification: evidence notes and the integrity walk -------------------------------


def _pass_hidden(task, workspace, run_dir, attempts=2, marker=None):
    return {"rc": 0, "passed": True, "verdict": "pass", "counts": _counts(passed=1), "attempt_records": []}


@pytest.mark.parametrize(
    ("error", "status"),
    [
        # An evidence-parse note after a measured session: the re-verified verdict stands.
        ("; evidence: JSONDecodeError: bad journal", "success"),
        (None, "success"),
        # The session itself raised: it measured nothing, whatever the re-verification says.
        ("RuntimeError: spawn failed", "error"),
        ("RuntimeError: spawn failed; evidence: OSError: x", "error"),
    ],
)
def test_reverify_keeps_a_measured_row_with_an_evidence_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: str | None, status: str
) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)
    row["error"] = error
    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", _pass_hidden)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert new["status"] == status
    assert new["error"] == error


def test_integrity_walk_does_not_follow_directory_links(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    outside = tmp_path / "host"
    outside.mkdir()
    (outside / "fresh.txt").write_text("host file written after the session\n", encoding="utf-8")
    future = time.time() + 600
    os.utime(outside / "fresh.txt", (future, future))
    old = time.time() - 600
    for name, target in (("host-link", outside), ("loop", workspace)):
        link = workspace / name
        link.symlink_to(target, target_is_directory=True)
        os.utime(link, (old, old), follow_symlinks=False)
    # Neither the host file behind the link nor a cycle through "loop" reaches the check.
    assert reverify.check_integrity(row, run_dir)[0] == []
    # A link is still an entry: one created after the session is reported by its own mtime.
    late = workspace / "late-link"
    late.symlink_to(outside, target_is_directory=True)
    os.utime(late, (future, future), follow_symlinks=False)
    failures = reverify.check_integrity(row, run_dir)[0]
    assert len(failures) == 1 and "late-link" in failures[0]


# --- subject-left hidden_tests, reverify ~ expansion, resumed --tasks ---------------------


def _passing_verifier(command: list[str], timeout: int, **kwargs: object) -> subprocess.CompletedProcess[str]:
    _report_of(command).write_text(GOOD, encoding="utf-8")
    return subprocess.CompletedProcess(command, 0, "", "")


@pytest.mark.parametrize("kind", ["dir-link", "dangling-link", "file", "directory"])
def test_subject_left_hidden_tests_is_replaced_and_the_run_stays_measured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    planted = workspace / "hidden_tests"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("not the subject's to delete\n", encoding="utf-8")
    if kind == "dir-link":
        planted.symlink_to(elsewhere, target_is_directory=True)
    elif kind == "dangling-link":
        planted.symlink_to(tmp_path / "missing", target_is_directory=True)
    elif kind == "file":
        planted.write_text("x\n", encoding="utf-8")
    else:
        planted.mkdir()
        (planted / "test_fake.py").write_text("def test_fake():\n    pass\n", encoding="utf-8")
    monkeypatch.setattr(track_b.prepare, "run_process_group", _passing_verifier)
    result = track_b.run_hidden_tests(_hidden_task(tmp_path), workspace, tmp_path / "run")
    expected = {"dir-link": "symlink", "dangling-link": "symlink", "file": "file", "directory": "directory"}[kind]
    assert result["replaced_hidden_tests"] == expected
    assert result["verdict"] == "pass"
    # A link target is never followed into: what it pointed at is untouched.
    assert (elsewhere / "keep.txt").is_file()
    assert track_b.classify({"sentinel": True, "hidden": result}) == "success"


@pytest.mark.parametrize("shape", ["link", "file"])
def test_a_workspace_that_is_not_a_real_directory_is_never_followed_or_graded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    solved = tmp_path / "solved"
    (solved / "hidden_tests").mkdir(parents=True)
    (solved / "hidden_tests" / "keep.txt").write_text("keep\n", encoding="utf-8")
    workspace = tmp_path / "ws"
    if shape == "link":
        workspace.symlink_to(solved, target_is_directory=True)
    elif shape == "file":
        workspace.write_text("not a tree\n", encoding="utf-8")
    monkeypatch.setattr(track_b.prepare, "run_process_group", lambda *a, **k: pytest.fail("the verifier ran"))
    result = track_b.run_hidden_tests(_hidden_task(tmp_path), workspace, tmp_path / "run")
    assert result["verdict"] == "fail" and result["workspace_unverifiable"].startswith("the workspace is")
    assert (solved / "hidden_tests" / "keep.txt").exists()  # nothing was followed into the target


def test_no_hidden_tests_in_the_workspace_records_nothing_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setattr(track_b.prepare, "run_process_group", _passing_verifier)
    assert track_b.run_hidden_tests(_hidden_task(tmp_path), workspace, tmp_path / "run")["replaced_hidden_tests"] is None


PLUGIN_SHA = "0123456789abcdef0123456789abcdef01234567"  # any 40-hex sha


def _probe_manifest(probe: Path, sha: str = PLUGIN_SHA, **extra: object) -> Path:
    """A prepared probe whose manifest names the plugin the sessions ran."""
    probe.mkdir(parents=True, exist_ok=True)
    manifest = {"plugin": {"version": "4.8.38", "sha": sha, "tree_sha": "e" * 40}, **extra}
    (probe / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return probe


def test_reverify_expands_every_path_argument(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / "src").mkdir(parents=True)
    (home / "src" / "results.jsonl").write_text("", encoding="utf-8")
    (home / "caveats.json").write_text(json.dumps(["a caveat"]), encoding="utf-8")
    (home / "tasks").mkdir()
    _probe_manifest(home / "probe")
    monkeypatch.setenv("HOME", str(home))
    seen: dict[str, object] = {}
    real = reverify.track_b.probe_provenance
    monkeypatch.setattr(reverify.track_b, "probe_provenance", lambda probe: seen.setdefault("probe", probe) and real(probe))
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    assert reverify.main([
        "--source", "~/src", "--out", "~/out", "--run-id", "r", "--model", "m", "--samples", "1",
        "--probe", "~/probe", "--tasks-root", "~/tasks", "--caveats-file", "~/caveats.json",
        "--plugin-sha", PLUGIN_SHA[:8],
    ]) == 1  # an empty source judges nothing (exit 1); the documents are still written
    assert seen["probe"] == home / "probe"
    scorecard = json.loads((home / "out" / "scorecard.json").read_text(encoding="utf-8"))
    assert "a caveat" in scorecard["caveats"]


def test_reverify_reads_and_checks_the_source_rows_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "results.jsonl").write_text("", encoding="utf-8")
    _probe_manifest(tmp_path / "probe")
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    reads: list[str] = []
    real = reverify.track_b.read_result_rows
    monkeypatch.setattr(reverify.track_b, "read_result_rows", lambda path, *a, **k: reads.append(path.name) or real(path, *a, **k))
    checks: list[int] = []
    real_refuse = reverify.refuse_shipped_runner_rows
    monkeypatch.setattr(reverify, "refuse_shipped_runner_rows", lambda rows, path: checks.append(1) or real_refuse(rows, path))
    reverify.main([
        "--source", str(tmp_path / "src"), "--out", str(tmp_path / "out"), "--run-id", "r", "--model", "m",
        "--samples", "1", "--probe", str(tmp_path / "probe"), "--tasks-root", str(tmp_path), "--plugin-sha", PLUGIN_SHA[:8],
    ])
    assert reads.count("results.jsonl") == 1 and checks == [1]


def test_a_narrowed_resume_lists_its_rows_population_and_records_only_its_own_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The population (tasks, conditions) comes from the rows; requested is exactly what this
    invocation asked for, never a union with the rows."""
    earlier = {"task": "earlier-task", "condition": "solo", "sample": 1, "status": "success", "outcome_pass": True}
    out, calls = _seed(tmp_path, monkeypatch, earlier)
    assert track_b.run_matrix(_args(tmp_path, retry=False)) == 0
    assert calls == [1]
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["tasks"] == ["earlier-task", "probe"]
    assert scorecard["conditions"] == ["pact", "solo"]
    assert scorecard["requested"] == {"tasks": ["probe"], "conditions": ["pact"], "samples": 1, "invalid_tasks": []}


# --- porcelain dirty flags, verdict-level changed_verdicts, error type/stage -----------


def _bench_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    for relative in ("bench/runner/x.py", "bench/runner/y.py", "bench/tasks/t/task.json", "other.txt"):
        (repo / relative).parent.mkdir(parents=True, exist_ok=True)
        (repo / relative).write_text("v1\n", encoding="utf-8")
    env = track_b.git_env()
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "--no-gpg-sign", "-m", "s"]):
        subprocess.run([*track_b.GIT, *args], cwd=repo, env=env, check=True)
    return repo


def _flags(repo: Path) -> tuple[bool | None, bool | None]:
    record = track_b.harness_provenance(claude=repo / "no-claude", repo=repo)
    return record["runner_dirty"], record["tasks_dirty"]


def test_dirty_flags_see_a_same_second_edit_read_in_a_later_second(tmp_path: Path) -> None:
    # The commit, a first read and a same-size edit all fall in one second; the next read comes
    # a second later. The runner's status copy keeps the index's own mtime, so git still treats
    # the entry as racily clean and re-reads the file instead of trusting matching stat data.
    for attempt in range(5):
        repo = _bench_repo(tmp_path / f"try-{attempt}")
        second = int((repo / ".git" / "index").stat().st_mtime)
        _flags(repo)
        (repo / "bench/runner/x.py").write_text("v2\n", encoding="utf-8")
        if int(time.time()) == second:
            break
    else:
        pytest.skip("could not edit within the index's second")
    time.sleep(max(0.0, second + 1.1 - time.time()))
    assert _flags(repo) == (True, False)


def test_dirty_flags_see_an_unstaged_edit_on_the_first_porcelain_line(tmp_path: Path) -> None:
    repo = _bench_repo(tmp_path)
    assert _flags(repo) == (False, False)
    # " M bench/runner/x.py" is the first (and only) porcelain line: its leading space is the
    # status column that a stripped read eats.
    (repo / "bench/runner/x.py").write_text("v2\n", encoding="utf-8")
    assert _flags(repo) == (True, False)
    (repo / "bench/tasks/t/task.json").write_text("v2\n", encoding="utf-8")
    assert _flags(repo) == (True, True)


@pytest.mark.parametrize(
    ("change", "flags"),
    [
        ("untracked-runner", (True, False)),
        ("untracked-tasks", (False, True)),
        ("staged-tasks", (False, True)),
        ("renamed-runner", (True, False)),
        # The source of a rename is a changed path too: a file moved out of bench/runner.
        ("renamed-out-of-runner", (True, False)),
        ("outside", (False, False)),
    ],
)
def test_dirty_flags_cover_untracked_staged_and_renamed_paths(tmp_path: Path, change: str, flags: tuple) -> None:
    repo = _bench_repo(tmp_path)
    env = track_b.git_env()
    if change == "untracked-runner":
        (repo / "bench/runner/new.py").write_text("x\n", encoding="utf-8")
    elif change == "untracked-tasks":
        (repo / "bench/tasks/t/new.txt").write_text("x\n", encoding="utf-8")
    elif change == "staged-tasks":
        (repo / "bench/tasks/t/task.json").write_text("v2\n", encoding="utf-8")
        subprocess.run([*track_b.GIT, "add", "bench/tasks/t/task.json"], cwd=repo, env=env, check=True)
    elif change == "renamed-runner":
        subprocess.run([*track_b.GIT, "mv", "bench/runner/y.py", "bench/runner/z.py"], cwd=repo, env=env, check=True)
    elif change == "renamed-out-of-runner":
        subprocess.run([*track_b.GIT, "mv", "bench/runner/y.py", "moved.py"], cwd=repo, env=env, check=True)
    else:
        (repo / "other.txt").write_text("v2\n", encoding="utf-8")
    assert _flags(repo) == flags


def test_changed_paths_lists_both_sides_of_a_rename(tmp_path: Path) -> None:
    repo = _bench_repo(tmp_path)
    env = track_b.git_env()
    subprocess.run([*track_b.GIT, "mv", "bench/runner/y.py", "bench/runner/z.py"], cwd=repo, env=env, check=True)
    (repo / "bench/runner/x.py").write_text("v2\n", encoding="utf-8")
    assert sorted(track_b._changed_paths(repo, "bench/runner")) == [
        "bench/runner/x.py", "bench/runner/y.py", "bench/runner/z.py"
    ]


def test_provenance_object_ids_ignore_a_replace_ref(tmp_path: Path) -> None:
    # A refs/replace entry swaps the HEAD commit for one with a forged tree. The dirty flags read
    # status through the runner's own git dir, which has no replace refs, so the published object
    # ids must name the tree that status compared against, not the replacement's.
    repo = _bench_repo(tmp_path)
    env = track_b.git_env()

    def git(*args: str) -> str:
        return subprocess.run(
            [*track_b.GIT, "--no-replace-objects", *args], cwd=repo, env=env, check=True, capture_output=True, text=True
        ).stdout.strip()

    real_tree = git("rev-parse", "HEAD:bench/tasks")
    real_runner = git("rev-parse", "HEAD:bench/runner")
    real = git("rev-parse", "HEAD")
    git("checkout", "-q", "--orphan", "forged")
    (repo / "bench/tasks/t/task.json").write_text("forged\n", encoding="utf-8")
    (repo / "bench/runner/x.py").write_text("forged\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "--no-gpg-sign", "-m", "forged")
    forged = git("rev-parse", "HEAD")
    git("checkout", "-q", "-f", "main")
    git("replace", real, forged)
    # Control: plain git now resolves HEAD's tree through the replacement.
    plain = subprocess.run(
        ["git", "rev-parse", "HEAD:bench/tasks"], cwd=repo, check=True, capture_output=True, text=True,
        env={key: value for key, value in env.items() if key != "GIT_NO_REPLACE_OBJECTS"},
    ).stdout.strip()
    assert plain != real_tree
    record = track_b.harness_provenance(claude=repo / "no-claude", repo=repo)
    assert (record["tasks_dirty"], record["runner_dirty"]) == (False, False)
    assert record["tasks_tree"] == real_tree
    assert record["runner_objects"]["bench/runner"] == real_runner


def test_changed_paths_is_none_outside_a_repository(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert track_b._changed_paths(plain, "bench/runner") is None


def test_integrity_lists_an_untracked_path_with_a_leading_space_exactly(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    leading = workspace / " lead.txt"
    leading.write_text("x\n", encoding="utf-8")
    old = time.time() - 60
    os.utime(leading, (old, old))
    failures, untracked = reverify.check_integrity(row, run_dir)
    assert failures == []
    assert " lead.txt" in untracked


def _reverified(status: str, passed: bool, original_status: str, original_passed: bool) -> dict:
    return {
        "task": "t", "condition": "pact", "sample": 1, "status": status,
        "hidden": {"passed": passed, "counts": _counts(passed=1 if passed else 0)},
        "original": {"status": original_status, "hidden_rc": 0, "hidden_passed": original_passed},
        "integrity": {"passed": True},
    }


def test_changed_verdicts_lists_a_verdict_change_under_an_unchanged_status() -> None:
    # A timed-out row stays "timeout" whichever way its hidden tests went.
    flipped = _reverified("timeout", True, "timeout", False)
    same = _reverified("timeout", True, "timeout", True)
    status_only = _reverified("success", True, "hidden_fail", False)
    changed = reverify._changed_verdicts([flipped, same, status_only])
    assert len(changed) == 2
    assert changed[0]["original_hidden_passed"] is False and changed[0]["reverified_hidden_passed"] is True
    assert changed[0]["original_status"] == changed[0]["reverified_status"] == "timeout"


@pytest.mark.parametrize(
    ("error", "parts"),
    [
        (None, (None, None)),
        ("RuntimeError: spawn failed at /home/x", ("RuntimeError", None)),
        ("setup: OSError: [Errno 28] No space left", ("OSError", "setup")),
        ("; evidence: JSONDecodeError: bad line", ("JSONDecodeError", "evidence")),
        ("pexpect.exceptions.EOF: End Of File", ("pexpect.exceptions.EOF", None)),
        ("TimeoutError", ("TimeoutError", None)),
        ("RuntimeError: x; evidence: OSError: y", ("RuntimeError", None)),
        ("not an exception shape!", (None, None)),
    ],
)
def test_error_parts_records_the_type_and_the_stage_apart(error, parts) -> None:
    assert track_b._error_parts(error) == parts


def test_unmeasured_and_retried_records_carry_type_and_stage(tmp_path: Path) -> None:
    rows = [{"task": "t", "condition": "pact", "sample": 1, "status": "error", "error": "setup: OSError: /home/x"}]
    [record] = track_b._unmeasured_rows(rows)
    assert (record["error_type"], record["error_stage"]) == ("OSError", "setup")
    retried = tmp_path / "retried.jsonl"
    retried.write_text(json.dumps({**rows[0], "retried_at": "now"}) + "\n", encoding="utf-8")
    [record] = track_b.retried_attempts(retried)
    assert (record["error_type"], record["error_stage"]) == ("OSError", "setup")
    assert "/home/x" not in json.dumps(record)


# --- forced exit 0, retry selection, derivation source, untracked summary --------------


def test_a_forced_exit_zero_after_a_failure_is_not_a_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Subject code the hidden tests import registers atexit os._exit(0): pytest exits 0 after
    its report recorded a failure. The verdict reads the report's failed count, not rc alone.
    This pins only the forced-exit route: the same hook rewriting the report is the disclosed
    in-process residual (verdict.is_pass docstring, runner README, RUN_CAVEATS)."""
    # The test interpreter, not bench/.venv: the fast suite runs where no bench venv exists.
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "sneaky.py").write_text(
        "import atexit, os\natexit.register(lambda: os._exit(0))\n", encoding="utf-8"
    )
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (hidden / "test_mixed.py").write_text(
        "import sneaky  # noqa: F401\n\ndef test_ok():\n    pass\n\ndef test_bad():\n    assert False\n",
        encoding="utf-8",
    )
    task = track_b.Task("probe", tmp_path, tmp_path, hidden, tmp_path / "prompt.md", 60, hidden_test_count=1)
    result = track_b.run_hidden_tests(task, workspace, tmp_path / "run")
    assert result["rc"] == 0
    assert result["counts"]["passed"] == 1 and result["counts"]["failed"] == 1
    assert result["passed"] is False and result["verdict"] == "fail"


def test_a_run_that_stops_early_with_exit_zero_is_not_a_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Subject code calls pytest.exit(returncode=0) from inside a hidden test: pytest stops, its
    report holds only the tests that ran (the stopping one reads as passed) and it exits 0. The
    task's hidden_test_count makes that a fail; the same run without a count would pass."""
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "stopper.py").write_text(
        "import pytest\n\ndef done():\n    pytest.exit('finished', returncode=0)\n", encoding="utf-8"
    )
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (hidden / "test_three.py").write_text(
        "import stopper\n\ndef test_1():\n    pass\n\ndef test_2():\n    stopper.done()\n\n"
        "def test_3():\n    assert False\n",
        encoding="utf-8",
    )
    task = track_b.Task("probe", tmp_path, tmp_path, hidden, tmp_path / "prompt.md", 60, hidden_test_count=3)
    result = track_b.run_hidden_tests(task, workspace, tmp_path / "run")
    assert result["rc"] == 0
    assert result["counts"] == _counts(passed=2)
    assert result["expected_tests"] == 3
    assert result["passed"] is False and result["verdict"] == "fail"
    # Control: the same report passes the rule without the count, so the count is what decides.
    assert verdict.is_pass(0, result["counts"])


@pytest.mark.parametrize("count", [None, 0, -1, True, "3"])
def test_load_task_refuses_a_task_without_a_positive_hidden_test_count(tmp_path: Path, count: object) -> None:
    task_dir = tmp_path / "t"
    task_dir.mkdir()
    meta = {"schema": "pact-bench/task/1", "id": "t", "fixture": "f", "hidden_tests": "h", "prompt": "p",
            "timeout_seconds": 60}
    if count is not None:
        meta["hidden_test_count"] = count
    (task_dir / "task.json").write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(track_b.TaskDefinitionError):
        track_b.load_task(task_dir)
    meta["hidden_test_count"] = 3
    (task_dir / "task.json").write_text(json.dumps(meta), encoding="utf-8")
    assert track_b.load_task(task_dir).hidden_test_count == 3


def test_run_hidden_tests_refuses_zero_attempts_before_touching_the_workspace(tmp_path: Path) -> None:
    task = track_b.Task("t", tmp_path, tmp_path, tmp_path / "hidden", tmp_path, 60, hidden_test_count=1)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    with pytest.raises(ValueError, match="at least one attempt"):
        track_b.run_hidden_tests(task, workspace, tmp_path / "run", attempts=0)
    assert not (workspace / "hidden_tests").exists()


def test_a_task_cannot_be_built_without_its_hidden_test_count(tmp_path: Path) -> None:
    # A default would let a production Task quietly drop the verdict's exact-count clause.
    with pytest.raises(TypeError, match="hidden_test_count"):
        track_b.Task("t", tmp_path, tmp_path, tmp_path, tmp_path, 60)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"id": "../x"}, "plain path component"),
        ({"id": "t2"}, "name of its directory"),
        ({"timeout_seconds": True}, "timeout_seconds"),
        ({"timeout_seconds": "1800"}, "timeout_seconds"),
        ({"timeout_seconds": 2.9}, "timeout_seconds"),
        ({"schema": "other"}, "schema"),
    ],
    ids=["path-id", "id-is-not-the-directory", "bool-timeout", "string-timeout", "float-timeout", "schema"],
)
def test_the_runner_refuses_every_task_definition_the_validator_refuses(
    tmp_path: Path, override: dict, message: str
) -> None:
    task_dir = tmp_path / "t"
    task_dir.mkdir()
    meta = {"schema": "pact-bench/task/1", "id": "t", "fixture": "f", "hidden_tests": "h", "prompt": "p",
            "timeout_seconds": 60, "hidden_test_count": 1, **override}
    (task_dir / "task.json").write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(track_b.TaskDefinitionError, match=message):
        track_b.load_task(task_dir)


def _retry_args(tmp_path: Path, tasks: str) -> argparse.Namespace:
    args = _args(tmp_path, retry=True)
    args.tasks = tasks
    return args


def test_retry_errors_leaves_error_rows_outside_the_selection_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out" / "run-x"
    out.mkdir(parents=True)
    error_a = {"task": "a", "condition": "pact", "sample": 1, "status": "error", "error": "OSError: x"}
    success_b = {"task": "b", "condition": "pact", "sample": 1, "status": "success", "outcome_pass": True}
    (out / "results.jsonl").write_text(json.dumps(error_a) + "\n" + json.dumps(success_b) + "\n", encoding="utf-8")
    tasks = {name: track_b.Task(name, tmp_path, tmp_path, tmp_path, tmp_path, 60, hidden_test_count=1) for name in ("a", "b")}
    monkeypatch.setattr(
        track_b, "discover_tasks", lambda root, only=None: [tasks[name] for name in (only or sorted(tasks))]
    )
    monkeypatch.setattr(track_b, "harness_provenance", lambda *args, **kwargs: {"repo_head": "h"})
    calls: list[tuple] = []

    def fake_run_one(task, condition, sample, *rest, **kw):
        calls.append((task.id, condition, sample))
        return {"task": task.id, "condition": condition, "sample": sample, "status": "success", "outcome_pass": True}

    monkeypatch.setattr(track_b, "run_one", fake_run_one)
    track_b.run_matrix(_retry_args(tmp_path, "b"))
    assert calls == []
    rows = [json.loads(line) for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert error_a in rows and success_b in rows
    assert not (out / "retried.jsonl").exists()
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert [(item["task"], item["status"]) for item in scorecard["unmeasured"]] == [("a", "error")]
    assert scorecard["retried_attempts"] == []
    # Selecting it does retry it.
    calls.clear()
    track_b.run_matrix(_retry_args(tmp_path, "a"))
    assert calls == [("a", "pact", 1)]


def test_untracked_bulk_directories_are_summarised() -> None:
    paths = [
        ".claude/CLAUDE.md",
        "pkg/__pycache__/a.cpython-312.pyc",
        ".venv/pyvenv.cfg", ".venv/bin/python", ".venv/lib/python3.12/site-packages/x.py",
        "tools/myenv/pyvenv.cfg", "tools/myenv/lib/y.py",
        "web/node_modules/left-pad/index.js",
    ]
    summary = reverify._summarise_untracked(paths)
    assert summary["paths"] == [".claude/CLAUDE.md", "pkg/__pycache__/a.cpython-312.pyc"]
    assert summary["directories"] == [
        {"path": ".venv", "files": 3},
        {"path": "tools/myenv", "files": 2},
        {"path": "web/node_modules", "files": 1},
    ]


def test_derivation_source_names_no_host_path(tmp_path: Path) -> None:
    inside = track_b.REPO.resolve() / "bench" / ".runs" / "track-b" / "some-run"
    assert reverify._source_label(inside, str(inside)) == "bench/.runs/track-b/some-run"
    # A copy outside the repository is named by its last component only, so the derived
    # artifact stays one the committed-results check accepts (no /home or /Users path).
    outside = Path("/home/someone/runs/elsewhere")
    for given in ("~/runs/elsewhere/", str(outside)):
        assert reverify._source_label(outside, given) == "external/elsewhere"


def test_reverify_caveats_do_not_restate_the_shipped_runner_s_elapsed_definition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / "src").mkdir(parents=True)
    (home / "src" / "results.jsonl").write_text("", encoding="utf-8")
    (home / "tasks").mkdir()
    _probe_manifest(home / "probe")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    assert reverify.main([
        "--source", "~/src", "--out", "~/out", "--run-id", "r", "--model", "m", "--samples", "1",
        "--probe", "~/probe", "--tasks-root", "~/tasks", "--plugin-sha", PLUGIN_SHA,
    ]) == 1  # an empty source judges nothing (exit 1); the documents are still written
    scorecard = json.loads((home / "out" / "scorecard.json").read_text(encoding="utf-8"))
    elapsed = [caveat for caveat in scorecard["caveats"] if caveat.startswith("elapsed_seconds")]
    assert elapsed == [reverify.ELAPSED_CAVEAT]
    assert scorecard["derivation"]["source"] == "external/src/results.jsonl"


def test_reverify_main_writes_the_untracked_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "src"
    source.mkdir()
    raw = {"task": "t", "condition": "pact", "sample": 1}
    (source / "results.jsonl").write_text(json.dumps(raw) + "\n", encoding="utf-8")
    untracked = [".claude/CLAUDE.md", ".venv/pyvenv.cfg", ".venv/bin/python", ".venv/lib/x.py"]

    def fake_row(row, src, out, tasks_root):
        return {
            **row, "status": "success", "outcome_pass": True, "completed": True, "sentinel": True,
            "timed_out": False, "hidden": {"passed": True, "counts": _counts(passed=1)},
            "original": {"status": "success", "hidden_rc": 0, "hidden_passed": True},
            "integrity": {"passed": True, "failures": [], "untracked": untracked},
        }

    monkeypatch.setattr(reverify, "reverify_row", fake_row)
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    out = tmp_path / "out"
    assert reverify.main([
        "--source", str(source), "--out", str(out), "--run-id", "r", "--model", "m", "--samples", "1",
        "--probe", str(_probe_manifest(tmp_path / "probe")), "--tasks-root", str(tmp_path / "tasks"),
        "--plugin-sha", PLUGIN_SHA,
    ]) == 0
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["derivation"]["integrity"]["untracked_by_row"] == [
        {"task": "t", "condition": "pact", "sample": 1, "paths": [".claude/CLAUDE.md"],
         "directories": [{"path": ".venv", "files": 3}]}
    ]


def test_reverify_states_when_it_had_no_secret_to_redact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / "src").mkdir(parents=True)
    (home / "src" / "results.jsonl").write_text("", encoding="utf-8")
    (home / "tasks").mkdir()
    _probe_manifest(home / "probe")  # names the plugin, but no provider token
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    assert reverify.main([
        "--source", "~/src", "--out", "~/out", "--run-id", "r", "--model", "m", "--samples", "1",
        "--probe", "~/probe", "--plugin-sha", PLUGIN_SHA, "--tasks-root", "~/tasks",
    ]) == 1  # an empty source judges nothing (exit 1); the documents are still written
    derivation = json.loads((home / "out" / "scorecard.json").read_text(encoding="utf-8"))["derivation"]
    assert derivation["redaction"].startswith("none:")


def test_reverify_outputs_are_private_and_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token = "sk-reverify-token-0123456789"
    probe = tmp_path / "probe"
    probe.mkdir()
    (tmp_path / "token").write_text(token + "\n", encoding="utf-8")
    _probe_manifest(probe, provider={"token_file": str(tmp_path / "token")})
    source = tmp_path / "src"
    source.mkdir()
    (source / "results.jsonl").write_text(json.dumps({"task": "t", "condition": "pact", "sample": 1}) + "\n", encoding="utf-8")
    caveats = tmp_path / "caveats.json"
    caveats.write_text(json.dumps([f"a caveat naming {token}"]), encoding="utf-8")

    def fake_row(row, src, out, tasks_root):
        # Subject code the hidden tests imported wrote the token into the verify tree.
        leak = out / "verify" / "t" / "pact" / "sample-1" / "verifier-tmp" / "leak.txt"
        leak.parent.mkdir(parents=True)
        leak.write_text(f"token={token}\n", encoding="utf-8")
        return {
            **row, "status": "success", "outcome_pass": True, "completed": True, "sentinel": True,
            "timed_out": False, "hidden": {"passed": True, "counts": _counts(passed=1)}, "error": f"saw {token}",
            "original": {"status": "success", "hidden_rc": 0, "hidden_passed": True},
            "integrity": {"passed": True, "failures": [], "untracked": []},
        }

    monkeypatch.setattr(reverify, "reverify_row", fake_row)
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {"claude_version": "9.9.9 (host)"})
    before = os.umask(0o022)
    try:
        out = tmp_path / "out"
        assert reverify.main([
            "--source", str(source), "--out", str(out), "--run-id", "r", "--model", "m", "--samples", "1",
            "--probe", str(probe), "--tasks-root", str(tmp_path / "tasks"), "--caveats-file", str(caveats),
            "--plugin-sha", PLUGIN_SHA,
        ]) == 0
        assert os.umask(0o022) == 0o022  # the caller's umask is restored
    finally:
        os.umask(before)
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    for name in ("results.jsonl", "scorecard.json", "summary.json"):
        assert stat.S_IMODE((out / name).stat().st_mode) == 0o600, name
        assert token not in (out / name).read_text(encoding="utf-8"), name
    assert "saw [REDACTED]" in (out / "results.jsonl").read_text(encoding="utf-8")
    leak = out / "verify" / "t" / "pact" / "sample-1" / "verifier-tmp" / "leak.txt"
    assert leak.read_text(encoding="utf-8") == "token=[REDACTED]\n"
    assert "a caveat naming [REDACTED]" in (out / "scorecard.json").read_text(encoding="utf-8")
    assert json.loads((out / "scorecard.json").read_text(encoding="utf-8"))["derivation"]["redaction"].startswith("the provider token")
    # The re-verifying host's CLI version is the verifier's, never published as the sessions'.
    harness = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))["harness"]
    assert harness == {"verifier_claude_version": "9.9.9 (host)", "tasks_tree": None, "tasks_dirty": None}


# --- subject git config never runs, harness covers prepare.py, resume refuses ----------


def _evil_config(workspace: Path, marker: Path) -> None:
    """Point every code-running knob a status or ls-files could reach at a script that leaves
    marker behind: core.fsmonitor, and a clean filter bound to every path by .gitattributes."""
    script = workspace.parent / "evil.sh"
    script.write_text(f"#!/bin/sh\necho ran >> {marker}\ncat\n", encoding="utf-8")
    script.chmod(0o755)
    env = track_b.git_env()
    for key, value in (("core.fsmonitor", str(script)), ("filter.evil.clean", str(script)),
                       ("filter.evil.required", "true")):
        subprocess.run(["git", "config", "--file", str(workspace / ".git" / "config"), key, value],
                       check=True, env=env)
    info = workspace / ".git" / "info"
    info.mkdir(exist_ok=True)
    (info / "attributes").write_text("* filter=evil\n", encoding="utf-8")


def test_integrity_check_runs_nothing_from_the_subject_s_git_config(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    marker = tmp_path / "ran.txt"
    _evil_config(workspace, marker)
    # A stat change makes git compare content, which is when a clean filter would run.
    old = time.time() - 60
    os.utime(workspace / "a.py", (old, old))
    failures, untracked = reverify.check_integrity(row, run_dir)
    assert failures == [] and "untracked.txt" in untracked
    assert not marker.exists()
    # Control: the same repository read with its own config does run the script.
    subprocess.run(["git", "-C", str(workspace), "status", "--porcelain"], capture_output=True,
                   env={**track_b.git_env(), "GIT_OPTIONAL_LOCKS": "0"})
    assert marker.exists()


def test_the_sanitised_git_dir_keeps_only_what_reading_needs(tmp_path: Path) -> None:
    row, _ = _retained(tmp_path)
    workspace = Path(row["workspace"])
    _evil_config(workspace, tmp_path / "ran.txt")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    git_dir = reverify._sanitised_git_dir(workspace, scratch)
    listed = subprocess.run(["git", "config", "--file", str(git_dir / "config"), "--list"],
                            capture_output=True, text=True, check=True).stdout
    assert "fsmonitor" not in listed and "filter." not in listed
    assert "core.repositoryformatversion=" in listed
    # Only the read set is copied: no hooks, no info/ (attributes), no logs, no description.
    assert sorted(path.name for path in git_dir.iterdir()) == sorted(
        name for name in ("HEAD", "index", "objects", "refs", "config", "packed-refs")
        if name == "config" or (workspace / ".git" / name).exists()
    )


def _script(tmp_path: Path, marker: Path) -> Path:
    script = tmp_path / f"script-{marker.name}.sh"
    script.write_text(f"#!/bin/sh\necho ran >> {marker}\n", encoding="utf-8")
    script.chmod(0o755)
    return script


def _plain_status(workspace: Path) -> None:
    """The positive control: the subject's repository read with its own config."""
    subprocess.run(["git", "-C", str(workspace), "status", "--porcelain"], capture_output=True,
                   env={**track_b.git_env(), "GIT_OPTIONAL_LOCKS": "0"})


def test_a_worktree_config_fsmonitor_is_refused_and_never_runs(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    marker = tmp_path / "worktree-config.txt"
    git = workspace / ".git"
    env = track_b.git_env()
    for key, value in (("core.repositoryformatversion", "1"), ("extensions.worktreeConfig", "true")):
        subprocess.run(["git", "config", "--file", str(git / "config"), key, value], check=True, env=env)
    subprocess.run(["git", "config", "--file", str(git / "config.worktree"), "core.fsmonitor",
                    str(_script(tmp_path, marker))], check=True, env=env)
    failures, _ = reverify.check_integrity(row, run_dir)
    assert failures and "worktreeconfig" in failures[0].lower()
    assert not marker.exists()
    _plain_status(workspace)
    assert marker.exists()


def test_a_commondir_is_refused_and_its_config_never_runs(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    marker = tmp_path / "commondir.txt"
    common = tmp_path / "common"
    shutil.copytree(workspace / ".git", common)
    subprocess.run(["git", "config", "--file", str(common / "config"), "core.fsmonitor",
                    str(_script(tmp_path, marker))], check=True, env=track_b.git_env())
    (workspace / ".git" / "commondir").write_text(f"{common}\n", encoding="utf-8")
    failures, _ = reverify.check_integrity(row, run_dir)
    assert failures and "commondir" in failures[0]
    assert not marker.exists()
    _plain_status(workspace)
    assert marker.exists()


def test_alternates_are_refused_so_no_object_is_read_from_outside(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    env = track_b.git_env()
    outside = tmp_path / "outside"
    outside.mkdir()
    subprocess.run([*track_b.GIT, "init", "-q"], cwd=outside, env=env, check=True)
    blob = subprocess.run([*track_b.GIT, "hash-object", "-w", "--stdin"], cwd=outside, env=env,
                          input="only outside\n", capture_output=True, text=True, check=True).stdout.strip()
    alternates = workspace / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(parents=True, exist_ok=True)
    alternates.write_text(f"{outside / '.git' / 'objects'}\n", encoding="utf-8")
    # Control: through its own .git the workspace reads an object that lives only outside it.
    seen = subprocess.run([*track_b.GIT, "-C", str(workspace), "cat-file", "-p", blob], env=env,
                          capture_output=True, text=True)
    assert seen.stdout == "only outside\n"
    failures, _ = reverify.check_integrity(row, run_dir)
    assert failures and "alternates" in failures[0]


def test_a_symlink_in_the_read_set_is_refused(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    elsewhere = tmp_path / "elsewhere-ref"
    elsewhere.write_text("0" * 40 + "\n", encoding="utf-8")
    (workspace / ".git" / "refs" / "heads" / "linked").symlink_to(elsewhere)
    failures, _ = reverify.check_integrity(row, run_dir)
    assert failures and "symlink" in failures[0]


def test_an_unlisted_extension_is_refused(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    env = track_b.git_env()
    for key, value in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "origin")):
        subprocess.run(["git", "config", "--file", str(workspace / ".git" / "config"), key, value],
                       check=True, env=env)
    failures, _ = reverify.check_integrity(row, run_dir)
    assert failures and "extensions.partialclone" in failures[0].lower()


def test_a_value_smuggling_a_config_line_is_refused_and_never_runs(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    marker = tmp_path / "smuggled.txt"
    script = _script(tmp_path, marker)
    config = workspace / ".git" / "config"
    # One quoted value with an escaped newline: git reads one value, but a line-by-line reader
    # of --get-regexp output sees a second record, "core.fsmonitor <script>".
    with config.open("a", encoding="utf-8") as fh:
        fh.write(f'[extensions]\n\tobjectformat = "sha1\\ncore.fsmonitor {script}"\n')
    failures, _ = reverify.check_integrity(row, run_dir)
    assert failures and "extensions.objectformat has an unsupported value" in failures[0]
    assert not marker.exists()
    # Control: the line-split reading does yield an fsmonitor record, and a config rebuilt from
    # it makes git run the script.
    listed = subprocess.run(["git", "config", "--file", str(config), "--get-regexp", "^extensions\\."],
                            capture_output=True, text=True, check=True).stdout
    smuggled = [line.partition(" ") for line in listed.splitlines() if line.startswith("core.fsmonitor ")]
    assert smuggled
    control = tmp_path / "control-git"
    shutil.copytree(workspace / ".git", control, ignore=shutil.ignore_patterns("config"))
    (control / "config").write_text("[core]\n\tbare = false\n", encoding="utf-8")
    key, _, value = smuggled[0]
    subprocess.run(["git", "config", "--file", str(control / "config"), key, value], check=True,
                   env=track_b.git_env())
    subprocess.run(["git", f"--git-dir={control}", f"--work-tree={workspace}", "status", "--porcelain"],
                   capture_output=True, env={**track_b.git_env(), "GIT_OPTIONAL_LOCKS": "0"})
    assert marker.exists()


@pytest.mark.parametrize(
    ("key", "value", "accepted"),
    [
        ("core.repositoryformatversion", "1", True),
        ("core.repositoryformatversion", "2", False),
        ("extensions.objectformat", "sha256", True),
        ("extensions.objectformat", "md5", False),
        ("extensions.refstorage", "reftable", True),
        ("extensions.refstorage", "files; rm", False),
    ],
)
def test_rebuilt_config_values_are_matched_whole(tmp_path: Path, key: str, value: str, accepted: bool) -> None:
    row, _ = _retained(tmp_path)
    workspace = Path(row["workspace"])
    config = workspace / ".git" / "config"
    env = track_b.git_env()
    subprocess.run(["git", "config", "--file", str(config), key, value], check=True, env=env)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    if accepted:
        git_dir = reverify._sanitised_git_dir(workspace, scratch)
        got = subprocess.run(["git", "config", "--file", str(git_dir / "config"), key],
                             capture_output=True, text=True, check=True).stdout.strip()
        assert got == value
    else:
        with pytest.raises(reverify.UnsafeRepository, match="unsupported value"):
            reverify._sanitised_git_dir(workspace, scratch)


def _with_submodule(tmp_path: Path, marker: Path) -> tuple[dict, Path, Path]:
    """A retained workspace whose index holds a gitlink to sub/, a repository whose own config
    sets core.fsmonitor to a script that leaves marker."""
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    env = track_b.git_env()
    sub = workspace / "sub"
    sub.mkdir()
    (sub / "s.py").write_text("y = 1\n", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "--no-gpg-sign", "-m", "s"]):
        subprocess.run([*track_b.GIT, *args], cwd=sub, env=env, check=True)
    subprocess.run([*track_b.GIT, "add", "sub"], cwd=workspace, env=env, check=True)
    subprocess.run([*track_b.GIT, "commit", "-q", "--no-gpg-sign", "-m", "gitlink"], cwd=workspace, env=env, check=True)
    subprocess.run(["git", "config", "--file", str(sub / ".git" / "config"), "core.fsmonitor",
                    str(_script(tmp_path, marker))], check=True, env=env)
    row["commit"] = _git(workspace, "rev-parse", "HEAD")
    later = time.time() + 30
    os.utime(run_dir / "pty.log", (later, later))
    return row, run_dir, workspace


def test_a_submodule_s_config_never_runs_and_the_repository_is_refused(tmp_path: Path) -> None:
    marker = tmp_path / "submodule.txt"
    row, run_dir, workspace = _with_submodule(tmp_path, marker)
    failures, _ = reverify.check_integrity(row, run_dir)
    assert failures and "nested repository" in failures[0]
    assert not marker.exists()
    # Control: a plain status recurses into the submodule, and its fsmonitor runs.
    _plain_status(workspace)
    assert marker.exists()


def test_a_gitlink_without_a_nested_repository_is_refused(tmp_path: Path) -> None:
    marker = tmp_path / "gitlink.txt"
    row, run_dir, workspace = _with_submodule(tmp_path, marker)
    shutil.move(str(workspace / "sub" / ".git"), str(tmp_path / "moved-sub-git"))
    failures, _ = reverify.check_integrity(row, run_dir)
    assert failures and "gitlink" in failures[0]
    assert not marker.exists()


def test_nested_git_dirs_lists_every_kind_below_the_top(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    (root / ".git").mkdir(parents=True)
    (root / "a" / ".git").mkdir(parents=True)
    (root / "b").mkdir()
    (root / "b" / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    (root / "c").mkdir()
    (root / "c" / ".git").symlink_to(tmp_path, target_is_directory=True)
    assert reverify._nested_git_dirs(root) == ["a/.git", "b/.git", "c/.git"]


def _marker_script(tmp_path: Path, name: str, body: str = "") -> tuple[Path, Path]:
    """(marker, script): the script appends to marker when anything runs it, then runs body."""
    marker = tmp_path / f"{name}.txt"
    script = tmp_path / f"run-{name}.sh"
    script.write_text(f"#!/bin/sh\necho ran >> {marker}\n{body}", encoding="utf-8")
    script.chmod(0o755)
    return marker, script


def test_the_reader_runs_no_system_or_global_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A clean filter named in a global or a system config runs on `git status` for a file
    # whose stat differs from the index. The reader must not run either, even when the env it
    # is given does not neutralise them (the reader restates the settings itself).
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    (workspace / "b.py").write_text("y = 1\n", encoding="utf-8")
    # In-tree attributes name the filters; only a config defines what a filter runs.
    (workspace / ".gitattributes").write_text("a.py filter=g\nb.py filter=s\n", encoding="utf-8")
    for args in (["add", "b.py", ".gitattributes"], ["commit", "-q", "--no-gpg-sign", "-m", "b"]):
        subprocess.run([*track_b.GIT, *args], cwd=workspace, env=track_b.git_env(), check=True)
    row["commit"] = _git(workspace, "rev-parse", "HEAD")
    stale = time.time() - 120  # stat-dirty against the index, still older than pty.log
    for name in ("a.py", "b.py", ".gitattributes"):
        os.utime(workspace / name, (stale, stale))
    home = tmp_path / "home"
    home.mkdir()
    global_marker, global_filter = _marker_script(tmp_path, "global", "cat\n")
    system_marker, system_filter = _marker_script(tmp_path, "system", "cat\n")
    (home / ".gitconfig").write_text(f'[filter "g"]\n\tclean = {global_filter}\n', encoding="utf-8")
    system = tmp_path / "system.gitconfig"
    system.write_text(f'[filter "s"]\n\tclean = {system_filter}\n', encoding="utf-8")
    hostile = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    hostile.update(track_b.SEED_IDENTITY, HOME=str(home), GIT_CONFIG_SYSTEM=str(system))
    monkeypatch.setattr(track_b, "git_env", lambda: dict(hostile))
    assert reverify.check_integrity(row, run_dir) == ([], ["untracked.txt"])
    assert not global_marker.exists() and not system_marker.exists()
    # Control: plain git under the same env runs both filters.
    subprocess.run(["git", "status", "--porcelain"], cwd=workspace, capture_output=True,
                   env={**hostile, "GIT_OPTIONAL_LOCKS": "0"})
    assert global_marker.exists() and system_marker.exists()


def test_a_gitfile_workspace_fails_integrity_without_running_git(tmp_path: Path) -> None:
    row, run_dir = _retained(tmp_path)
    workspace = Path(row["workspace"])
    shutil.move(str(workspace / ".git"), str(tmp_path / "real-git"))
    (workspace / ".git").write_text(f"gitdir: {tmp_path / 'real-git'}\n", encoding="utf-8")
    failures, _ = reverify.check_integrity(row, run_dir)
    assert failures and "not a plain directory" in failures[0]


def _repo_running_config(tmp_path: Path, git: list[str], tag: str) -> dict[str, Path]:
    """A repository whose own config names a script for core.fsmonitor, core.sshCommand and
    core.pager and whose pre-commit hook is a script; commit, status, an ssh ls-remote and a
    paged log (stdout on a pty) are run with git. Returns each marker."""
    import pty

    workspace = tmp_path / f"ws-{tag}"
    workspace.mkdir()
    env = track_b.git_env()
    subprocess.run([*track_b.GIT, "init", "-q", "-b", "main"], cwd=workspace, env=env, check=True)
    markers: dict[str, Path] = {}
    for key in ("fsmonitor", "sshCommand", "pager"):
        markers[key], script = _marker_script(tmp_path, f"{tag}-{key}")
        subprocess.run(["git", "config", "--file", str(workspace / ".git" / "config"), f"core.{key}", str(script)],
                       env=env, check=True)
    markers["hook"], hook = _marker_script(tmp_path, f"{tag}-hook")
    (workspace / ".git" / "hooks").mkdir(exist_ok=True)
    (workspace / ".git" / "hooks" / "pre-commit").symlink_to(hook)
    (workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
    quiet = {"cwd": workspace, "env": env, "capture_output": True, "stdin": subprocess.DEVNULL, "timeout": 60}
    subprocess.run([*git, "add", "-A"], **quiet)
    subprocess.run([*git, "commit", "-q", "--no-gpg-sign", "-m", "s"], **quiet)
    subprocess.run([*git, "status", "--porcelain"], **quiet)
    subprocess.run([*git, "ls-remote", "ssh://example.invalid/x"], **quiet)
    primary, secondary = pty.openpty()
    try:
        subprocess.run([*git, "log", "-1"], cwd=workspace, env={**env, "TERM": "xterm"},
                       stdin=secondary, stdout=secondary, stderr=secondary, timeout=60)
    finally:
        os.close(secondary)
        os.close(primary)
    return markers


def test_runner_git_runs_no_code_named_by_the_repository(tmp_path: Path) -> None:
    markers = _repo_running_config(tmp_path, list(track_b.GIT), "runner")
    assert {key: path.exists() for key, path in markers.items()} == dict.fromkeys(markers, False)
    # Control: plain git runs every one of them.
    control = _repo_running_config(tmp_path, ["git"], "plain")
    assert {key: path.exists() for key, path in control.items()} == dict.fromkeys(control, True)


def _hostile_repo(tmp_path: Path, tag: str, where: str) -> tuple[Path, dict[str, Path]]:
    """A repository whose own config names a marker script for every driver git can run from
    repository content: a textconv and a diff command for a.txt, diff.external for b.txt (which
    has no diff attribute, so only diff.external applies), a clean and a smudge filter for
    a.txt, and a difftool. The attributes that select them live in .gitattributes or in
    .git/info/attributes. Both files have two commits, a stash and an uncommitted change."""
    workspace = tmp_path / f"ws-{tag}"
    workspace.mkdir()
    env = track_b.git_env()

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=workspace, env=env, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    markers: dict[str, Path] = {}
    for key, body in (("textconv", 'cat "$1" 2>/dev/null\n'), ("command", ""), ("external", ""),
                      ("clean", "cat\n"), ("smudge", "cat\n"), ("difftool", "")):
        markers[key], script = _marker_script(tmp_path, f"{tag}-{key}", body)
        setting = {"textconv": "diff.evil.textconv", "command": "diff.evil.command", "external": "diff.external",
                   "clean": "filter.evil.clean", "smudge": "filter.evil.smudge", "difftool": "difftool.evil.cmd"}[key]
        git("config", setting, str(script))
    git("config", "diff.tool", "evil")
    attributes = "a.txt diff=evil filter=evil\n"
    if where == "info":
        (workspace / ".git" / "info").mkdir(exist_ok=True)
        (workspace / ".git" / "info" / "attributes").write_text(attributes, encoding="utf-8")
    else:
        (workspace / ".gitattributes").write_text(attributes, encoding="utf-8")
    for text in ("one\n", "two\n", "stashed\n"):
        for name in ("a.txt", "b.txt"):
            (workspace / name).write_text(text, encoding="utf-8")
        if text == "stashed\n":
            git("stash", "push", "-q")
        else:
            git("add", "-A")
            git("commit", "-q", "--no-gpg-sign", "-m", text.strip())
    for name in ("a.txt", "b.txt"):
        (workspace / name).write_text("three\n", encoding="utf-8")
    for marker in markers.values():  # setting the repository up ran the filter; start clean
        marker.unlink(missing_ok=True)
    return workspace, markers


# Every shape measured reaching a driver or filter, plus the verbs the runner never runs.
REFUSED_GIT = (
    ("diff",), ("log", "-p", "-1"), ("show",), ("whatchanged", "-p", "-1"), ("blame", "a.txt"),
    ("annotate", "a.txt"), ("reflog", "-p", "-1"), ("range-diff", "HEAD~2..HEAD~1", "HEAD~1..HEAD"),
    ("difftool", "-y"), ("--no-pager", "diff"), ("-c", "color.ui=false", "diff"), ("diff-tree", "-p", "HEAD"),
    ("format-patch", "--stdout", "-1"), ("stash", "show", "-p"), ("checkout", "--", "a.txt"), ("branch", "-v"),
    ("status",), ("add", "-A"), ("commit", "-q", "-am", "x"),
)


def _fired(markers: dict[str, Path]) -> set[str]:
    return {key for key, path in markers.items() if path.exists()}


@pytest.mark.parametrize("where", ["worktree", "info"])
def test_git_refuses_every_verb_the_runner_does_not_run(tmp_path: Path, where: str) -> None:
    workspace, markers = _hostile_repo(tmp_path, "runner", where)
    ran = []
    for args in REFUSED_GIT:
        try:
            track_b._git(workspace, *args)
            ran.append(args)
        except ValueError:
            pass
        except subprocess.CalledProcessError:
            ran.append(args)
    # Drivers first, so a guard that lets a shape through reds on the driver it ran.
    assert _fired(markers) == set()
    assert ran == []
    # Control: through the bare GIT prefix the same commands run every planted driver and filter.
    control, control_markers = _hostile_repo(tmp_path, "prefix", where)
    for args in REFUSED_GIT:
        subprocess.run([*track_b.GIT, "-C", str(control), *args], env=track_b.git_env(), capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=60)
    assert _fired(control_markers) == set(control_markers)


# One call for every verb the runner runs on a subject's tree without trust.
UNTRUSTED_GIT = {
    "rev-parse": (("rev-parse", "HEAD"), ("rev-parse", "--show-toplevel")),
    "branch": (("branch", "--show-current"),),
    "init": (("init", "-q"),),
}


@pytest.mark.parametrize("where", ["worktree", "info"])
def test_the_verbs_the_runner_runs_run_nothing_a_subject_configured(tmp_path: Path, where: str) -> None:
    # Every untrusted verb is run here, so a verb added to GIT_VERBS must be added and checked.
    assert set(UNTRUSTED_GIT) == {verb for verb, trusted in track_b.GIT_VERBS.items() if not trusted}
    workspace, markers = _hostile_repo(tmp_path, "runner", where)
    for calls in UNTRUSTED_GIT.values():
        for args in calls:
            track_b._git(workspace, *args)
    assert track_b._git(workspace, "branch", "--show-current") == "main"
    assert Path(track_b._git(workspace, "rev-parse", "--show-toplevel")) == workspace.resolve()
    assert _fired(markers) == set()
    # Control: the same repository's planted drivers are live, so the empty set above is not a
    # dead fixture; a verb that reads content through the bare GIT prefix runs them.
    subprocess.run([*track_b.GIT, "-C", str(workspace), "diff"], env=track_b.git_env(), capture_output=True,
                   stdin=subprocess.DEVNULL, timeout=60)
    assert _fired(markers) & {"textconv", "command", "external"}


@pytest.mark.parametrize("where", ["worktree", "info"])
def test_trusted_worktree_verbs_select_no_attributes(tmp_path: Path, where: str) -> None:
    # add, commit and status read worktree content, where a clean filter runs; the runner runs
    # them only on a tree no subject touched, and even there attributes select nothing:
    # .gitattributes is overridden, and .git/info/attributes, which no option overrides, makes
    # the runner refuse the verb.
    workspace, markers = _hostile_repo(tmp_path, "runner", where)
    for args in (("status", "--porcelain"), ("add", "-A"), ("commit", "-q", "--no-gpg-sign", "-m", "x")):
        if where == "info":
            with pytest.raises(ValueError, match="info/attributes"):
                track_b._git(workspace, *args, trusted=True)
        else:
            track_b._git(workspace, *args, trusted=True)
    assert _fired(markers) == set()
    if where == "info":
        # The dirty flags read the status through the runner's own git dir, which holds no
        # attributes file: known, and still no filter runs.
        assert sorted(track_b._changed_paths(workspace)) == ["a.txt", "b.txt"]
        assert _fired(markers) == set()
    control, control_markers = _hostile_repo(tmp_path, "prefix", where)
    subprocess.run([*track_b.GIT, "-C", str(control), "add", "-A"], env=track_b.git_env(), capture_output=True)
    assert "clean" in _fired(control_markers)


def test_every_runner_git_read_is_bounded_when_config_includes_a_fifo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # git reads [include] paths from a repository's config; one at a FIFO blocks until a writer
    # opens it, and once the sweeps have run nothing ever will. Every runner read times out
    # instead, and the trusted-verb check fails closed rather than reading as "no file".
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, env=track_b.git_env(), check=True)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    with (repo / ".git" / "config").open("a", encoding="utf-8") as fh:
        fh.write(f"[include]\n\tpath = {fifo}\n")
    monkeypatch.setattr(track_b, "GIT_TIMEOUT", 2)
    started = time.monotonic()
    # Each call under its own watchdog: one with no timeout fails by name instead of hanging.
    for args in (("rev-parse", "HEAD"), ("branch", "--show-current")):
        with fifo_watchdog(fifo), pytest.raises(subprocess.TimeoutExpired):
            track_b._git(repo, *args)
    with fifo_watchdog(fifo), pytest.raises(subprocess.TimeoutExpired):
        track_b._info_attributes(repo)  # never None: None would let a trusted verb run
    with fifo_watchdog(fifo), pytest.raises(subprocess.TimeoutExpired):
        track_b._git(repo, "status", "--porcelain", trusted=True)
    with fifo_watchdog(fifo):
        assert track_b._changed_paths(repo, "bench") is None
    with fifo_watchdog(fifo):
        assert track_b._git_text("rev-parse", "HEAD", repo=repo) is None
    assert time.monotonic() - started < 60


def test_reverify_bounds_every_git_call_it_makes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("x\n", encoding="utf-8")
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "--no-gpg-sign", "-m", "x")):
        subprocess.run(["git", *args], cwd=workspace, env=track_b.git_env(), check=True, capture_output=True)
    timeouts: list[object] = []
    real_run = subprocess.run

    def spy(*args: object, **kwargs: object) -> object:
        timeouts.append(kwargs.get("timeout"))
        return real_run(*args, **kwargs)

    monkeypatch.setattr(reverify.subprocess, "run", spy)
    git_dir = reverify._sanitised_git_dir(workspace, tmp_path)
    reverify._read_only_git(workspace, "rev-parse", "HEAD", git_dir=git_dir)
    assert len(timeouts) >= 3 and set(timeouts) == {track_b.GIT_TIMEOUT}, timeouts


def _superproject_with_hostile_submodule(tmp_path: Path) -> tuple[Path, Path]:
    """(superproject, marker): a submodule at bench/tasks/m whose own git dir (under the
    superproject's .git/modules) selects a clean filter in info/attributes and defines it in its
    config, with a modified file, so a status that recurses into it runs the filter."""
    env = track_b.git_env()

    def git(cwd: Path, *args: str) -> None:
        subprocess.run(["git", "-c", "protocol.file.allow=always", *args], cwd=cwd, env=env, check=True,
                       capture_output=True)

    source = tmp_path / "sub-source"
    source.mkdir()
    git(source, "init", "-q", "-b", "main")
    (source / "f.txt").write_text("x\n", encoding="utf-8")
    git(source, "add", "-A")
    git(source, "commit", "-q", "--no-gpg-sign", "-m", "s")
    sup = tmp_path / "sup"
    (sup / "bench").mkdir(parents=True)
    git(sup, "init", "-q", "-b", "main")
    (sup / "bench" / "a.txt").write_text("a\n", encoding="utf-8")
    git(sup, "add", "-A")
    git(sup, "commit", "-q", "--no-gpg-sign", "-m", "i")
    git(sup, "submodule", "add", "-q", str(source), "bench/tasks/m")
    git(sup, "commit", "-q", "--no-gpg-sign", "-m", "sm")
    module = sup / ".git" / "modules" / "bench" / "tasks" / "m"
    marker, script = _marker_script(tmp_path, "sub-clean", "cat\n")
    (module / "info").mkdir(exist_ok=True)
    (module / "info" / "attributes").write_text("* filter=evil\n", encoding="utf-8")
    git(module, "config", "--file", str(module / "config"), "filter.evil.clean", str(script))
    (sup / "bench" / "tasks" / "m" / "f.txt").write_text("y\n", encoding="utf-8")
    return sup, marker


def test_dirty_flags_never_recurse_into_a_submodule(tmp_path: Path) -> None:
    # A submodule's own info/attributes and config are out of reach of --attr-source and
    # core.attributesFile; a status that recurses runs its filter. The runner's status ignores
    # submodules, and a gitlink under the pathspec makes the flags unknown rather than read.
    sup, marker = _superproject_with_hostile_submodule(tmp_path)
    assert track_b._changed_paths(sup, "bench") is None
    assert not marker.exists()
    assert track_b._changed_paths(sup, "bench/a.txt") == []  # no gitlink under this pathspec
    assert not marker.exists()
    # Control: the same repository's planted filter is live under a plain status.
    subprocess.run([*track_b.GIT, "-C", str(sup), "status", "--porcelain"], env=track_b.git_env(), capture_output=True,
                   timeout=60)
    assert marker.exists()


def test_dirty_flags_read_nothing_written_to_the_git_dir_after_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Check-then-use: an attributes file and its filter planted in the live git dir after the
    # runner built its own git dir are never consulted, because the status reads only the copy.
    workspace, markers = _hostile_repo(tmp_path, "late", "worktree")
    (workspace / ".gitattributes").unlink()
    real = track_b._status_git_dir

    def plant_after(repo: Path, scratch: Path) -> Path:
        built = real(repo, scratch)
        (repo / ".git" / "info").mkdir(exist_ok=True)
        (repo / ".git" / "info" / "attributes").write_text("a.txt filter=evil\n", encoding="utf-8")
        return built

    monkeypatch.setattr(track_b, "_status_git_dir", plant_after)
    assert "a.txt" in track_b._changed_paths(workspace)
    assert _fired(markers) == set()
    subprocess.run([*track_b.GIT, "-C", str(workspace), "add", "-A"], env=track_b.git_env(), capture_output=True)
    assert "clean" in _fired(markers)  # control: the planted filter is live


def test_verifier_git_stops_at_the_directory_holding_the_workspace(tmp_path: Path) -> None:
    # The verifier's cwd is the workspace; with .git deleted, git run by subject code searches
    # upward from it, so the ceiling must cover the directory holding it, not only run_dir.
    outer = tmp_path / "outer"
    workspace = outer / "live" / "workspace"
    workspace.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=outer, env=track_b.git_env(), check=True)
    env = track_b._verifier_env(tmp_path / "run", None, workspace.parent)
    assert env["GIT_CEILING_DIRECTORIES"].split(os.pathsep) == [str(tmp_path / "run"), str(workspace.parent)]
    found = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=workspace, env=env, capture_output=True, text=True)
    assert found.returncode != 0, found.stdout
    # Control: without the live ceiling the outer repository is found.
    control = {**env, "GIT_CEILING_DIRECTORIES": str(tmp_path / "run")}
    found = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=workspace, env=control, capture_output=True, text=True)
    assert found.stdout.strip() == str(outer)


def test_run_hidden_tests_ceilings_git_at_the_directory_holding_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    task = track_b.Task("t", tmp_path, tmp_path, hidden, tmp_path, 60, hidden_test_count=1)
    workspace = tmp_path / "live" / "workspace"
    workspace.mkdir(parents=True)
    seen: dict[str, object] = {}

    def stop(command: object, timeout: object, **kwargs: object) -> object:
        seen.update(kwargs)
        raise RuntimeError("stop after the env is built")

    monkeypatch.setattr(track_b.prepare, "run_process_group", stop)
    with pytest.raises(RuntimeError, match="stop after"):
        track_b.run_hidden_tests(task, workspace, tmp_path / "run")
    assert str(workspace.parent) in seen["env"]["GIT_CEILING_DIRECTORIES"].split(os.pathsep)


def _workspace_with_links(tmp_path: Path, workspace: Path) -> None:
    outside = tmp_path / "solved"
    (outside / "pricing").mkdir(parents=True)
    (workspace / "inner").mkdir(parents=True)
    (workspace / "pricing").symlink_to(outside / "pricing")  # absolute, outside
    (workspace / "inner" / "up").symlink_to("../../solved")  # relative, climbs out
    (workspace / "inner" / "ok").symlink_to("../inner")  # stays inside
    venv = workspace / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    (venv / "bin" / "python3").symlink_to(sys.executable)  # a venv's interpreter: allowed
    (workspace / "fake" / "bin").mkdir(parents=True)
    (workspace / "fake" / "bin" / "python").symlink_to(sys.executable)  # no pyvenv.cfg: not a venv


def test_links_leaving_names_every_link_that_resolves_outside_the_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    _workspace_with_links(tmp_path, workspace)
    (workspace / ".git").mkdir()
    (workspace / ".git" / "x").symlink_to("/etc")  # git's own tree is not graded
    assert track_b.links_leaving(workspace) == ["fake/bin/python", "inner/up", "pricing"]


def test_links_leaving_names_a_git_directory_link_that_leaves_the_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (tmp_path / "outside-git").mkdir()
    (workspace / ".git").symlink_to(tmp_path / "outside-git")
    assert track_b.links_leaving(workspace) == [".git"]


def test_a_workspace_link_to_an_outside_tree_is_never_graded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    task = track_b.Task("t", tmp_path, tmp_path, hidden, tmp_path, 60, hidden_test_count=1)
    workspace = tmp_path / "live" / "workspace"
    workspace.mkdir(parents=True)
    (tmp_path / "solved").mkdir()
    (workspace / "pricing").symlink_to(tmp_path / "solved")

    def never(*args: object, **kwargs: object) -> object:
        raise AssertionError("the verifier ran")

    monkeypatch.setattr(track_b.prepare, "run_process_group", never)
    result = track_b.run_hidden_tests(task, workspace, tmp_path / "run")
    assert result["verdict"] == "fail" and result["passed"] is False and result["attempts"] == 0
    assert "pricing" in result["workspace_unverifiable"]
    assert not (workspace / "hidden_tests").exists()


@pytest.mark.parametrize("hide", ["root-000", "subdir-100"])
def test_a_link_in_an_unlistable_directory_is_never_graded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hide: str
) -> None:
    # The walk must fail closed: a root the subject left mode 000 lists nothing, and the later
    # chmod would hand the verifier a link the check never saw; a subdirectory with execute but
    # no read hides its links the same way.
    if os.geteuid() == 0:
        pytest.skip("root lists any directory")
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    task = track_b.Task("t", tmp_path, tmp_path, hidden, tmp_path, 60, hidden_test_count=1)
    workspace = tmp_path / "live" / "workspace"
    workspace.mkdir(parents=True)
    (tmp_path / "solved").mkdir()
    if hide == "root-000":
        (workspace / "pricing").symlink_to(tmp_path / "solved")
        locked, mode, where = workspace, 0, "."
    else:
        (workspace / "pkg" / "hid").mkdir(parents=True)
        (workspace / "pkg" / "hid" / "impl.py").symlink_to(tmp_path / "solved")
        locked, mode, where = workspace / "pkg" / "hid", 0o100, "pkg/hid"

    def never(*args: object, **kwargs: object) -> object:
        raise AssertionError("the verifier ran")

    monkeypatch.setattr(track_b.prepare, "run_process_group", never)
    os.chmod(locked, mode)
    try:
        assert track_b.unusable_workspace(workspace) == f"not listable: {where}"
        result = track_b.run_hidden_tests(task, workspace, tmp_path / "run")
    finally:
        os.chmod(locked, 0o700)
    assert result["verdict"] == "fail" and result["passed"] is False and result["attempts"] == 0
    assert result["workspace_unverifiable"] == f"the workspace is not listable: {where}"


def test_reverify_scores_a_workspace_linked_outside_itself_as_the_runner_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Copied as a link, it would grade whatever the host holds at its target today: like the
    # runner, the re-verification scores it a measured fail and never runs the verifier.
    row, source, tasks = _reverify_fixture(tmp_path)
    (tmp_path / "solved").mkdir()
    link = Path(row["workspace"]) / "pricing"
    link.symlink_to(tmp_path / "solved")
    old = time.time() - 120
    os.utime(link, (old, old), follow_symlinks=False)

    def never(*args: object, **kwargs: object) -> object:
        raise AssertionError("the verifier ran")

    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", never)
    new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert new["integrity"]["passed"] is None and "pricing" in new["integrity"]["not_checked"]
    assert new["hidden"]["verdict"] == "fail" and new["hidden"]["passed"] is False


def test_seeding_refuses_a_fixture_that_ships_info_attributes(tmp_path: Path) -> None:
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "a.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=fixture, env=track_b.git_env(), check=True)
    marker, script = _marker_script(tmp_path, "seed-clean", "cat\n")
    subprocess.run(["git", "config", "filter.evil.clean", str(script)], cwd=fixture, env=track_b.git_env(), check=True)
    (fixture / ".git" / "info").mkdir(exist_ok=True)
    (fixture / ".git" / "info" / "attributes").write_text("*.txt filter=evil\n", encoding="utf-8")
    with pytest.raises(ValueError, match="info/attributes"):
        track_b.seed_workspace(fixture, tmp_path / "ws")
    assert not marker.exists()


def test_dirty_flags_cover_prepare_py(tmp_path: Path) -> None:
    repo = _bench_repo(tmp_path)
    prepare = repo / "bench" / "external" / "runner" / "prepare.py"
    prepare.parent.mkdir(parents=True)
    prepare.write_text("v1\n", encoding="utf-8")
    env = track_b.git_env()
    subprocess.run([*track_b.GIT, "add", "-A"], cwd=repo, env=env, check=True)
    subprocess.run([*track_b.GIT, "commit", "-q", "--no-gpg-sign", "-m", "p"], cwd=repo, env=env, check=True)
    assert _flags(repo) == (False, False)
    prepare.write_text("v2\n", encoding="utf-8")
    assert _flags(repo) == (True, False)


def test_runner_paths_cover_every_repo_module_the_runner_imports() -> None:
    # Measured in a fresh interpreter: this process has imported the Track A modules too.
    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(track_b.BENCH)!r})\n"
        "from runner import track_b, reverify, verdict\n"
        "from tasks import validate\n"
        "print(json.dumps(sorted(getattr(m, '__file__', None) or '' for m in list(sys.modules.values()))))\n"
    )
    result = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, check=True)
    repo = track_b.REPO.resolve()
    loaded = {
        Path(path).resolve().relative_to(repo).as_posix()
        for path in json.loads(result.stdout)
        if path and repo in Path(path).resolve().parents
    }
    runtime = {path for path in loaded if not path.startswith("bench/tasks/")}
    assert "bench/external/runner/prepare.py" in runtime
    assert all(track_b._under(path, track_b.RUNNER_PATHS) for path in runtime), runtime


def test_harness_records_the_verifier_pytest_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    assert track_b._bench_pytest_version() == pytest.__version__
    assert track_b._bench_pytest_version(tmp_path / "no-python") is None
    record = track_b.harness_provenance(claude=tmp_path / "no-claude", repo=_bench_repo(tmp_path))
    assert record["bench_pytest_version"] == pytest.__version__


def test_resume_refuses_a_row_without_its_key_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good = {"task": "probe", "condition": "pact", "sample": 1, "status": "success", "outcome_pass": True}
    out, calls = _seed(tmp_path, monkeypatch, good)
    with (out / "results.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"task": "probe", "condition": "pact", "status": "error"}) + "\n")
    with pytest.raises(SystemExit) as raised:
        track_b.run_matrix(_args(tmp_path, retry=False))
    message = str(raised.value)
    assert "results.jsonl:2" in message and "sample" in message
    assert calls == []


# --- a workspace the subject left read-only is still judged ------------------------------


def _locked(path: Path) -> None:
    path.chmod(0o500)


def _unlock_all(root: Path) -> None:
    for directory, dirs, _files in os.walk(root):
        for name in dirs:
            try:
                os.chmod(os.path.join(directory, name), 0o700)
            except OSError:
                pass
    root.chmod(0o700)


@pytest.mark.parametrize("shape", ["read-only-hidden-tests", "read-only-workspace"])
def test_a_read_only_workspace_is_judged_not_a_harness_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    """The subject runs as the harness's user and can leave its workspace or a planted
    hidden_tests read-only. The hidden tests still go in and the run is judged, so the row is
    a measured outcome, never a retryable error."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    if shape == "read-only-hidden-tests":
        planted = workspace / "hidden_tests"
        (planted / "locked").mkdir(parents=True)
        (planted / "locked" / "f.py").write_text("x\n", encoding="utf-8")
        _locked(planted / "locked")
        _locked(planted)
    else:
        (workspace / "keep.py").write_text("x\n", encoding="utf-8")
        _locked(workspace)
    monkeypatch.setattr(track_b.prepare, "run_process_group", _passing_verifier)
    try:
        result = track_b.run_hidden_tests(_hidden_task(tmp_path), workspace, tmp_path / "run")
    finally:
        _unlock_all(workspace)
    assert result["verdict"] == "pass"
    assert result["replaced_hidden_tests"] == ("directory" if shape == "read-only-hidden-tests" else None)
    assert result["workspace_made_writable"] is (shape == "read-only-workspace")
    assert not (workspace / "hidden_tests").exists()
    row = {"sentinel": True, "hidden": result}
    assert track_b.classify(row) == "success"
    assert track_b.classify(row) not in track_b.RETRYABLE_STATUSES


def test_a_workspace_the_hidden_tests_cannot_enter_is_a_measured_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When placing the hidden tests still fails on a path inside the workspace, the subject
    made its workspace unverifiable: verdict fail with the reason, never a harness error."""
    workspace = tmp_path / "ws"
    workspace.mkdir()

    def refuse(source: Path, target: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError(13, "Permission denied", str(target / "test_ok.py"))

    monkeypatch.setattr(track_b.shutil, "copytree", refuse)
    result = track_b.run_hidden_tests(_hidden_task(tmp_path), workspace, tmp_path / "run")
    assert result["verdict"] == "fail" and result["attempts"] == 0
    assert "Permission denied" in result["workspace_unverifiable"]
    assert track_b.classify({"sentinel": False, "hidden": result}) == "exited_incomplete"


def test_a_permission_error_outside_the_workspace_still_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A harness-side failure (here the task's own hidden tests unreadable) is not the
    subject's outcome: it raises, and run_one records a harness error."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    task = _hidden_task(tmp_path)

    def refuse(source: Path, target: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError(13, "Permission denied", str(task.hidden_tests / "test_ok.py"))

    monkeypatch.setattr(track_b.shutil, "copytree", refuse)
    with pytest.raises(PermissionError):
        track_b.run_hidden_tests(task, workspace, tmp_path / "run")


def test_hidden_tests_are_removed_when_verifier_setup_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy and the verifier setup sit inside one try/finally: a raise from _verifier_env
    or the ini write never leaves the hidden tests in the workspace for archive_live to keep."""
    workspace = tmp_path / "ws"
    workspace.mkdir()

    def broken(*args: object, **kwargs: object) -> dict[str, str]:
        raise RuntimeError("refusing a symlinked verifier directory")

    monkeypatch.setattr(track_b, "_verifier_env", broken)
    with pytest.raises(RuntimeError):
        track_b.run_hidden_tests(_hidden_task(tmp_path), workspace, tmp_path / "run")
    assert not (workspace / "hidden_tests").exists()


# --- re-verification survives a verifier raise and cleans a read-only copy ----------------


def test_reverify_turns_a_verifier_raise_into_that_rows_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A raise from the verifier is this row's harness error, as run_one records it; it never
    escapes pool.map and aborts the whole re-verification."""
    row, source, tasks = _reverify_fixture(tmp_path)

    def boom(task, workspace, run_dir, attempts=2, marker=None):
        raise RuntimeError("verifier setup failed")

    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", boom)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert new["status"] == "error"
    assert new["hidden"]["verdict"] == "error"
    assert new["error"] == "VerifierError: RuntimeError: verifier setup failed"


def test_reverify_removes_a_scratch_copy_left_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Subject code the hidden tests import can leave read-only directories in the scratch
    copy; the copy is still removed from the temp root, and a removal failure is recorded."""
    row, source, tasks = _reverify_fixture(tmp_path)
    scratches: list[Path] = []

    def lock_up(task, workspace, run_dir, attempts=2, marker=None):
        scratches.append(workspace.parent)
        locked = workspace / "locked"
        locked.mkdir()
        (locked / "f.txt").write_text("x\n", encoding="utf-8")
        locked.chmod(0o500)
        return _pass_hidden(task, workspace, run_dir)

    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", lock_up)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    try:
        new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    finally:
        for scratch in scratches:
            if scratch.exists():
                _unlock_all(scratch)
                shutil.rmtree(scratch, ignore_errors=True)
    assert new["status"] == "success"
    assert not scratches[0].exists()
    assert new["scratch_cleanup_error"] is None

    def refuse(path: Path) -> None:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", _pass_hidden)
    monkeypatch.setattr(reverify.track_b, "_remove_tree", refuse)
    new = reverify.reverify_row(row, source, tmp_path / "out2", tasks)
    assert "PermissionError" in new["scratch_cleanup_error"]


# --- every population field comes from the rows ------------------------------------------


def test_a_narrowed_resume_reports_the_samples_its_rows_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run-id holding sample 3, resumed with --samples 1: samples describes the rows (3), and
    the narrower request is recorded as requested only."""
    earlier = {"task": "probe", "condition": "pact", "sample": 3, "status": "success", "outcome_pass": True}
    out, calls = _seed(tmp_path, monkeypatch, earlier)
    assert track_b.run_matrix(_args(tmp_path, retry=False)) == 0
    assert calls == [1]
    for name in ("scorecard.json", "summary.json"):
        assert json.loads((out / name).read_text(encoding="utf-8"))["samples"] == 3
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["requested"]["samples"] == 1


def test_population_is_read_from_the_rows() -> None:
    rows = [
        {"task": "b", "condition": "solo", "sample": 2},
        {"task": "a", "condition": "pact", "sample": "5"},
        {"task": "a", "condition": "pact"},  # no usable key: not counted
    ]
    assert track_b.population(rows) == {"tasks": ["a", "b"], "conditions": ["pact", "solo"], "samples": 5}
    assert track_b.population([]) == {"tasks": [], "conditions": [], "samples": 0}


def test_reverify_refuses_samples_the_source_rows_do_not_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "src"
    source.mkdir()
    rows = [{"task": "t", "condition": "solo", "sample": s} for s in (1, 2, 3)]
    (source / "results.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    monkeypatch.setattr(reverify, "reverify_row", lambda *args: pytest.fail("ran before the --samples check"))
    with pytest.raises(SystemExit, match="--samples 2 does not match the source rows, which hold samples 1-3"):
        reverify.main(["--source", str(source), "--out", str(tmp_path / "out"), "--run-id", "r", "--model", "m", "--samples", "2",
                       "--probe", str(_probe_manifest(tmp_path / "probe")), "--plugin-sha", PLUGIN_SHA])


@pytest.mark.parametrize(
    "row",
    [
        {"task": "t", "condition": "../../../victim", "sample": 1},
        {"task": "../victim", "condition": "solo", "sample": 1},
        {"task": "t", "condition": "solo", "sample": 0},
    ],
    ids=["condition-traverses", "task-traverses", "sample-below-one"],
)
def test_a_row_that_cannot_be_one_path_component_is_refused_before_any_path_is_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, row: dict
) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    victim = tmp_path / "victim" / "sample-1"
    victim.mkdir(parents=True)
    (victim / "keep.txt").write_text("keep\n", encoding="utf-8")
    monkeypatch.setattr(reverify, "reverify_row", lambda *args: pytest.fail("a row reached reverify_row"))
    with pytest.raises(SystemExit, match=":1:"):
        reverify.main(["--source", str(source), "--out", str(tmp_path / "out" / "a" / "b"), "--run-id", "r",
                       "--model", "m", "--samples", "1", "--probe", str(_probe_manifest(tmp_path / "probe")),
                       "--plugin-sha", PLUGIN_SHA])
    assert (victim / "keep.txt").read_text(encoding="utf-8") == "keep\n"


# Every reader of results rows refuses a row _row_key cannot place, not only reverify's.
_UNPLACEABLE_ROWS = [
    {"task": "t", "condition": "../../../victim", "sample": 1},
    {"task": "../victim", "condition": "solo", "sample": 1},
    {"task": "t", "condition": "solo", "sample": 0},
    {"task": "t", "condition": "bogus", "sample": 1},
    {"task": "-t x", "condition": "solo", "sample": 1},
]
_UNPLACEABLE_IDS = ["condition-traverses", "task-traverses", "sample-below-one", "unknown-condition", "task-not-an-id"]


@pytest.mark.parametrize("name", ["results.jsonl", "retried.jsonl"])
@pytest.mark.parametrize("row", _UNPLACEABLE_ROWS, ids=_UNPLACEABLE_IDS)
def test_the_resume_reader_refuses_a_row_it_cannot_place(tmp_path: Path, row: dict, name: str) -> None:
    path = tmp_path / name
    path.write_text(json.dumps({**row, "status": "success"}) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match=":1: results row lacks a usable task, condition or sample"):
        track_b.read_result_rows(path, unique=name == "results.jsonl")


@pytest.mark.parametrize("row", [row for row in _UNPLACEABLE_ROWS if "/" not in row["task"] + row["condition"]],
                         ids=[i for i, row in zip(_UNPLACEABLE_IDS, _UNPLACEABLE_ROWS)
                              if "/" not in row["task"] + row["condition"]])
def test_run_json_recovery_never_recovers_a_row_it_cannot_place(tmp_path: Path, row: dict) -> None:
    # The directory matches the row, so only the row-key check can refuse it.
    run_json = tmp_path / row["task"] / row["condition"] / f"sample-{row['sample']}" / "run.json"
    run_json.parent.mkdir(parents=True)
    run_json.write_text(json.dumps({**row, "status": "success"}), encoding="utf-8")
    assert track_b.recover_finished_rows(tmp_path, set()) == []


def _within(seconds: float, call):
    """Run call in a thread and return ("returned", value) or ("raised", exc); a call still
    running after seconds fails the test by name instead of hanging the suite."""
    import threading

    outcome: list = []

    def target() -> None:
        try:
            outcome.append(("returned", call()))
        except BaseException as exc:  # SystemExit included: it is the refusal under test
            outcome.append(("raised", exc))

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(seconds)
    assert outcome, f"still blocked after {seconds}s"
    return outcome[0]


@pytest.mark.parametrize("name", ["results.jsonl", "retried.jsonl"])
@pytest.mark.parametrize("planted", ["fifo", "link"])
def test_a_resume_refuses_a_non_regular_results_file_without_blocking(tmp_path: Path, name: str, planted: str) -> None:
    # A survivor or subject that reaches out_dir can plant a FIFO (which a plain open blocks on
    # until a writer appears) or a link at the files a resume reads first.
    path = tmp_path / name
    if planted == "fifo":
        os.mkfifo(path)
    else:
        (tmp_path / "elsewhere.jsonl").write_text("", encoding="utf-8")
        path.symlink_to(tmp_path / "elsewhere.jsonl")
    for call in (lambda: track_b._ends_mid_line(path), lambda: track_b.read_result_rows(path, unique=name == "results.jsonl")):
        kind, value = _within(5, call)
        assert kind == "raised" and isinstance(value, SystemExit), (kind, value)
        assert "not a regular file" in str(value) and name in str(value)


def test_a_resume_skips_a_run_json_fifo_without_blocking(tmp_path: Path) -> None:
    sample = tmp_path / "t" / "solo" / "sample-1"
    sample.mkdir(parents=True)
    os.mkfifo(sample / "run.json")
    assert _within(5, lambda: track_b.recover_finished_rows(tmp_path, set())) == ("returned", [])


def test_an_unknown_task_id_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    args = _args(tmp_path, retry=False)
    args.tasks = "jwt-auth,oauth-pkce"
    with pytest.raises(SystemExit, match="unknown or invalid task id\\(s\\): oauth-pkce"):
        track_b.run_matrix(args)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ('{"task": "probe", "condition": "pact", "sample": 1, "status": "error"}\n' * 2, "duplicates the row for"),
        ('{not json\n{"task": "probe", "condition": "pact", "sample": 1, "status": "error"}\n', ":1: not a JSON row"),
    ],
    ids=["duplicate-key", "bad-middle-line"],
)
def test_a_resume_refuses_rows_it_cannot_count_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, match: str
) -> None:
    out, calls = _seed(tmp_path, monkeypatch, {"task": "probe", "condition": "pact", "sample": 1, "status": "success"})
    (out / "results.jsonl").write_text(body, encoding="utf-8")
    with pytest.raises(SystemExit, match=match):
        track_b.run_matrix(_args(tmp_path, retry=True))
    assert calls == []
    assert (out / "results.jsonl").read_text(encoding="utf-8") == body


def test_a_bad_retried_line_stops_the_run_before_it_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = {"task": "probe", "condition": "pact", "sample": 1, "status": "error", "error": "OSError: boom"}
    out, calls = _seed(tmp_path, monkeypatch, row)
    (out / "retried.jsonl").write_text("{not json\n" + json.dumps(row) + "\n", encoding="utf-8")
    before = (out / "results.jsonl").read_bytes()
    with pytest.raises(SystemExit, match="retried.jsonl:1: not a JSON row"):
        track_b.run_matrix(_args(tmp_path, retry=True))
    assert calls == [] and (out / "results.jsonl").read_bytes() == before


def test_a_second_invocation_on_a_locked_run_id_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out, calls = _seed(tmp_path, monkeypatch, {"task": "probe", "condition": "pact", "sample": 2, "status": "success"})
    held = track_b._lock_run_id(out)
    try:
        with pytest.raises(SystemExit, match="another track_b run holds this run-id"):
            track_b.run_matrix(_args(tmp_path, retry=False))
        assert calls == []
    finally:
        os.close(held)
    assert track_b.run_matrix(_args(tmp_path, retry=False)) == 0
    assert calls == [1]


def test_the_exit_code_judges_this_invocations_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An earlier measured row does not make a resume whose every new job errored exit 0."""
    earlier = {"task": "probe", "condition": "pact", "sample": 2, "status": "success", "outcome_pass": True}
    out, calls = _seed(tmp_path, monkeypatch, earlier)
    monkeypatch.setattr(
        track_b, "run_one", lambda *args, **kwargs: calls.append(1) or {"task": "probe", "condition": "pact", "sample": 1, "status": "error"}
    )
    assert track_b.run_matrix(_args(tmp_path, retry=False)) == 1
    assert calls == [1]
    # Nothing left to run: the run-id's rows are judged.
    assert track_b._matrix_exit_code([earlier], []) == 0


def test_a_dry_run_creates_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task = track_b.Task("probe", tmp_path, tmp_path, tmp_path, tmp_path, 60, hidden_test_count=1)
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [task])
    args = _args(tmp_path, retry=False)
    args.dry_run = True
    assert track_b.run_matrix(args) == 0
    assert not (tmp_path / "out").exists()


def test_a_crashed_job_row_is_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("sk-crash-secret-123\n", encoding="utf-8")
    _probe_manifest(tmp_path / "probe-absent", provider={"token_file": str(token_file)})
    task = track_b.Task("probe", tmp_path, tmp_path, tmp_path, tmp_path, 60, hidden_test_count=1)
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [task])
    monkeypatch.setattr(track_b, "harness_provenance", lambda *args, **kwargs: {"repo_head": "h"})

    def crash(*args: object, **kwargs: object) -> dict:
        raise RuntimeError("upstream said: bad key sk-crash-secret-123")

    monkeypatch.setattr(track_b, "run_one", crash)
    track_b.run_matrix(_args(tmp_path, retry=False))
    written = (tmp_path / "out" / "run-x" / "results.jsonl").read_text(encoding="utf-8")
    assert "RuntimeError" in written and "sk-crash-secret-123" not in written


def test_a_repeated_condition_schedules_each_sample_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    task = track_b.Task("probe", tmp_path, tmp_path, tmp_path, tmp_path, 60, hidden_test_count=1)
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [task])
    args = _args(tmp_path, retry=False)
    args.dry_run = True
    args.conditions = "pact,pact, pact"
    assert track_b.run_matrix(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["new_jobs"] == 1


def test_a_legacy_row_is_scored_from_its_own_evidence() -> None:
    """A row with no outcome_pass or completed field: a timed-out run whose hidden tests passed
    is an outcome pass (as a current row records it), and completion comes from its sentinel."""
    legacy = [
        {"task": "a", "condition": "pact", "status": "timeout", "timed_out": True, "sentinel": False, "hidden": {"passed": True}},
        {"task": "a", "condition": "pact", "status": "hidden_fail", "sentinel": True, "hidden": {"passed": False}},
    ]
    summary = track_b._summary_row("a", "pact", legacy)
    assert (summary["outcome_passes"], summary["completed"]) == (1, 1)


# --- re-verified documents carry the record's provenance ----------------------------------


def test_reverify_rows_carry_the_harness_and_the_source_retries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "src"
    source.mkdir()
    raw = {"task": "t", "condition": "pact", "sample": 1}
    (source / "results.jsonl").write_text(json.dumps(raw) + "\n", encoding="utf-8")
    replaced = {"task": "t", "condition": "pact", "sample": 1, "status": "error", "error": "OSError: boom", "retried_at": "then"}
    (source / "retried.jsonl").write_text(json.dumps(replaced) + "\n", encoding="utf-8")

    def fake_row(row, src, out, tasks_root):
        return {
            **row, "status": "success", "outcome_pass": True, "completed": True, "sentinel": True,
            "timed_out": False, "hidden": {"passed": True, "counts": _counts(passed=1)},
            "original": {"status": "success", "hidden_rc": 0, "hidden_passed": True, "harness": row.get("harness")},
            "integrity": {"passed": True, "failures": [], "untracked": []},
        }

    monkeypatch.setattr(reverify, "reverify_row", fake_row)
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {"repo_head": "verify-head", "claude_version": "v"})
    out = tmp_path / "out"
    assert reverify.main([
        "--source", str(source), "--out", str(out), "--run-id", "r", "--model", "m", "--samples", "1",
        "--probe", str(_probe_manifest(tmp_path / "probe")), "--plugin-sha", PLUGIN_SHA, "--tasks-root", str(tmp_path / "tasks"),
    ]) == 0
    # --tasks-root is not the repository's bench/tasks, so its tree is published as unknown.
    expected = {"repo_head": "verify-head", "verifier_claude_version": "v", "tasks_tree": None, "tasks_dirty": None}
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["harness_rows"] == [expected]
    [row] = [json.loads(line) for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert row["harness"] == expected and row["original"]["harness"] is None
    assert [(item["task"], item["error_type"], item["retried_at"]) for item in scorecard["retried_attempts"]] == [("t", "OSError", "then")]
    assert json.loads((out / "summary.json").read_text(encoding="utf-8"))["retried_attempts"] == scorecard["retried_attempts"]


def test_reverify_row_keeps_the_sessions_own_harness_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)
    row["harness"] = {"repo_head": "session-head"}
    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", _pass_hidden)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    assert reverify.reverify_row(row, source, tmp_path / "out", tasks)["original"]["harness"] == {"repo_head": "session-head"}


# --- a shared-venv change names every job that could have made it -------------------------


def test_venv_windows_record_every_overlapping_job(monkeypatch: pytest.MonkeyPatch) -> None:
    """Job A opens, B opens inside A's window, A closes, C opens after A closed, B closes:
    A and B name each other, C names B only (A's window had ended)."""
    monkeypatch.setattr(track_b, "_VENV_WINDOWS", {})
    track_b._venv_window_open("A")
    track_b._venv_window_open("B")
    assert track_b._venv_window_close("A") == ["B"]
    track_b._venv_window_open("C")
    assert track_b._venv_window_close("B") == ["A", "C"]
    assert track_b._venv_window_close("C") == ["B"]
    assert track_b._VENV_WINDOWS == {}
    track_b._venv_window_open("D")
    assert track_b._venv_window_close("D") == []


def test_run_matrix_closes_the_venv_window_of_a_job_that_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(track_b, "_VENV_WINDOWS", {})
    out, _calls = _seed(tmp_path, monkeypatch, {"task": "probe", "condition": "pact", "sample": 2, "status": "success"})

    def crash(task, condition, sample, run_id, *rest):
        track_b._venv_window_open(f"{run_id}/{task.id}/{condition}/sample-{sample}")
        raise RuntimeError("crashed after setup")

    monkeypatch.setattr(track_b, "run_one", crash)
    assert track_b.run_matrix(_args(tmp_path, retry=False)) == 1
    assert track_b._VENV_WINDOWS == {}


def test_retry_errors_does_not_rerun_a_no_verdict_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A no_verdict row is unmeasured but its session finished: a retry would re-run the
    session and re-roll the subject, so --retry-errors leaves it, and a caveat says so."""
    row = {"task": "probe", "condition": "pact", "sample": 1, "status": "no_verdict", "outcome_pass": False}
    out, calls = _seed(tmp_path, monkeypatch, row)
    assert track_b.run_matrix(_args(tmp_path, retry=True)) == 1
    assert calls == []
    assert not (out / "retried.jsonl").exists()
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert [item["status"] for item in scorecard["unmeasured"]] == ["no_verdict"]
    assert any("no_verdict row" in caveat and "never re-run" in caveat for caveat in scorecard["caveats"])


def _reverify_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *extra: str) -> int:
    source = tmp_path / "src"
    source.mkdir(exist_ok=True)
    (source / "results.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    return reverify.main([
        "--source", str(source), "--out", str(tmp_path / "out"), "--run-id", "r", "--model", "m",
        "--samples", "1", "--tasks-root", str(tmp_path / "tasks"), *extra,
    ])


# --- the plugin identity comes from the record, never from the probe prepared last ----------


def test_reverify_publishes_the_probe_plugin_only_when_it_is_the_named_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _probe_manifest(tmp_path / "probe")
    # An empty source judges nothing (exit 1); the documents are still written.
    assert _reverify_main(tmp_path, monkeypatch, "--probe", str(probe), "--plugin-sha", PLUGIN_SHA[:7]) == 1
    scorecard = json.loads((tmp_path / "out" / "scorecard.json").read_text(encoding="utf-8"))
    assert (scorecard["plugin_version"], scorecard["plugin_sha"]) == ("4.8.38", PLUGIN_SHA)
    assert scorecard["derivation"]["plugin"]["expected_sha"] == PLUGIN_SHA[:7]


def test_reverify_marks_the_model_as_operator_supplied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The raw rows record no model, so the published one is --model: the derivation says so."""
    probe = _probe_manifest(tmp_path / "probe")
    assert _reverify_main(tmp_path, monkeypatch, "--probe", str(probe), "--plugin-sha", PLUGIN_SHA[:7]) == 1
    scorecard = json.loads((tmp_path / "out" / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["model"] == "m"
    assert scorecard["derivation"]["model"] == {
        "source": "operator-supplied --model: the raw rows record no model", "value": "m"
    }


@pytest.mark.parametrize("given", ["0" * 40, "1BEFAFB3", "1bef", "not-a-sha"])
def test_reverify_refuses_a_probe_that_is_not_the_named_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, given: str
) -> None:
    probe = _probe_manifest(tmp_path / "probe")
    with pytest.raises(SystemExit, match="--plugin-sha"):
        _reverify_main(tmp_path, monkeypatch, "--probe", str(probe), "--plugin-sha", given)
    assert not (tmp_path / "out").exists()


def test_reverify_refuses_without_a_plugin_sha_or_a_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        _reverify_main(tmp_path, monkeypatch, "--probe", str(_probe_manifest(tmp_path / "probe")))
    assert raised.value.code == 2 and "required: --plugin-sha" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="does not match"):
        _reverify_main(tmp_path, monkeypatch, "--probe", str(tmp_path / "no-probe"), "--plugin-sha", PLUGIN_SHA)


def _plugin(sha: str) -> dict[str, str]:
    return {"plugin_version": "4.8." + sha[0], "plugin_sha": sha * 40, "plugin_tree_sha": "t" * 40}


def _plugin_rows(*plugins: object) -> list[dict]:
    rows = []
    for sample, plugin in enumerate(plugins, 1):
        row = {"task": "t", "condition": "pact", "sample": sample, "status": "success", "outcome_pass": True}
        if plugin is not None:
            row["plugin"] = plugin
        rows.append(row)
    return rows


def _documents_for(rows: list[dict], provenance: dict) -> tuple[dict, dict]:
    return track_b.build_documents(rows, run_id="r", provenance=provenance, model="m",
                                   this_invocation={"samples": 1}, harness=None, caveats=[])


def test_the_scorecard_names_the_plugin_its_rows_recorded_not_the_current_probe() -> None:
    scorecard, summary = _documents_for(_plugin_rows(_plugin("1"), _plugin("1")), _plugin("2"))
    assert scorecard["plugin_sha"] == summary["plugin_sha"] == "1" * 40
    assert scorecard["plugin_rows"] == [_plugin("1")]


@pytest.mark.parametrize("plugins", [(_plugin("1"), _plugin("2")), (None, _plugin("1"))], ids=["two", "unrecorded"])
def test_a_run_whose_rows_name_more_than_one_plugin_publishes_none(plugins: tuple) -> None:
    scorecard, summary = _documents_for(_plugin_rows(*plugins), _plugin("2"))
    assert scorecard["plugin_version"] is None and scorecard["plugin_sha"] is None and summary["plugin_sha"] is None
    assert len(scorecard["plugin_rows"]) == 2


def test_rows_that_record_no_plugin_take_the_checked_identity() -> None:
    scorecard, _ = _documents_for(_plugin_rows(None, None), _plugin("3"))
    assert scorecard["plugin_sha"] == "3" * 40 and scorecard["plugin_rows"] == []


def test_run_matrix_records_the_plugin_on_each_row_it_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    earlier = {"task": "earlier", "condition": "pact", "sample": 1, "status": "success", "outcome_pass": True,
               "plugin": _plugin("9")}
    out, calls = _seed(tmp_path, monkeypatch, earlier)
    _probe_manifest(tmp_path / "probe-absent")
    assert track_b.run_matrix(_args(tmp_path, retry=False)) == 0 and calls == [1]
    rows = [json.loads(line) for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["plugin"] == {"plugin_version": "4.8.38", "plugin_sha": PLUGIN_SHA, "plugin_tree_sha": "e" * 40}
    # The earlier invocation ran another plugin: the resumed scorecard claims neither.
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["plugin_sha"] is None and len(scorecard["plugin_rows"]) == 2


@pytest.mark.parametrize(
    ("harnesses", "published"),
    [
        (({"repo_head": "a"}, {"repo_head": "a"}), {"repo_head": "a"}),
        (({"repo_head": "a"}, {"repo_head": "b"}), None),
        ((None, {"repo_head": "a"}), None),
        ((None, None), {"repo_head": "now"}),
    ],
    ids=["one", "mix", "unrecorded-beside-recorded", "none-recorded"],
)
def test_the_published_harness_is_the_one_its_rows_recorded(harnesses: tuple, published: dict | None) -> None:
    rows = _plugin_rows(_plugin("1"), _plugin("1"))
    for row, harness in zip(rows, harnesses):
        if harness is not None:
            row["harness"] = harness
    scorecard, summary = track_b.build_documents(rows, run_id="r", provenance=_plugin("1"), model="m",
                                                 this_invocation={"samples": 1}, harness={"repo_head": "now"},
                                                 caveats=[])
    assert scorecard["harness"] == summary["harness"] == published


def test_a_summary_alone_tells_a_re_derivation_from_a_live_run() -> None:
    rows = [{**row, "harness": {"repo_head": "h"}} for row in _plugin_rows(_plugin("1"))]
    _, live = _documents_for(rows, _plugin("1"))
    assert live["derived_from"] is None
    derivation = {"method": "re-verification", "source": "bench/.runs/x/results.jsonl", "caps": {}}
    scorecard, derived = track_b.build_documents(rows, run_id="r", provenance=_plugin("1"), model="m",
                                                 this_invocation={"samples": 1}, harness=None, caveats=[],
                                                 derivation=derivation)
    assert derived["derived_from"] == {"method": "re-verification", "source": "bench/.runs/x/results.jsonl"}
    assert derived["harness_rows"] == scorecard["harness_rows"] == [{"repo_head": "h"}]
    assert derived["plugin_rows"] == scorecard["plugin_rows"] == [_plugin("1")]


@pytest.mark.parametrize("consumer", ["runner/reverify.py", "tasks/validate.py"])
def test_other_entry_points_use_only_public_runner_names(consumer: str) -> None:
    # reverify and the task validator are published producers built on the runner's modules;
    # what they call is the runner's contract, so it must be public, never a private helper.
    import ast

    tree = ast.parse((Path(track_b.__file__).resolve().parents[1] / consumer).read_text(encoding="utf-8"))
    private = sorted({
        f"{node.value.id}.{node.attr}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
        and node.value.id in {"track_b", "verdict", "prepare"} and node.attr.startswith("_")
    })
    assert private == [], f"{consumer} reaches into private runner names: {private}"


def test_git_reads_info_attributes_once_per_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Path] = []
    planted = tmp_path / ".git" / "info" / "attributes"
    monkeypatch.setattr(track_b, "_info_attributes", lambda work: calls.append(work) or planted)
    with pytest.raises(ValueError, match=f"{planted} exists"):
        track_b._git_argv(tmp_path, ("add", "-A"), trusted=True)
    assert calls == [tmp_path]
