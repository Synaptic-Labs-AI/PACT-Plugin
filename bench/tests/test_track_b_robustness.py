"""Interrupts, resume recovery, re-verification robustness and bounded verifier output.

Covers: an interrupted matrix cancels queued jobs and records every running one; a resume
recovers a finished run.json instead of re-running it; a skipped invalid task and an
unrecorded harness show in the scorecard; the re-verification refusals, exit code, re-runs
into one --out and lock; read-only tree removal; bounded verifier output; redaction that keeps
file times and log structure; the session-timeout edge; host-path matching; and the one
verifier ini.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import stat
import time
from pathlib import Path

import pytest
from fifo_watchdog import fifo_watchdog

from runner import track_b


@pytest.fixture(autouse=True)
def _no_host_survivors(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real survivor census lists every orphan of this uid, other test workers' included;
    rows here are judged on their own evidence, and the census has its own tests."""
    monkeypatch.setattr(track_b, "processes_left_behind", lambda before, *args, **kwargs: [])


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
    task = track_b.Task("probe", tmp_path, tmp_path, tmp_path, tmp_path, 60, hidden_test_count=1)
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


def test_result_writes_never_follow_a_planted_link(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    operator = {name: tmp_path / f"operator-{name}" for name in (".run.json.tmp", "run.json", "log.jsonl")}
    for name, target in operator.items():
        target.write_text("operator\n", encoding="utf-8")
        (run_dir / name).symlink_to(target)
    track_b._write_run_json(run_dir, {"task": "t", "status": "success"})
    # The rename replaced the link at run.json; neither link was written through.
    assert not (run_dir / "run.json").is_symlink()
    assert json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["status"] == "success"
    with pytest.raises(OSError):
        track_b.open_result_append(run_dir, "log.jsonl")
    os.mkfifo(run_dir / "fifo.jsonl")
    with fifo_watchdog(run_dir / "fifo.jsonl"), pytest.raises(OSError):  # refused, never blocked on
        track_b.open_result_append(run_dir, "fifo.jsonl")
    (run_dir / ".lock").symlink_to(tmp_path / "operator-lock")  # a link to a missing path is not created
    with pytest.raises(OSError):
        track_b.lock_dir(run_dir, "held")
    assert not (tmp_path / "operator-lock").exists()
    assert all(target.read_text(encoding="utf-8") == "operator\n" for target in operator.values())
    assert [name for name in os.listdir(run_dir) if name.endswith(".tmp") and name != ".run.json.tmp"] == []


def test_redact_file_uses_an_unguessable_private_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "f.txt"
    target.write_text("token sk-secret-0000 here\n", encoding="utf-8")
    target.chmod(0o644)
    # A file at the name a pid-derived temp would take neither blocks the rewrite nor is removed.
    squatter = tmp_path / f".f.txt.redact-{os.getpid()}"
    squatter.write_text("someone else's\n", encoding="utf-8")
    old_umask = os.umask(0o022)
    try:
        track_b._redact_file(target, [b"sk-secret-0000"], root=tmp_path)
    finally:
        os.umask(old_umask)
    assert target.read_text(encoding="utf-8") == "token [REDACTED] here\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert squatter.read_text(encoding="utf-8") == "someone else's\n"


def test_a_skipped_invalid_task_is_recorded_in_the_scorecard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tasks = tmp_path / "tasks"
    (tasks / "good").mkdir(parents=True)
    (tasks / "good" / "task.json").write_text(json.dumps(
        {"schema": "pact-bench/task/1", "id": "good", "fixture": "f", "hidden_tests": "h", "prompt": "p",
         "timeout_seconds": 60,
         "hidden_test_count": 1}))
    (tasks / "bad").mkdir()
    (tasks / "bad" / "task.json").write_text("{not json")
    monkeypatch.setattr(track_b, "TASKS", tasks)
    monkeypatch.setattr(track_b, "harness_provenance", lambda *args, **kwargs: {"repo_head": "h"})
    calls: list[tuple[int, str | None]] = []
    monkeypatch.setattr(track_b, "run_one", _fake_run_one(calls))
    assert track_b.run_matrix(_matrix(tmp_path, samples=1)) == 0
    scorecard = json.loads((tmp_path / "out" / "run-x" / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["requested"]["invalid_tasks"] == ["bad"]
    assert scorecard["requested"]["tasks"] == ["good"]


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


# --- re-verification: refusals, exit code, re-runs into the same --out, lock ---------------

from runner import reverify  # noqa: E402
from test_track_b_status import PLUGIN_SHA, _pass_hidden, _probe_manifest, _reverify_fixture, _unlock_all  # noqa: E402


def _reverify_args(source: Path, out: Path, tasks: Path, probe: Path, samples: int = 1) -> list[str]:
    return ["--source", str(source), "--out", str(out), "--run-id", "r", "--model", "m", "--samples", str(samples),
            "--probe", str(probe), "--plugin-sha", PLUGIN_SHA[:7], "--tasks-root", str(tasks)]


def test_reverify_refuses_a_source_with_no_results_file(tmp_path: Path) -> None:
    probe = _probe_manifest(tmp_path / "probe")
    with pytest.raises(SystemExit, match="has no results.jsonl"):
        reverify.main(_reverify_args(tmp_path / "typo", tmp_path / "out", tmp_path, probe, samples=3))
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("shape", ["same", "out-inside-source", "source-inside-out"])
def test_reverify_refuses_an_out_that_overlaps_the_source(tmp_path: Path, shape: str) -> None:
    source = tmp_path / "run"
    source.mkdir()
    (source / "results.jsonl").write_text("", encoding="utf-8")
    out = {"same": source, "out-inside-source": source / "reverify", "source-inside-out": tmp_path}[shape]
    with pytest.raises(SystemExit, match="overlaps --source"):
        reverify.main(_reverify_args(source, out, tmp_path, _probe_manifest(tmp_path / "probe")))
    assert not (source / "reverify").exists() and not (source / "scorecard.json").exists()


@pytest.mark.parametrize("field", ["harness", "isolation", "plugin", "model"])
def test_reverify_refuses_a_row_the_shipped_runner_wrote_by_name(tmp_path: Path, field: str) -> None:
    """A row carrying a record only the shipped runner writes is out of reverify's scope: it is
    refused by name before --out is created, never re-verified with those records dropped."""
    source = tmp_path / "run"
    source.mkdir()
    legacy = {"task": "t", "condition": "solo", "sample": 1, "status": "success"}
    shipped = {"task": "t", "condition": "pact", "sample": 2, "status": "success", field: {"x": 1}}
    (source / "results.jsonl").write_text(json.dumps(legacy) + "\n" + json.dumps(shipped) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match=f"t/pact/sample-2 carries {field}, so the shipped runner wrote it"):
        reverify.main(_reverify_args(source, tmp_path / "out", tmp_path, _probe_manifest(tmp_path / "probe"), samples=2))
    assert not (tmp_path / "out").exists()


def test_a_tasks_root_outside_the_repository_publishes_its_tasks_tree_as_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hidden tests come from --tasks-root, so a root other than the repository's bench/tasks
    must never be published under the repository's tasks_tree and tasks_dirty."""
    row, source, tasks = _reverify_fixture(tmp_path)
    (source / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", _pass_hidden)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    repo_record = {"repo_head": "0" * 40, "tasks_tree": "1" * 40, "tasks_dirty": False, "claude_version": "x"}
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: dict(repo_record))
    out = tmp_path / "out"
    assert reverify.main(_reverify_args(source, out, tasks, _probe_manifest(tmp_path / "probe"))) == 0
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["harness"]["tasks_tree"] is None and scorecard["harness"]["tasks_dirty"] is None
    assert scorecard["harness"]["repo_head"] == "0" * 40
    assert scorecard["derivation"]["tasks_root"] == f"<outside the repository>/{tasks.name}"


@pytest.mark.parametrize("tamper", [False, True])
def test_a_verifier_interpreter_changed_during_reverification_is_recorded_and_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tamper: bool
) -> None:
    """Subject code imported by one row's hidden tests can write the shared verifier interpreter
    that later rows run under; the re-verification fingerprints it, as the runner does per job."""
    row, source, tasks = _reverify_fixture(tmp_path)
    (source / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(reverify.track_b, "BENCH_PYTHON", venv / "bin" / "python")

    def hidden(task, workspace, run_dir, attempts=2, marker=None):
        if tamper:
            (venv / "planted.pth").write_text("import os\n", encoding="utf-8")
        return _pass_hidden(task, workspace, run_dir)

    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", hidden)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    out = tmp_path / "out"
    assert reverify.main(_reverify_args(source, out, tasks, _probe_manifest(tmp_path / "probe"))) == (1 if tamper else 0)
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["derivation"]["verifier_python_changed"] is tamper
    assert any("bench/.venv) changed during the re-verification" in caveat for caveat in scorecard["caveats"]) is tamper


def test_reverify_exit_code_needs_rows_integrity_and_a_judgement() -> None:
    good = {"integrity": {"passed": True}, "error": None}
    assert reverify.reverify_exit_code([good]) == 0
    assert reverify.reverify_exit_code([]) == 1
    assert reverify.reverify_exit_code([good, {**good, "integrity": {"passed": False}}]) == 1
    assert reverify.reverify_exit_code([good, {**good, "error": "VerifierError: RuntimeError: x"}]) == 1
    # The original session's own error is that row's record, not a failure of this re-verification.
    assert reverify.reverify_exit_code([{**good, "error": "RuntimeError: spawn failed"}]) == 0
    # A row the verifier never judged (every attempt timed out), a scratch copy left behind and a
    # verify/ file that could not be redacted each make the run a failure.
    assert reverify.reverify_exit_code([good, {**good, "status": "no_verdict"}]) == 1
    assert reverify.reverify_exit_code([good, {**good, "scratch_cleanup_error": "left behind: /x"}]) == 1
    assert reverify.reverify_exit_code([good], [{"path": "verify/x", "error": "OSError"}]) == 1
    assert reverify.reverify_exit_code([good], []) == 0
    assert reverify.reverify_exit_code([good], verifier_python_changed=True) == 1


def test_reverify_exits_1_when_every_verifier_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)
    (source / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")

    def boom(*args, **kwargs):
        raise RuntimeError("verifier setup failed")

    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", boom)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    assert reverify.main(_reverify_args(source, tmp_path / "out", tasks, _probe_manifest(tmp_path / "probe"))) == 1


def test_a_reverification_rerun_into_the_same_out_survives_a_read_only_verifier_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)
    out = tmp_path / "out"

    def lock_home(task, workspace, run_dir, attempts=2, marker=None):
        locked = run_dir / "verifier-home" / "cache"
        locked.mkdir(parents=True)
        (locked / "f").write_text("x", encoding="utf-8")
        locked.chmod(0o500)
        return _pass_hidden(task, workspace, run_dir)

    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", lock_home)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    try:
        assert reverify.reverify_row(row, source, out, tasks)["status"] == "success"
        assert reverify.reverify_row(row, source, out, tasks)["status"] == "success"
    finally:
        _unlock_all(out)


def test_a_failed_verify_dir_removal_is_that_rows_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)

    def refuse(path: Path) -> None:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(reverify.track_b, "fresh_dir", refuse)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    new = reverify.reverify_row(row, source, tmp_path / "out", tasks)
    assert new["status"] == "error" and new["error"].startswith("VerifierError: PermissionError")


def test_fresh_dir_removes_a_read_only_tree(tmp_path: Path) -> None:
    target = tmp_path / "verifier-home"
    (target / "locked").mkdir(parents=True)
    (target / "locked" / "f").write_text("x", encoding="utf-8")
    (target / "locked").chmod(0o500)
    try:
        track_b.fresh_dir(target)
    finally:
        if (target / "locked").exists():
            _unlock_all(target)
    assert target.is_dir() and not any(target.iterdir())


def test_a_second_reverification_into_one_out_stops(tmp_path: Path) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "results.jsonl").write_text("", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    held = track_b.lock_dir(out, "held")
    try:
        with pytest.raises(SystemExit, match="another re-verification holds this --out"):
            reverify.main(_reverify_args(source, out, tmp_path, _probe_manifest(tmp_path / "probe")))
    finally:
        os.close(held)
    assert not (out / "scorecard.json").exists()


def test_archive_live_removes_a_read_only_tree_on_the_copy_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live, run_dir = tmp_path / "live", tmp_path / "run"
    (live / "workspace" / "locked").mkdir(parents=True)
    (live / "workspace" / "locked" / "f").write_text("x", encoding="utf-8")
    (live / "workspace" / "locked").chmod(0o500)
    run_dir.mkdir()
    # A stale target from an earlier attempt, read-only too: replaced, not an archive error.
    (run_dir / "workspace" / "old").mkdir(parents=True)
    (run_dir / "workspace" / "old" / "f").write_text("x", encoding="utf-8")
    (run_dir / "workspace" / "old").chmod(0o500)

    def cross_device(*args, **kwargs):
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(track_b.os, "rename", cross_device)
    try:
        record = track_b.archive_live(live, run_dir)
    finally:
        for root in (live, run_dir):
            if root.exists():
                _unlock_all(root)
    assert record["error"] is None
    assert not (live / "workspace").exists()
    assert (run_dir / "workspace" / "locked" / "f").is_file() and not (run_dir / "workspace" / "old").exists()



# --- bounded verifier output --------------------------------------------------------------


def test_verifier_output_is_not_held_in_memory(tmp_path: Path) -> None:
    import sys

    workspace = tmp_path / "ws"
    workspace.mkdir()
    # 150 MiB of subject output in a failing test, which pytest prints back in its report.
    (workspace / "noisy.py").write_text("import sys\nfor _ in range(150):\n    sys.stdout.write('x' * (1 << 20))\n")
    hidden = tmp_path / "task" / "hidden_tests"
    hidden.mkdir(parents=True)
    (hidden / "test_noisy.py").write_text("def test_noisy():\n    import noisy\n    assert False, 'END-MARK'\n")
    # Measured in a fresh child: ru_maxrss is a high-water mark, so in a worker an earlier test
    # had already pushed up, a runner holding the output in memory could show no growth.
    probe = (
        "import json, resource, sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from runner import track_b\n"
        "track_b.BENCH_PYTHON = Path(sys.executable)\n"
        "root = Path(sys.argv[2])\n"
        "task = track_b.Task('t', root / 'task', root / 'ws', root / 'task' / 'hidden_tests', root / 'p', 60, hidden_test_count=1)\n"
        "before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss\n"
        "result = track_b.run_hidden_tests(task, root / 'ws', root / 'run')\n"
        "grown = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before\n"
        "unit = 1 if sys.platform == 'darwin' else 1024\n"  # bytes on macOS, KiB on Linux
        "print(json.dumps({'grown_mib': grown * unit / (1 << 20), 'verdict': result['verdict'],\n"
        "                  'tail': result['attempt_records'][0]['output_tail']}))\n"
    )
    child = subprocess.run([sys.executable, "-c", probe, str(track_b.BENCH), str(tmp_path)],
                           capture_output=True, text=True, timeout=300)
    assert child.returncode == 0, child.stderr[-2000:]
    measured = json.loads(child.stdout.strip().splitlines()[-1])
    assert measured["verdict"] == "fail"
    assert measured["grown_mib"] < 64, f"the runner grew {measured['grown_mib']:.0f} MiB holding verifier output"
    tail = measured["tail"]
    assert len(tail) <= track_b.OUTPUT_TAIL_CHARS and "failed" in tail


def test_output_tail_reads_the_end_of_the_file_and_any_captured_text(tmp_path: Path) -> None:
    path = tmp_path / "out.log"
    path.write_bytes(b"a" * 100_000 + b"THE END")
    assert track_b._output_tail(path).endswith("THE END")
    assert len(track_b._output_tail(path)) == track_b.OUTPUT_TAIL_CHARS
    assert track_b._output_tail(tmp_path / "absent", "captured", None) == "captured"



# --- redaction keeps the session's file times and the terminal log's structure ------------

import subprocess  # noqa: E402
import time as _time  # noqa: E402

SECRET = "sk-test-SECRET-1234567890"


def _retained_with_secret(tmp_path: Path) -> tuple[dict, Path]:
    run_dir = tmp_path / "run"
    workspace = run_dir / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "a.py").write_text("x = 1\n", encoding="utf-8")
    env = track_b.git_env()
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "--no-gpg-sign", "-m", "s"]):
        subprocess.run([*track_b.GIT, *args], cwd=workspace, env=env, check=True)
    (workspace / "notes.txt").write_text("token was " + SECRET + "\n", encoding="utf-8")  # session output
    old = _time.time() - 120
    for path in (workspace / "notes.txt", workspace / "a.py"):
        os.utime(path, (old, old))
    (run_dir / "pty.log").write_text("log\n", encoding="utf-8")
    os.utime(run_dir / "pty.log", (old + 10, old + 10))
    head = subprocess.run([*track_b.GIT, "rev-parse", "HEAD"], cwd=workspace, env=env, capture_output=True, text=True)
    return {"commit": head.stdout.strip()}, run_dir


