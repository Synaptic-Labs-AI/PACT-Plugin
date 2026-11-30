"""Mutation-proof pins for the Track B verdict gate and for run_one / run_matrix wiring.

Each test names the clause or call it pins; deleting or inverting that clause reds the test.
The verdict tests run a real pytest child through the production run_hidden_tests; the run_one
tests drive the real run_one with a fake pexpect child and a fake clock.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import types
from pathlib import Path

import pytest

from runner import track_b


def _task(root: Path, hidden_body: str, timeout_seconds: int = 60) -> track_b.Task:
    (root / "fixture").mkdir(parents=True)
    (root / "fixture" / "file.txt").write_text("x\n", encoding="utf-8")
    (root / "hidden_tests").mkdir()
    (root / "hidden_tests" / "test_hidden.py").write_text(hidden_body, encoding="utf-8")
    (root / "prompt.md").write_text("Do the thing.\n", encoding="utf-8")
    return track_b.Task(
        id="probe",
        directory=root,
        fixture=root / "fixture",
        hidden_tests=root / "hidden_tests",
        prompt=root / "prompt.md",
        timeout_seconds=timeout_seconds,
        hidden_test_count=1,
    )


# --- the verdict gate: rc 0 AND >=1 passed AND 0 skipped AND 0 xfailed ------------------

PASS_AND_SKIP = (
    "import pytest\n\ndef test_a():\n    pass\n\n@pytest.mark.skip(reason='s')\ndef test_b():\n    pass\n"
)
ALL_XFAIL = "import pytest\n\n@pytest.mark.xfail(strict=False)\ndef test_a():\n    assert 0\n"
# Subject code calling pytest.xfail() on an unfinished path: one real pass beside it.
PASS_AND_XFAIL = "import pytest\n\ndef test_a():\n    pass\n\ndef test_b():\n    pytest.xfail('unfinished')\n"
ONE_PASS = "def test_a():\n    pass\n"


@pytest.mark.parametrize(
    ("body", "expected", "counts"),
    [
        # Only the "0 skipped" clause rejects this: rc 0 and one test passed.
        (PASS_AND_SKIP, False, {"passed": 1, "failed": 0, "skipped": 1, "xfailed": 0}),
        # Rejected by ">=1 passed" and "0 xfailed"; ">=1 passed" alone is pinned by
        # test_is_pass_needs_every_clause (empty counts).
        (ALL_XFAIL, False, {"passed": 0, "failed": 0, "skipped": 0, "xfailed": 1}),
        # Only the "0 xfailed" clause rejects this: rc 0, one passed, nothing skipped or failed.
        (PASS_AND_XFAIL, False, {"passed": 1, "failed": 0, "skipped": 0, "xfailed": 1}),
        # Control: the gate is not simply closed.
        (ONE_PASS, True, {"passed": 1, "failed": 0, "skipped": 0, "xfailed": 0}),
    ],
    ids=["pass-and-skip", "all-xfail", "pass-and-xfail", "one-pass"],
)
def test_each_clause_of_the_verdict_gate_decides_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, expected: bool, counts: dict[str, int]
) -> None:
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    result = track_b.run_hidden_tests(_task(tmp_path / "task", body), workspace, tmp_path / "run")
    assert result["rc"] == 0
    assert result["counts"] == counts
    assert result["passed"] is expected


# --- run_one wiring, through a fake pexpect child ---------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Timeout(Exception):
    pass


class _Eof(Exception):
    pass


class _Child:
    """The pexpect surface run_one uses, scripted per test.

    screens: indexes expect() returns in order (anything past the list is TIMEOUT).
    outputs: strings read_nonblocking returns in order before it starts timing out.
    sentinel_at: write the sentinel when the fake clock reaches this time (None: never).
    sentinel_text: what the subject writes there; sentinel_dir / sentinel_link: make it a
    directory, or a symlink to a file holding sentinel_text, instead.
    The sentinel path is read from the pasted prompt, the only place the agent learns it, so
    the rig follows the runner wherever it puts the file.
    """

    def __init__(
        self,
        clock: _Clock,
        *,
        sentinel_text: str = "DONE\n",
        sentinel_dir: bool = False,
        sentinel_link: bool = False,
        screens: list[int] | None = None,
        outputs: list[str] | None = None,
        sentinel_at: float | None = None,
        alive: bool = True,
    ) -> None:
        self.clock = clock
        self.sentinel: Path | None = None
        self.sentinel_text = sentinel_text
        self.sentinel_dir = sentinel_dir
        self.sentinel_link = sentinel_link
        self.screens = list(screens or [])
        self.outputs = list(outputs or [])
        self.sentinel_at = sentinel_at
        self.alive = alive
        self.logfile = None
        self.pid = 424242
        self.sent: list[str] = []
        self.events: list[str] = []
        # exitstatus is set only by wait(), as pexpect sets it only once the child is reaped.
        self.exitstatus: int | None = None
        self.signalstatus: int | None = None

    def write_sentinel(self) -> None:
        assert self.sentinel is not None, "the prompt never named a sentinel path"
        if self.sentinel_dir:
            self.sentinel.mkdir()
        elif self.sentinel_link:
            target = self.sentinel.parent / "elsewhere.txt"
            target.write_text(self.sentinel_text, encoding="utf-8")
            self.sentinel.symlink_to(target)
        else:
            self.sentinel.write_text(self.sentinel_text, encoding="utf-8")

    def _tick(self) -> None:
        if (
            self.sentinel_at is not None
            and self.sentinel is not None
            and self.clock.now >= self.sentinel_at
            and not self.sentinel.exists()
        ):
            self.write_sentinel()

    def expect(self, patterns: list[object], timeout: float | None = None) -> int:
        return self.screens.pop(0) if self.screens else len(patterns) - 1

    def send(self, text: str) -> None:
        self.sent.append(text)
        if text.startswith("\x1b[200~"):
            match = re.search(r"write exactly DONE to the absolute path (/\S+) and then stop", text)
            assert match, "the pasted prompt names no absolute sentinel path"
            named = Path(match.group(1))
            # spawn already placed it in the job's private directory; the prompt must agree.
            assert self.sentinel is None or named == self.sentinel, (named, self.sentinel)
            self.sentinel = named

    def sendline(self, text: str) -> None:
        self.sent.append(text + "\n")

    def sendcontrol(self, key: str) -> None:
        self.sent.append(f"^{key}")

    def isalive(self) -> bool:
        return self.alive

    def read_nonblocking(self, size: int = 65536, timeout: float = 0.5) -> str:
        self.clock.now += 1.0
        self._tick()
        if self.outputs:
            return self.outputs.pop(0)
        raise _Timeout()

    def close(self, force: bool = False) -> None:
        self.events.append("close")

    def wait(self) -> None:
        self.events.append("wait")
        self.exitstatus = 3


def _probe(root: Path) -> Path:
    probe = root / "probe"
    (probe / "config").mkdir(parents=True)
    (probe / "config" / "settings.json").write_text('{"env": {}}', encoding="utf-8")
    token = root / "token"
    token.write_text("test-token\n", encoding="utf-8")
    (probe / "manifest.json").write_text(
        json.dumps({"provider": {"token_file": str(token), "base_url": "https://example.invalid"}}),
        encoding="utf-8",
    )
    return probe


class _Rig:
    """run_one with a fake child, a fake clock, a recorded _kill_session and a stub verifier."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **child: object) -> None:
        self.tmp = tmp_path
        self.clock = _Clock()
        self.out_root = tmp_path / "out"
        self.run_dir = self.out_root / "run-1" / "probe" / "solo" / "sample-1"
        self.child = _Child(self.clock, **child)  # type: ignore[arg-type]
        self.calls: list[tuple[str, object]] = []
        module = types.ModuleType("pexpect")

        def spawn(*args: object, **kwargs: object) -> _Child:
            # The sentinel lives in the job's private directory, the parent of the subject HOME.
            self.child.sentinel = Path(kwargs["env"]["HOME"]).parent / "DONE"  # type: ignore[index]
            return self.child

        module.spawn = spawn  # type: ignore[attr-defined]
        module.TIMEOUT = _Timeout  # type: ignore[attr-defined]
        module.EOF = _Eof  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "pexpect", module)
        monkeypatch.setattr(track_b, "time", self.clock)
        monkeypatch.setattr(track_b, "_kill_session", lambda pid: self.calls.append(("kill", pid)))
        monkeypatch.setattr(
            track_b, "sweep_run_processes", lambda marker, roots, *a, **k: self.calls.append(("sweep", None)) or []
        )

        def hidden(*args: object, **kwargs: object) -> dict[str, object]:
            self.calls.append(("hidden", None))
            return {"passed": True, "verdict": "pass", "attempts": 1, "rc": 0, "counts": {}, "output_tail": ""}

        monkeypatch.setattr(track_b, "run_hidden_tests", hidden)

    def run(self, timeout: int = 60, task_timeout: int = 60) -> dict[str, object]:
        task = _task(self.tmp / "task", ONE_PASS, timeout_seconds=task_timeout)
        return track_b.run_one(task, "solo", 1, "run-1", _probe(self.tmp), self.out_root, self.tmp / "temp", timeout)


