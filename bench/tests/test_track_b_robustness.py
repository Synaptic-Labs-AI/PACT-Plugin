"""Interrupts, resume recovery, re-verification robustness and bounded verifier output.

Covers: an interrupted matrix cancels queued jobs and records every running one; a resume
recovers a finished run.json instead of re-running it; a skipped invalid task and an
unrecorded harness show in the scorecard; and the re-verification refusals and bounds.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import time
from pathlib import Path

import pytest

from runner import track_b


def _matrix(tmp_path: Path, samples: int = 3, retry: bool = False) -> argparse.Namespace:
    return argparse.Namespace(
        tasks=None, conditions="pact", samples=samples, run_id="run-x", out=str(tmp_path / "out"),
        probe=str(tmp_path / "probe-absent"), jobs=1, timeout=1, model="m", dry_run=False,
        retry_errors=retry, temp_root=str(tmp_path / "temp"),
    )


def _fake_run_one(calls: list[tuple[int, str | None]], status: str = "success", seconds: float = 0.0):
    """run_one's file contract without a session: archive an existing sample dir, write run.json."""

    def run_one(task, condition, sample, run_id, probe, out_root, temp_root, timeout, model, harness, plugin=None):
        time.sleep(seconds)  # a session's duration, so a queued job is still queued at an interrupt
        run_dir = (Path(out_root) / run_id / task.id / condition / f"sample-{sample}").resolve()
        replaced = track_b._archive_attempt(run_dir, Path(out_root) / run_id) if run_dir.exists() else None
        run_dir.mkdir(parents=True)
        row = {"task": task.id, "condition": condition, "sample": sample, "status": status,
               "outcome_pass": status == "success", "replaced_attempt": replaced, "harness": harness}
        track_b._write_run_json(run_dir, row)
        calls.append((sample, replaced))
        return row

    return run_one


@pytest.fixture
def one_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> track_b.Task:
    task = track_b.Task("probe", tmp_path, tmp_path, tmp_path, tmp_path, 60)
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [task])
    monkeypatch.setattr(track_b, "harness_provenance", lambda *args, **kwargs: {"repo_head": "h"})
    return task


def _rows(out: Path) -> list[dict]:
    return [json.loads(line) for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]


def test_an_interrupt_cancels_queued_jobs_and_records_every_job_that_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, one_task: track_b.Task
) -> None:
    calls: list[tuple[int, str | None]] = []
    monkeypatch.setattr(track_b, "run_one", _fake_run_one(calls, seconds=0.3))
    real = concurrent.futures.as_completed
    state = {"interrupted": False}

    def interrupt_after_first(futures):
        for index, future in enumerate(real(futures)):
            if index == 1 and not state["interrupted"]:
                state["interrupted"] = True
                raise KeyboardInterrupt
            yield future

    monkeypatch.setattr(concurrent.futures, "as_completed", interrupt_after_first)
    with pytest.raises(KeyboardInterrupt):
        track_b.run_matrix(_matrix(tmp_path, samples=6))
    out = tmp_path / "out" / "run-x"
    recorded = sorted(row["sample"] for row in _rows(out))
    # Every job that ran has its row; the queued ones never started.
    assert recorded == sorted(sample for sample, _ in calls)
    assert len(calls) < 6

    # The resume runs only what never ran, archives nothing and re-runs nothing.
    monkeypatch.setattr(concurrent.futures, "as_completed", real)
    ran_before = {sample for sample, _ in calls}
    calls.clear()
    assert track_b.run_matrix(_matrix(tmp_path, samples=6)) == 0
    assert {sample for sample, _ in calls} == set(range(1, 7)) - ran_before
    assert all(replaced is None for _, replaced in calls)
    assert not (out / "replaced").exists()
    assert sorted(row["sample"] for row in _rows(out)) == [1, 2, 3, 4, 5, 6]