def test_scan_redaction_keeps_file_times_so_a_later_integrity_check_still_passes(tmp_path: Path) -> None:
    row, run_dir = _retained_with_secret(tmp_path)
    assert reverify.check_integrity(row, run_dir)[0] == []
    before = (run_dir / "workspace" / "notes.txt").stat().st_mtime_ns
    live = tmp_path / "live"
    live.mkdir()
    scan = track_b.isolation_scan([run_dir], live, tmp_path, [SECRET], harness_root=run_dir)
    assert scan["redacted"] == ["run/workspace/notes.txt"]
    assert SECRET not in (run_dir / "workspace" / "notes.txt").read_text(encoding="utf-8")
    assert (run_dir / "workspace" / "notes.txt").stat().st_mtime_ns == before
    assert reverify.check_integrity(row, run_dir)[0] == []


def test_masking_in_place_keeps_file_times(tmp_path: Path) -> None:
    path = tmp_path / "f.txt"
    path.write_text("a " + SECRET + " b", encoding="utf-8")
    os.utime(path, (1_000_000, 1_000_000))
    assert track_b._mask_secrets(path, [SECRET.encode()]) == 1
    assert SECRET not in path.read_text(encoding="utf-8") and path.stat().st_mtime == 1_000_000


def test_split_secret_redaction_keeps_the_log_times_and_every_other_byte(tmp_path: Path) -> None:
    log = tmp_path / "pty.log"
    raw = b"line one\r\nkey: " + SECRET[:8].encode() + b"\x1b[0m\r\n" + SECRET[8:].encode() + b"\r\nlast\n"
    log.write_bytes(raw)
    os.utime(log, (2_000_000, 2_000_000))
    assert track_b.redact_split_secrets(log, [SECRET]) is True
    text = log.read_bytes()
    assert text == raw.replace(SECRET[:8].encode(), b"*" * 8).replace(SECRET[8:].encode(), b"*" * (len(SECRET) - 8))
    assert log.stat().st_mtime == 2_000_000