def test_run_one_kills_the_session_group_before_verifying(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(tmp_path, monkeypatch, sentinel_at=1050.0)
    rig.run()
    assert ("kill", rig.child.pid) in rig.calls
    # The session group dies first, then the sweep catches what left the group, and only then
    # do the hidden tests read the workspace; a second sweep catches what the verifier left.
    assert [name for name, _ in rig.calls] == ["kill", "sweep", "hidden", "sweep"]


def test_run_one_reads_exit_status_after_the_child_is_reaped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(tmp_path, monkeypatch, sentinel_at=1050.0)
    result = rig.run()
    assert rig.child.events[:2] == ["close", "wait"]
    assert result["exit_code"] == 3


def test_run_one_rereads_the_sentinel_after_the_wait_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # DONE lands during the loop's last read, after its last sentinel check and at the
    # deadline, so only the re-read after the loop can see it.
    rig = _Rig(tmp_path, monkeypatch, alive=True)
    cap = 5
    paste: list[float] = []
    real_send = rig.child.send
    real_read = rig.child.read_nonblocking

    def send(text: str) -> None:
        real_send(text)
        if text.startswith("\x1b[200~"):
            paste.append(rig.clock.now)

    def read_nonblocking(size: int = 65536, timeout: float = 0.5) -> str:
        try:
            return real_read(size, timeout)
        finally:
            # prompt_sent is the paste time plus run_one's 1 s pause before Enter.
            sentinel = rig.child.sentinel
            if paste and sentinel is not None and rig.clock.now >= paste[0] + 1 + cap and not sentinel.exists():
                rig.child.write_sentinel()

    rig.child.send = send  # type: ignore[method-assign]
    rig.child.read_nonblocking = read_nonblocking  # type: ignore[method-assign]
    result = rig.run(timeout=cap, task_timeout=60)
    assert (result["sentinel"], result["timed_out"], result["status"]) == (True, False, "success")


def test_run_one_caps_the_session_at_the_task_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(tmp_path, monkeypatch, alive=True)
    result = rig.run(timeout=10_000, task_timeout=30)
    assert result["session_timeout_seconds"] == 30
    assert result["timed_out"] is True
    # The wait loop stopped at the task cap, not the much larger --timeout.
    assert result["elapsed_seconds"] < 1000
    rig2 = _Rig(tmp_path / "second", monkeypatch, alive=True)
    assert rig2.run(timeout=20, task_timeout=30)["session_timeout_seconds"] == 20


def test_run_one_records_a_missing_startup_screen_loudly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(tmp_path, monkeypatch, sentinel_at=1050.0)
    result = rig.run()
    assert result["startup"]["matched_expected_screen"] is False
    assert "no expected startup screen" in result["startup"]["error"]
    seen = _Rig(tmp_path / "seen", monkeypatch, sentinel_at=1100.0, screens=[3])
    assert "error" not in seen.run()["startup"]


def test_run_one_clears_the_startup_screens_it_expects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # screens = ["WARNING", "continue", "folder", "effort"]: WARNING needs Down then Enter,
    # folder needs Tab then Enter, and "effort" ends the startup loop.
    rig = _Rig(tmp_path, monkeypatch, sentinel_at=1200.0, screens=[0, 2, 3])
    result = rig.run()
    assert result["screens_cleared"] == ["WARNING", "folder", "effort"]
    assert rig.child.sent[:4] == ["\x1b[B", "\r", "\t", "\r"]


def test_run_one_answers_a_permission_prompt_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = _Rig(
        tmp_path,
        monkeypatch,
        sentinel_at=1200.0,
        # Output keeps arriving after the prompt, well past the 3 s debounce, so a tail that
        # still held the answered prompt would be answered again.
        outputs=["working", "Do you want to proceed?", "still working", "a", "b", "c", "d"],
    )
    result = rig.run()
    assert result["auto_approvals"] == 1
    assert rig.child.sent.count("1\r") == 1


def test_run_one_drains_the_terminal_without_pausing_between_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A pause between reads lets the terminal buffer fill while output is pending, and the CLI
    # then blocks on its writes: the session wait loop reads back to back until a read times out.
    rig = _Rig(tmp_path, monkeypatch, sentinel_at=1040.0, outputs=[f"chunk {n}" for n in range(20)])
    events: list[str] = []
    real_read = rig.child.read_nonblocking
    real_sleep = rig.clock.sleep
    real_send = rig.child.send

    def read_nonblocking(size: int = 65536, timeout: float = 0.5) -> str:
        events.append("read")
        return real_read(size, timeout)

    def sleep(seconds: float) -> None:
        events.append("sleep")
        real_sleep(seconds)

    def send(text: str) -> None:
        events.append("send")
        real_send(text)

    rig.child.read_nonblocking = read_nonblocking  # type: ignore[method-assign]
    rig.clock.sleep = sleep  # type: ignore[method-assign]
    rig.child.send = send  # type: ignore[method-assign]
    result = rig.run()
    # The wait loop is everything from the Enter after the paste up to the first post-loop sleep
    # (the quiet window reads without sleeping, then the Ctrl-C pause sleeps).
    start = max(index for index, event in enumerate(events) if event == "send" and index < events.index("read")) + 1
    loop = events[start:events.index("sleep", start)]
    assert loop.count("read") >= 20, loop
    assert result["sentinel"] is True


@pytest.mark.parametrize(
    ("kind", "text", "completed"),
    [
        ("file", "DONE\n", True),
        ("file", "  DONE \n\n", True),
        ("file", "", False),
        ("file", "done\n", False),
        ("file", "DONE now\n", False),
        ("file", "NOT DONE\n", False),
        ("dir", "", False),
        # A link to a file that reads DONE is not a regular file at the path.
        ("symlink", "DONE\n", False),
    ],
    ids=["done", "done-padded", "empty", "lowercase", "trailing-words", "not-done", "directory", "symlink"],
)
def test_completion_is_a_regular_file_reading_exactly_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, text: str, completed: bool
) -> None:
    # The prompt asks for exactly DONE; anything else at the path is not a completion, so a
    # live subject that writes it runs on to the session cap.
    rig = _Rig(
        tmp_path,
        monkeypatch,
        sentinel_at=1050.0,
        sentinel_text=text,
        sentinel_dir=(kind == "dir"),
        sentinel_link=(kind == "symlink"),
    )
    result = rig.run(timeout=200)
    assert result["sentinel"] is completed
    assert result["completed"] is completed
    assert result["status"] == ("success" if completed else "timeout")


