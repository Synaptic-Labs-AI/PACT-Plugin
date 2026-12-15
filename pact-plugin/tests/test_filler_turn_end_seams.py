"""Seams and boundaries of the filler gate's lead turn end.

The watcher seam runs the real pact_wait.py as the lock holder and the real
wait_filler_gate.py as the reader, with CLAUDE_CONFIG_DIR set and with it
unset (HOME pointed at a temporary directory). The other arms pin the
transcript guards, the lock-scan and inert-class caps at their exact
boundaries, and the parsing of a partial last transcript line.
"""

from __future__ import annotations

import fcntl
import glob
import importlib.util
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from helpers import CHILD_PYTHON

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
SESSION = "seam-session-1"
LEAD = "PACT:pact-orchestrator"
_SCRUBBED = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID")


def _turn_scope():
    spec = importlib.util.spec_from_file_location(
        "_seam_turn_scope", HOOKS / "shared" / "turn_scope.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- the real watcher and the real gate --------------------------------------


def _env(home: Path, config: "Path | None") -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED}
    env["HOME"] = str(home)
    if config is not None:
        env["CLAUDE_CONFIG_DIR"] = str(config)
    env["CLAUDE_CODE_SESSION_ID"] = SESSION
    return env


def _held_by_a_watcher(lock: str) -> bool:
    """The record names SESSION and another process holds the flock."""
    try:
        with open(lock, "rb") as handle:
            record = json.loads(handle.read(256) or b"{}")
            if record.get("session") != SESSION:
                return False
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            return False
    except (OSError, ValueError):
        return False