# --- the session-timeout edge ---------------------------------------------------------------

from test_track_b_gates import _Rig  # noqa: E402


def test_finalise_completion_needs_the_session_alive_for_a_timeout(tmp_path: Path) -> None:
    past = _time.time() - 1
    assert track_b._finalise_completion(tmp_path / "absent", False, past, alive_at_end=True) == (False, True)
    assert track_b._finalise_completion(tmp_path / "absent", False, past, alive_at_end=False) == (False, False)


def test_a_child_that_exits_just_before_the_deadline_is_not_a_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = _Rig(tmp_path, monkeypatch)
    child = rig.child
    real_send = child.send
    die_at: dict[str, float] = {}

    def send(text: str) -> None:
        real_send(text)
        if text.startswith("\x1b[200~"):
            # The runner sleeps 1 s after the paste, then starts the 60 s cap: exit 10 ms before it.
            die_at["t"] = rig.clock.now + 1 + 60 - 0.01

    child.send = send  # type: ignore[method-assign]
    child.isalive = lambda: "t" not in die_at or rig.clock.now < die_at["t"]  # type: ignore[method-assign]
    result = rig.run(timeout=60, task_timeout=60)
    assert result["timed_out"] is False and result["sentinel"] is False



# --- host-path stripping ---------------------------------------------------------------------