def test_a_resume_recovers_a_finished_run_json_instead_of_rerunning_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, one_task: track_b.Task
) -> None:
    out = tmp_path / "out" / "run-x"
    finished = out / "probe" / "pact" / "sample-2"
    finished.mkdir(parents=True)
    track_b._write_run_json(finished, {"task": "probe", "condition": "pact", "sample": 2, "status": "success",
                                       "outcome_pass": True, "plugin": {"plugin_sha": "a"}})
    # A run.json cut off by a kill is not a finished row: that sample is re-run.
    cut = out / "probe" / "pact" / "sample-3"
    cut.mkdir(parents=True)
    (cut / "run.json").write_text('{"task": "probe", "condition": "pact", "sa', encoding="utf-8")
    # Archived attempts are never recovered.
    old = out / "replaced" / "probe" / "pact" / "sample-1" / "attempt-1"
    old.mkdir(parents=True)
    (old / "run.json").write_text(json.dumps({"task": "probe", "condition": "pact", "sample": 1, "status": "error"}))
    calls: list[tuple[int, str | None]] = []
    monkeypatch.setattr(track_b, "run_one", _fake_run_one(calls))
    assert track_b.run_matrix(_matrix(tmp_path)) == 0
    assert sorted(sample for sample, _ in calls) == [1, 3]
    rows = {row["sample"]: row for row in _rows(out)}
    assert rows[2]["recovered_from_run_json"] is True
    assert rows[2]["plugin"] == {"plugin_sha": "a"}
    assert (finished / "run.json").exists()
    assert not (out / "replaced" / "probe" / "pact" / "sample-2").exists()


def test_a_recovered_error_row_is_retried_with_a_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, one_task: track_b.Task
) -> None:
    out = tmp_path / "out" / "run-x"
    crashed = out / "probe" / "pact" / "sample-1"
    crashed.mkdir(parents=True)
    track_b._write_run_json(crashed, {"task": "probe", "condition": "pact", "sample": 1, "status": "error",
                                      "error": "setup: OSError: x"})
    calls: list[tuple[int, str | None]] = []
    monkeypatch.setattr(track_b, "run_one", _fake_run_one(calls))
    assert track_b.run_matrix(_matrix(tmp_path, samples=1, retry=True)) == 0
    assert calls == [(1, "replaced/probe/pact/sample-1/attempt-1")]
    retried = [json.loads(line) for line in (out / "retried.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(row["sample"], row["status"]) for row in retried] == [(1, "error")]


def test_run_json_is_written_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    track_b._write_run_json(tmp_path, {"task": "t", "status": "success"})

    def killed(*args, **kwargs):
        raise KeyboardInterrupt  # the kill lands after the bytes are written, before the rename

    monkeypatch.setattr(track_b.os, "replace", killed)
    with pytest.raises(KeyboardInterrupt):
        track_b._write_run_json(tmp_path, {"task": "t", "status": "error"})
    # The previous complete run.json is untouched: a cut-off write never looks finished.
    assert json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))["status"] == "success"


def test_a_skipped_invalid_task_is_recorded_in_the_scorecard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tasks = tmp_path / "tasks"
    (tasks / "good").mkdir(parents=True)
    (tasks / "good" / "task.json").write_text(json.dumps(
        {"id": "good", "fixture": "f", "hidden_tests": "h", "prompt": "p", "timeout_seconds": 60}))
    (tasks / "bad").mkdir()
    (tasks / "bad" / "task.json").write_text("{not json")
    monkeypatch.setattr(track_b, "TASKS", tasks)
    monkeypatch.setattr(track_b, "harness_provenance", lambda *args, **kwargs: {"repo_head": "h"})
    calls: list[tuple[int, str | None]] = []
    monkeypatch.setattr(track_b, "run_one", _fake_run_one(calls))
    assert track_b.run_matrix(_matrix(tmp_path, samples=1)) == 0
    scorecard = json.loads((tmp_path / "out" / "run-x" / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["requested"]["this_invocation"]["invalid_tasks"] == ["bad"]
    assert scorecard["requested"]["this_invocation"]["tasks"] == ["good"]


def test_harness_rows_show_rows_that_record_no_harness() -> None:
    rows = [{"harness": {"repo_head": "a"}}, {"harness": None}, {}]
    assert track_b._distinct_harness(rows) == [{"repo_head": "a"}, None]
    assert track_b._distinct_harness([{}, {"harness": None}]) == []
    assert track_b._distinct_harness([{"harness": {"repo_head": "a"}}] * 2) == [{"repo_head": "a"}]


def test_a_crashed_job_row_records_the_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, one_task) -> None:
    def crash(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(track_b, "run_one", crash)
    assert track_b.run_matrix(_matrix(tmp_path, samples=1)) == 1
    assert _rows(tmp_path / "out" / "run-x")[0]["harness"] == {"repo_head": "h"}