def test_prompt_tells_the_agent_the_exact_completion_contract(tmp_path: Path) -> None:
    task = _task(tmp_path / "task", ONE_PASS)
    sentinel = tmp_path / "elsewhere" / "DONE"
    prompt = track_b.build_prompt(task, sentinel)
    assert prompt.startswith("Do the thing.")
    assert f"write exactly DONE to the absolute path {sentinel} and then stop" in prompt


# --- run_matrix wiring -------------------------------------------------------------------


def test_run_matrix_refuses_to_resume_with_a_different_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out" / "run-x"
    out.mkdir(parents=True)
    row = {"task": "probe", "condition": "pact", "sample": 1, "status": "success", "model": "old-model"}
    (out / "results.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    task = _task(tmp_path / "task", ONE_PASS)
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [task])
    monkeypatch.setattr(track_b, "run_one", lambda *args, **kwargs: pytest.fail("run_one must not run"))
    args = argparse.Namespace(
        tasks=None,
        conditions="pact",
        samples=2,
        run_id="run-x",
        out=str(tmp_path / "out"),
        probe=str(tmp_path / "probe-absent"),
        jobs=1,
        timeout=1,
        model="new-model",
        dry_run=False,
        retry_errors=False,
        temp_root=str(tmp_path / "temp"),
    )
    with pytest.raises(SystemExit, match="refusing to resume"):
        track_b.run_matrix(args)