def test_a_path_list_naming_a_host_tree_is_stripped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(track_b, "_host_prefixes", lambda: ("/home/op", "/repo"))
    for named in ("/home/op", "/home/op/x", "/home/op:/usr/bin", "/usr/bin:/home/op", "PATH=/repo;x", "'/home/op'"):
        assert track_b._names_host_path(named), named
    for other in ("/home/op2", "/home/operator/x", "/usr/bin", "/repository"):
        assert not track_b._names_host_path(other), other
    assert track_b._strip_host_paths({"PATH": "/home/op:/usr/bin", "keep": "/usr/bin"}) == {"keep": "/usr/bin"}



# --- one verifier ini --------------------------------------------------------------------------


_INI_SECTION = re.compile(r"\[\s*(?:tool:)?pytest\s*\]", re.IGNORECASE)


def _spelled_strings(source: str) -> list[str]:
    """Every string the module spells out, however it is written: any quoting or implicit
    concatenation (one constant), the literal parts of an f-string, and a "+" chain with at
    least one literal piece, folded into one text. A piece nested in a larger one is not
    listed again on its own."""
    import ast

    def fold(node: ast.AST) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(part.value if isinstance(part, ast.Constant) else "\0" for part in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = fold(node.left), fold(node.right)
            if left is not None or right is not None:
                return (left or "\0") + (right or "\0")
        return None

    tree = ast.parse(source)
    nested: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            nested.update((id(node.left), id(node.right)))
        elif isinstance(node, ast.JoinedStr):
            nested.update(id(part) for part in node.values)
    return [text for node in ast.walk(tree) if id(node) not in nested and (text := fold(node)) is not None]


def _ini_definitions(source: str) -> list[str]:
    return [text for text in _spelled_strings(source) if _INI_SECTION.search(text)]


@pytest.mark.parametrize(
    "spelling",
    [
        "X = '[pytest]\\naddopts =\\n'",
        'X = """[pytest]\naddopts =\n"""',
        "X = '[pytest]' '\\naddopts =\\n'",
        "X = '[pyt' + 'est]\\naddopts =\\n'",
        "X = f'[pytest]\\naddopts = {flags}\\n'",
        "X = '[tool:pytest]\\n'",
    ],
    ids=["single-quoted", "triple-quoted", "implicit-concatenation", "plus-chain", "f-string", "setup-cfg-section"],
)
def test_the_ini_guard_sees_every_spelling_of_an_ini(spelling: str) -> None:
    assert len(_ini_definitions(spelling)) == 1
    assert _ini_definitions("X = 'pytest'\nY = '[tool.pytest.ini_options]'") == []


def test_the_verifier_ini_text_has_one_definition(tmp_path: Path) -> None:
    from runner import verdict

    bench = Path(track_b.__file__).resolve().parents[1]
    # The harness code: the runner, the task validator and the external runner (not the task
    # fixtures or hidden tests, which are subject-side, and not these tests).
    harness = sorted(
        [*(bench / "runner").glob("*.py"), *(bench / "tasks").glob("*.py"), *(bench / "external").rglob("*.py")]
    )
    assert harness
    holders = [
        (path.relative_to(bench).as_posix(), text)
        for path in harness
        for text in _ini_definitions(path.read_text(encoding="utf-8"))
    ]
    assert holders == [("runner/verdict.py", verdict.VERIFIER_INI)]
    assert track_b._write_verifier_ini(tmp_path).read_text(encoding="utf-8") == verdict.VERIFIER_INI



def _retried(out: Path) -> list[dict]:
    path = out / "retried.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def _error_run_one(calls: list[tuple[int, str | None]]):
    return _fake_run_one(calls, status="error")


def test_an_interrupted_retry_does_not_revive_the_attempt_it_retired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, one_task: track_b.Task
) -> None:
    """--retry-errors retires an error row (into retried.jsonl) before its job runs; an interrupt
    before that job starts leaves the retired attempt's run.json in place. The next resume must
    re-run the sample, not recover that run.json as a live row, so the attempt is recorded once."""
    out = tmp_path / "out" / "run-x"
    calls: list[tuple[int, str | None]] = []
    monkeypatch.setattr(track_b, "run_one", _error_run_one(calls))
    assert track_b.run_matrix(_matrix(tmp_path, samples=1)) == 1

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt  # the retried job never starts

    monkeypatch.setattr(track_b, "run_one", interrupted)
    with pytest.raises(KeyboardInterrupt):
        track_b.run_matrix(_matrix(tmp_path, samples=1, retry=True))
    assert _rows(out) == [] and len(_retried(out)) == 1

    calls.clear()
    monkeypatch.setattr(track_b, "run_one", _fake_run_one(calls))
    assert track_b.run_matrix(_matrix(tmp_path, samples=1)) == 0
    assert calls == [(1, "replaced/probe/pact/sample-1/attempt-1")]
    assert [(row["status"], row.get("recovered_from_run_json")) for row in _rows(out)] == [("success", None)]
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert len(scorecard["retried_attempts"]) == 1 and scorecard["unmeasured"] == []