@pytest.fixture
def armed(tmp_path, request):
    """A real pact_wait watcher armed by SESSION; yields the gate's env.
    The parameter is "set" (CLAUDE_CONFIG_DIR names the root) or "unset"
    (the root is HOME/.claude, the default install)."""
    home = tmp_path / "home"
    home.mkdir()
    root = home / ".claude"
    env = _env(home, root if request.param == "set" else None)
    tasks = tmp_path / "tasks"
    (tasks / "team-a").mkdir(parents=True)
    (tasks / "team-a" / "7.json").write_text(
        json.dumps({"id": "7", "status": "in_progress", "metadata": {}}),
        encoding="utf-8",
    )
    watcher = subprocess.Popen(
        [
            CHILD_PYTHON, str(HOOKS / "pact_wait.py"), "--team", "team-a",
            "--task", "7", "--predicate", "handoff",
            "--tasks-base-dir", str(tasks), "--deadline", "120",
        ],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        pattern = str(root / "pact-filler-state" / "wait-*.lock")
        deadline = time.monotonic() + 30
        while not any(_held_by_a_watcher(lock) for lock in glob.glob(pattern)):
            assert watcher.poll() is None, watcher.communicate()
            assert time.monotonic() < deadline, "the watcher never held its lock"
            time.sleep(0.05)
        yield env
    finally:
        watcher.terminate()
        watcher.communicate(timeout=60)


def _gate(env: dict, agent_type: str = LEAD) -> subprocess.CompletedProcess:
    frame = {
        "hook_event_name": "PreToolUse",
        "session_id": SESSION,
        "tool_name": "Bash",
        "tool_input": {"command": "true"},
        "agent_type": agent_type,
    }
    return subprocess.run(
        [CHILD_PYTHON, str(HOOKS / "wait_filler_gate.py")],
        input=json.dumps(frame), capture_output=True, text=True, env=env,
        timeout=60, check=False,
    )


@pytest.mark.parametrize("armed", ["set", "unset"], indirect=True)
def test_a_real_watcher_of_this_session_ends_the_lead_turn(armed):
    proc = _gate(armed)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["continue"] is False
    assert out["stopReason"].startswith("PACT-WAIT-END:")
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("armed", ["set"], indirect=True)
def test_a_real_watcher_never_ends_a_teammate_turn(armed):
    """Matched negative: the same live watcher, a teammate frame."""
    proc = _gate(armed, agent_type="pact-backend-coder")
    assert proc.returncode == 2, proc.stderr
    assert "continue" not in json.loads(proc.stdout)


def test_wait_filler_gate_is_classed_on_its_silent_seams():
    """A broken lock or transcript seam turns END-W and END-R into a plain
    deny with no error, so the hook needs a live probe as well as L2."""
    from shared.hook_infra_classifier import L3_LIVE_PROBE_HOOKS, SEAM_DEPENDENT_HOOKS

    assert "wait_filler_gate" in SEAM_DEPENDENT_HOOKS
    assert "wait_filler_gate" in L3_LIVE_PROBE_HOOKS


# --- transcript guards ---------------------------------------------------------


def _line(uuid: str, content, **extra) -> bytes:
    entry = {"type": "user", "uuid": uuid, "message": {"role": "user", "content": content}}
    entry.update(extra)
    return json.dumps(entry).encode() + b"\n"


OPENER = _line("opener", "Another Claude session sent a message")


@pytest.mark.parametrize("newest", [
    _line("sidechain", "a subagent prompt", isSidechain=True),
    _line("compact-summary", "This session is being continued", isCompactSummary=True),
    # Text content with a toolUseResult key: only that key tells it from a
    # prompt.
    _line("tool-result-as-text", "command output", toolUseResult={"stdout": ""}),
])
def test_a_line_that_does_not_open_a_turn_is_passed_over(newest):
    assert _turn_scope().turn_opener(OPENER + newest) == "opener"


def test_the_guarded_shapes_open_a_turn_without_their_marker():
    """Positive control: each guarded line opens a turn once its marker is
    gone, so the arm above is decided by the guard alone."""
    turn_scope = _turn_scope()
    assert turn_scope.turn_opener(OPENER + _line("plain", "a subagent prompt")) == "plain"
    assert turn_scope.turn_opener(OPENER + _line("text", "command output")) == "text"


def test_a_partial_last_line_is_skipped_for_the_opener_before_it():
    partial = _line("being-written", "Another Claude session sent")[:30]
    assert b'"user"' in partial
    assert _turn_scope().turn_opener(OPENER + partial) == "opener"


def test_a_truncated_first_line_is_skipped():
    head = _line("cut", "Another Claude session sent")[20:]
    assert _turn_scope().turn_opener(head + OPENER) == "opener"


# --- caps at their exact boundaries --------------------------------------------


def test_the_lock_scan_still_reads_the_lock_at_the_limit(tmp_path, monkeypatch):
    """With LOCK_SCAN_LIMIT=1 and one held lock of this session, the one lock
    scanned is the limit itself and is read."""
    turn_scope = _turn_scope()
    lock = tmp_path / ("wait-" + "a" * 64 + ".lock")
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        record = {"pid": 1, "locked_at": "x", "until": int(time.time()) + 600, "session": SESSION}
        os.write(fd, json.dumps(record).encode())
        holder = subprocess.Popen(
            [CHILD_PYTHON, "-c",
             "import fcntl, os, sys; fd = os.open(sys.argv[1], os.O_RDWR); "
             "fcntl.flock(fd, fcntl.LOCK_EX); print('held', flush=True); sys.stdin.read()",
             str(lock)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        try:
            assert holder.stdout.readline().strip() == "held"
            monkeypatch.setattr(turn_scope, "LOCK_SCAN_LIMIT", 1)
            assert turn_scope.live_session_watcher(str(tmp_path), SESSION) is True
            monkeypatch.setattr(turn_scope, "LOCK_SCAN_LIMIT", 0)
            assert turn_scope.live_session_watcher(str(tmp_path), SESSION) is False
        finally:
            holder.stdin.close()
            holder.wait(timeout=30)
    finally:
        os.close(fd)


def test_the_lock_scan_limit_is_256():
    assert _turn_scope().LOCK_SCAN_LIMIT == 256


@pytest.mark.parametrize("length, inert", [(4096, True), (4097, False)])
def test_the_inert_byte_cap_boundary(length, inert):
    import wait_filler_gate

    command = "echo " + "a" * (length - len("echo "))
    assert len(command) == length
    assert wait_filler_gate._is_inert_command(command) is inert