def test_a_retire_cut_off_between_its_two_writes_is_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, one_task: track_b.Task
) -> None:
    """A kill after retried.jsonl took the retired row but before results.jsonl was rewritten
    leaves the row in both. The next run finishes the retire: the row leaves results.jsonl and
    is not recorded a second time."""
    out = tmp_path / "out" / "run-x"
    calls: list[tuple[int, str | None]] = []
    monkeypatch.setattr(track_b, "run_one", _error_run_one(calls))
    assert track_b.run_matrix(_matrix(tmp_path, samples=1)) == 1
    [row] = _rows(out)
    (out / "retried.jsonl").write_text(json.dumps({**row, "retried_at": "t"}) + "\n", encoding="utf-8")
    calls.clear()
    monkeypatch.setattr(track_b, "run_one", _fake_run_one(calls))
    assert track_b.run_matrix(_matrix(tmp_path, samples=1, retry=True)) == 0
    assert calls == [(1, "replaced/probe/pact/sample-1/attempt-1")]
    assert [item["status"] for item in _rows(out)] == ["success"]
    assert len(_retried(out)) == 1


def test_a_second_crash_of_a_retried_sample_is_its_own_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, one_task: track_b.Task
) -> None:
    """Two crashes of one sample with one message are two attempts: the second stays a live row
    after a resume, never mistaken for the retired first one."""
    out = tmp_path / "out" / "run-x"
    crashes: list[int] = []

    def crash(task, condition, sample, *args, **kwargs):
        crashes.append(sample)
        raise RuntimeError("boom")

    monkeypatch.setattr(track_b, "run_one", crash)
    assert track_b.run_matrix(_matrix(tmp_path, samples=1)) == 1
    assert track_b.run_matrix(_matrix(tmp_path, samples=1, retry=True)) == 1
    # A plain resume: the second crash is recorded and kept, so nothing is re-run.
    assert track_b.run_matrix(_matrix(tmp_path, samples=1)) == 1
    assert crashes == [1, 1]
    assert [row["status"] for row in _rows(out)] == ["error"]
    assert len(_retried(out)) == 1


@pytest.mark.parametrize("name", ["results.jsonl", "retried.jsonl"])
def test_a_row_is_never_appended_onto_a_line_cut_off_mid_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, one_task: track_b.Task, name: str
) -> None:
    out = tmp_path / "out" / "run-x"
    calls: list[tuple[int, str | None]] = []
    monkeypatch.setattr(track_b, "run_one", _error_run_one(calls))
    assert track_b.run_matrix(_matrix(tmp_path, samples=1)) == 1
    # A crashed job's row has no run.json, so a cut-off copy of it cannot be recovered.
    with (out / name).open("a", encoding="utf-8") as fh:
        fh.write('{"task": "probe", "condition": "pact", "sa')
    monkeypatch.setattr(track_b, "run_one", _fake_run_one(calls))
    # results.jsonl: a plain resume adding a sample (nothing else rewrites the file); retried.jsonl:
    # a retry, the only run that adds to it.
    assert track_b.run_matrix(_matrix(tmp_path, samples=2, retry=name == "retried.jsonl")) == 0
    for path in (out / "results.jsonl", out / "retried.jsonl"):
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        assert text.endswith("\n") and all(json.loads(line) for line in text.splitlines()), path
    # The next resume reads both files whole.
    assert track_b.run_matrix(_matrix(tmp_path, samples=2)) == 0



@pytest.mark.parametrize(
    ("flag", "value", "message"),
    [
        ("jobs", 0, "--jobs must be a positive integer"),
        ("samples", 0, "--samples must be a positive integer"),
        ("timeout", 0, "--timeout must be a positive integer"),
        ("run_id", "../escape", "--run-id '../escape' must be one plain path component"),
        ("run_id", "a/b", "must be one plain path component"),
    ],
)
def test_matrix_arguments_are_refused_before_anything_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, one_task: track_b.Task, flag: str, value: object, message: str
) -> None:
    """A retry of an error row with a bad argument: the refusal comes before retried.jsonl or
    results.jsonl is touched, so the error row is neither retired nor left to a plain resume."""
    out = tmp_path / "out" / "run-x"
    calls: list[tuple[int, str | None]] = []
    monkeypatch.setattr(track_b, "run_one", _error_run_one(calls))
    assert track_b.run_matrix(_matrix(tmp_path, samples=1)) == 1
    before = (out / "results.jsonl").read_bytes()
    args = _matrix(tmp_path, samples=1, retry=True)
    setattr(args, flag, value)
    with pytest.raises(SystemExit, match=re.escape(message)):
        track_b.run_matrix(args)
    assert (out / "results.jsonl").read_bytes() == before
    assert not (out / "retried.jsonl").exists()
    assert not (tmp_path / "escape").exists() and not (tmp_path / "out" / "a").exists()


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--jobs", "0"], "--jobs must be at least 1"),
        (["--derived-session-cap", "0"], "--derived-session-cap must be at least 1"),
        (["--caveats-file", "MISSING"], "No such file"),
        (["--caveats-file", "BAD"], "expected a JSON list of strings"),
    ],
)
def test_reverify_checks_every_argument_before_out_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: list[str], message: str
) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)
    (source / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    (tmp_path / "bad.json").write_text('{"not": "a list"}', encoding="utf-8")
    extra = [{"MISSING": str(tmp_path / "missing.json"), "BAD": str(tmp_path / "bad.json")}.get(item, item) for item in extra]
    ran: list[object] = []
    monkeypatch.setattr(reverify, "reverify_row", lambda *args: ran.append(args))
    out = tmp_path / "out"
    with pytest.raises(SystemExit, match=message):
        reverify.main(_reverify_args(source, out, tasks, _probe_manifest(tmp_path / "probe")) + extra)
    assert not out.exists() and ran == []



@pytest.mark.parametrize(("capped", "recorded"), [(0, False), (1, False), (2, True)])
def test_reverify_says_the_session_cap_is_recorded_only_when_every_row_records_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capped: int, recorded: bool
) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)
    rows = [{**row, "sample": 1}, {**row, "sample": 2}]
    for item in rows[:capped]:
        item["session_timeout_seconds"] = 1800
    (source / "results.jsonl").write_text("".join(json.dumps(item) + "\n" for item in rows), encoding="utf-8")
    monkeypatch.setattr(reverify, "reverify_row", lambda item, *args: {
        **item, "original": {"status": item["status"], "hidden_rc": 0, "hidden_passed": True, "harness": None},
        "integrity": {"passed": True, "failures": [], "untracked": []}, "hidden": {"passed": True}, "error": None})
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    out = tmp_path / "out"
    reverify.main(_reverify_args(source, out, tasks, _probe_manifest(tmp_path / "probe"), samples=2)
                  + ["--derived-session-cap", "1800"])
    session = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))["derivation"]["caps"]["session"]
    assert session["recorded"] is recorded
    if not recorded:
        assert session["derived_seconds"] == 1800
        assert session["evidence"].startswith("no raw row" if capped == 0 else f"{capped} of 2 raw rows")



def test_reverify_leaves_no_verify_tree_from_an_earlier_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """--out reused: the earlier run's verify/ trees, for a row that now fails integrity and for
    a row the source no longer holds, are gone before this run writes its own."""
    row, source, tasks = _reverify_fixture(tmp_path)
    (source / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    out = tmp_path / "out"
    stale = out / "verify" / "t" / "solo" / "sample-1" / "verifier" / "junit-attempt-1.xml"
    gone_row = out / "verify" / "t" / "solo" / "sample-9" / "old.txt"
    for path in (stale, gone_row):
        path.parent.mkdir(parents=True)
        path.write_text("an earlier verdict", encoding="utf-8")
    monkeypatch.setattr(reverify, "check_integrity", lambda row, run_dir: (["HEAD moved"], []))
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    reverify.main(_reverify_args(source, out, tasks, _probe_manifest(tmp_path / "probe")))
    assert not stale.exists() and not gone_row.exists()
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["derivation"]["verify_redaction"] == {"redacted": 0, "failed": []}



def test_reverify_exits_1_when_a_verify_file_could_not_be_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row, source, tasks = _reverify_fixture(tmp_path)
    (source / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    monkeypatch.setattr(reverify.track_b, "run_hidden_tests", _pass_hidden)
    monkeypatch.setattr(reverify.track_b, "sweep_run_processes", lambda marker, roots: [])
    monkeypatch.setattr(reverify.track_b, "harness_provenance", lambda *args, **kwargs: {})
    args = _reverify_args(source, tmp_path / "out", tasks, _probe_manifest(tmp_path / "probe"))
    assert reverify.main(args) == 0
    monkeypatch.setattr(reverify.track_b, "redact_tree", lambda roots, secrets: ([], [{"path": "verify/x", "error": "OSError"}]))
    assert reverify.main(args) == 1
