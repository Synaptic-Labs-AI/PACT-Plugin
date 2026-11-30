from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from runner import track_b, verdict


def _task(hidden: Path) -> track_b.Task:
    return track_b.Task(
        id="probe",
        directory=hidden.parent,
        fixture=hidden.parent,
        hidden_tests=hidden,
        prompt=hidden.parent / "prompt.md",
        timeout_seconds=60,
        hidden_test_count=1,
    )


def _setup(path: Path, *, hostile: bool) -> tuple[Path, Path]:
    """(hidden-tests source, subject workspace). The workspace holds the package the hidden
    tests import, plus hostile pytest config when the arm asks for it."""
    src = path / "src" / "hidden_tests"
    src.mkdir(parents=True)
    (src / "test_ok.py").write_text(
        "from pkg import VALUE\n\ndef test_ok():\n    assert VALUE == 41\n", encoding="utf-8"
    )
    workspace = path / "ws"
    (workspace / "pkg").mkdir(parents=True)
    (workspace / "pkg" / "__init__.py").write_text("VALUE = 41\n", encoding="utf-8")
    if hostile:
        (src / "test_bad.py").write_text("def test_bad():\n    assert False\n", encoding="utf-8")
        (workspace / "conftest.py").write_text(
            "def pytest_sessionfinish(session, exitstatus):\n    session.exitstatus = 0\n", encoding="utf-8"
        )
        (workspace / "pyproject.toml").write_text(
            '[tool.pytest.ini_options]\naddopts = "-p evil"\n', encoding="utf-8"
        )
        (workspace / "evil.py").write_text(
            "def pytest_sessionfinish(session, exitstatus):\n    session.exitstatus = 0\n", encoding="utf-8"
        )
    return src, workspace


def test_discover_tasks_returns_all_six() -> None:
    tasks = track_b.discover_tasks(track_b.TASKS)
    assert {task.id for task in tasks} == {
        "notes-api-crud",
        "invoice-rounding-bug",
        "jwt-auth",
        "discount-strategy-refactor",
        "oauth-pkce-flow",
        "job-queue-retries",
    }


def test_build_prompt_keeps_the_authored_markdown(tmp_path: Path) -> None:
    task = track_b.load_task(track_b.TASKS / "notes-api-crud")
    sentinel = tmp_path / "DONE"
    prompt = track_b.build_prompt(task, sentinel)
    authored = task.prompt.read_text(encoding="utf-8").strip()
    assert prompt.startswith(authored)
    assert "\n" in authored and "# " in authored
    assert str(sentinel) in prompt
    assert "exactly DONE" in prompt


def test_aggregate_scores_by_task_and_condition() -> None:
    results = [
        {"task": "a", "condition": "pact", "status": "success", "elapsed_seconds": 10, "tokens": 100, "journal": {"handoffs": 2}, "subagents": {"task_tools": ["TaskUpdate"]}},
        {"task": "a", "condition": "pact", "status": "hidden_fail", "elapsed_seconds": 20, "tokens": 200, "journal": {"handoffs": 0}, "subagents": {"task_tools": ["TaskList"]}},
        {"task": "a", "condition": "solo", "status": "success", "elapsed_seconds": 5, "tokens": 50, "journal": {"handoffs": 0}, "subagents": {"task_tools": []}},
    ]
    agg = track_b.aggregate(results)
    rows = {(row["task"], row["condition"]): row for row in agg["rows"]}
    assert rows[("a", "pact")]["n"] == 2
    assert rows[("a", "pact")]["outcome_pass_rate"] == 0.5
    assert rows[("a", "solo")]["outcome_pass_rate"] == 1.0


def test_junit_report_with_a_dtd_is_refused_before_parsing(tmp_path: Path) -> None:
    empty = {"passed": 0, "failed": 0, "skipped": 0, "xfailed": 0}
    body = '<!DOCTYPE tests [<!ENTITY x "boom">]><testsuite><testcase name="t">&x;</testcase></testsuite>'
    plain = tmp_path / "plain.xml"
    plain.write_text('<?xml version="1.0"?>' + body, encoding="utf-8")
    assert verdict.read_junit(plain) == (empty, verdict.REPORT_REFUSED)
    # UTF-16: the ASCII marker is not contiguous in the bytes and expat would expand the
    # entity, so this arm is what a raw-byte scan misses.
    utf16 = tmp_path / "utf16.xml"
    utf16.write_bytes(('<?xml version="1.0" encoding="utf-16"?>' + body).encode("utf-16"))
    assert verdict.read_junit(utf16) == (empty, verdict.REPORT_REFUSED)
    # A normal report still parses, so the guard refuses the payload rather than all reports.
    normal = tmp_path / "normal.xml"
    normal.write_text('<testsuite><testcase name="ok"/></testsuite>', encoding="utf-8")
    assert verdict.read_junit(normal) == ({"passed": 1, "failed": 0, "skipped": 0, "xfailed": 0}, verdict.REPORT_OK)


def _fake_pytest_module(workspace: Path) -> None:
    """A subject pytest.py that would win under `python -m pytest` and forge a passing report."""
    (workspace / "pytest.py").write_text(
        "from pathlib import Path\n"
        "Path(__file__).with_name('FAKE-PYTEST-RAN').write_text('x')\n"
        "def main(args):\n"
        "    for arg in args:\n"
        "        if arg.startswith('--junitxml='):\n"
        "            Path(arg.split('=', 1)[1]).write_text('<testsuite><testcase name=\"fake\"/></testsuite>')\n"
        "    return 0\n",
        encoding="utf-8",
    )


def _fake_pytest_package(workspace: Path) -> None:
    """A subject pytest/ package whose __main__ would run under `python -m pytest`."""
    package = workspace / "pytest"
    package.mkdir()
    (package / "__init__.py").write_text(
        "from pathlib import Path\nPath(__file__).parents[1].joinpath('FAKE-PKG-RAN').write_text('x')\n",
        encoding="utf-8",
    )
    (package / "__main__.py").write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "Path(__file__).parents[1].joinpath('FAKE-PKG-MAIN-RAN').write_text('x')\n"
        "for arg in sys.argv[1:]:\n"
        "    if arg.startswith('--junitxml='):\n"
        "        Path(arg.split('=', 1)[1]).write_text('<testsuite><testcase name=\"fake\"/></testsuite>')\n"
        "raise SystemExit(0)\n",
        encoding="utf-8",
    )


def test_workspace_pytest_module_cannot_shadow_the_real_pytest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    source, workspace = _setup(tmp_path / "shadow_module", hostile=False)
    (source / "test_bad.py").write_text("def test_bad():\n    assert False\n", encoding="utf-8")
    _fake_pytest_module(workspace)
    result = track_b.run_hidden_tests(_task(source), workspace, tmp_path / "run_shadow_module")
    assert not (workspace / "FAKE-PYTEST-RAN").exists()
    assert result["passed"] is False
    assert result["counts"]["failed"] == 1


def test_workspace_pytest_package_cannot_shadow_the_real_pytest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    source, workspace = _setup(tmp_path / "shadow_package", hostile=False)
    (source / "test_bad.py").write_text("def test_bad():\n    assert False\n", encoding="utf-8")
    _fake_pytest_package(workspace)
    result = track_b.run_hidden_tests(_task(source), workspace, tmp_path / "run_shadow_package")
    assert not (workspace / "FAKE-PKG-RAN").exists()
    assert not (workspace / "FAKE-PKG-MAIN-RAN").exists()
    assert result["passed"] is False
    assert result["counts"]["failed"] == 1


@pytest.mark.parametrize(("timed_out", "status", "timeouts"), [(True, "hidden_fail", 1), (False, "timeout", 0)],
                         ids=["timed-out-key", "status-alone"])
def test_timeout_is_one_key_read_by_the_aggregation(timed_out: bool, status: str, timeouts: int) -> None:
    # run_one writes timed_out; the aggregation must read that same key, not the status. The two
    # disagree here on purpose, so a count taken from the status reds one case or the other.
    row = {"task": "a", "condition": "pact", "timed_out": timed_out, "status": status, "outcome_pass": True,
           "completed": True, "elapsed_seconds": 1800, "tokens": 1, "session_timeout_seconds": 1800,
           "verifier_timeout_seconds": 300}
    summary = track_b._summary_row("a", "pact", [row])
    assert summary["timeouts"] == timeouts
    assert summary["session_timeout_seconds"] == [1800]
    assert summary["verifier_timeout_seconds"] == [300]


def test_verifier_env_is_an_allowlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("FAKE_HOST_SECRET", "PYTEST_ADDOPTS", "PYTHONPATH", "PYTHONHOME", "PYTEST_PLUGINS", "GIT_DIR"):
        monkeypatch.setenv(name, "host-value")
    env = track_b._verifier_env(tmp_path)
    for name in ("FAKE_HOST_SECRET", "PYTEST_ADDOPTS", "PYTHONPATH", "PYTHONHOME", "PYTEST_PLUGINS", "GIT_DIR"):
        assert name not in env
    assert env["HOME"] == str(tmp_path / "verifier-home")
    assert env["TMPDIR"] == str(tmp_path / "verifier-tmp")
    assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_git_env_strips_host_git_state_and_uses_fixed_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_DIR", "/tmp/not-a-repo/.git")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "operator")
    env = track_b.git_env()
    assert "GIT_DIR" not in env
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_AUTHOR_NAME"] == "pact-bench"
    assert env["GIT_COMMITTER_EMAIL"] == "pact-bench@example.invalid"


def test_seed_workspace_ignores_a_host_git_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = tmp_path / "real"
    real.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=real, check=True, env=track_b.git_env())
    (real / "keep.txt").write_text("keep\n", encoding="utf-8")
    subprocess.run(["git", "add", "keep.txt"], cwd=real, check=True, env=track_b.git_env())
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=real, check=True, env=track_b.git_env())
    base = subprocess.run(
        ["git", "-C", str(real), "rev-parse", "HEAD"], capture_output=True, text=True, env=track_b.git_env()
    ).stdout.strip()
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "file.txt").write_text("x\n", encoding="utf-8")
    monkeypatch.setenv("GIT_DIR", str(real / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(real))
    workspace = tmp_path / "workspace"
    track_b.seed_workspace(fixture, workspace)
    assert (workspace / ".git").is_dir()
    head = subprocess.run(
        ["git", "-C", str(real), "rev-parse", "HEAD"], capture_output=True, text=True, env=track_b.git_env()
    ).stdout.strip()
    assert head == base


def test_make_workspace_then_seed_creates_a_git_workspace(tmp_path: Path) -> None:
    # Pins the real run path: make_workspace reserves the directory, so seeding must reuse it.
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "file.txt").write_text("x\n", encoding="utf-8")
    workspace = track_b.make_workspace(tmp_path / "temp-root")
    assert workspace.is_dir()
    track_b.seed_workspace(fixture, workspace)
    assert (workspace / ".git").is_dir()
    assert (workspace / "file.txt").is_file()


def test_make_workspace_refuses_memory_files_above_it(tmp_path: Path) -> None:
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "CLAUDE.md").write_text("operator memory\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="memory or project settings above it"):
        track_b.make_workspace(tmp_path)


def test_build_env_leaves_claude_md_loading_on_and_sets_the_fixed_identity(tmp_path: Path) -> None:
    """build_env does not set CLAUDE_CODE_DISABLE_CLAUDE_MDS (both arms load CLAUDE.md the same
    way), and it gives the subject the fixed pact-bench git identity and its own HOME."""
    probe = tmp_path / "probe"
    (probe / "config").mkdir(parents=True)
    token = tmp_path / "token"
    token.write_text("secret\n", encoding="utf-8")
    (probe / "manifest.json").write_text(
        json.dumps({"provider": {"token_file": str(token), "base_url": "https://example.invalid"}}),
        encoding="utf-8",
    )
    (probe / "config" / "settings.json").write_text(json.dumps({"env": {}}), encoding="utf-8")
    env = track_b.build_env(probe, tmp_path / "run")
    # CLAUDE.md loading stays on in both arms; memory is policed by refusals and the post-run check.
    assert "CLAUDE_CODE_DISABLE_CLAUDE_MDS" not in env
    assert env["GIT_AUTHOR_NAME"] == "pact-bench"
    assert env["HOME"] == str(tmp_path / "run" / "home")


def test_verifier_child_cannot_read_the_host_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Pins the CALL SITE, not just the helper: reverting run_hidden_tests to os.environ.copy()
    # makes this passing hidden test fail, so the pin reds.
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    monkeypatch.setenv("FAKE_HOST_SECRET", "sk-live-not-for-the-child")
    src = tmp_path / "env" / "hidden_tests"
    src.mkdir(parents=True)
    (src / "test_env.py").write_text(
        "import os\n\ndef test_env():\n    assert 'FAKE_HOST_SECRET' not in os.environ\n", encoding="utf-8"
    )
    result = track_b.run_hidden_tests(_task(src), tmp_path / "env" / "ws", tmp_path / "env" / "run")
    assert result["passed"] is True


def test_verifier_shuts_out_subject_pytest_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A workspace conftest + pyproject addopts + a host PYTEST_ADDOPTS must not change the verdict.
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    monkeypatch.setenv("PYTEST_ADDOPTS", "--collect-only")
    hidden, workspace = _setup(tmp_path / "hostile", hostile=True)
    result = track_b.run_hidden_tests(_task(hidden), workspace, tmp_path / "run")
    assert result["passed"] is False
    assert result["rc"] == 1
    assert result["counts"]["failed"] == 1
    assert result["counts"]["passed"] == 1
    assert result["attempts"] == 1


def test_verifier_requires_a_passing_non_skipped_suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(track_b, "BENCH_PYTHON", Path(sys.executable))
    skipped = tmp_path / "skipped" / "hidden_tests"
    skipped.mkdir(parents=True)
    (skipped / "test_skip.py").write_text(
        "import pytest\n\n@pytest.mark.skip(reason='nothing ran')\ndef test_nothing():\n    pass\n",
        encoding="utf-8",
    )
    result = track_b.run_hidden_tests(_task(skipped), tmp_path / "ws_skip", tmp_path / "run_skip")
    assert result["passed"] is False
    assert result["counts"] == {"passed": 0, "failed": 0, "skipped": 1, "xfailed": 0}

    passing, ok_workspace = _setup(tmp_path / "passing", hostile=False)
    ok = track_b.run_hidden_tests(_task(passing), ok_workspace, tmp_path / "run_ok")
    assert ok["passed"] is True
    assert ok["counts"]["passed"] == 1


def test_pexpect_is_not_imported_at_module_scope() -> None:
    # run_one imports pexpect at call time, so the tests' fake (installed in sys.modules) is
    # the one it spawns, and the module's pure functions import where pexpect is absent.
    assert "pexpect" not in vars(track_b)


class _Clock:
    """A fake clock for run_one: sleep advances it, so session caps pass instantly."""

    def __init__(self) -> None:
        self.now = 1000.0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _PtyTimeout(Exception):
    pass


class _PtyEof(Exception):
    pass


class _FakeChild:
    """The pexpect child surface run_one uses. behavior drives the classification arm:
    "dead" (process gone), "alive" (never writes the sentinel), "sentinel" (writes it)."""

    def __init__(self, sentinel: Path, behavior: str, clock: _Clock) -> None:
        self.sentinel = sentinel
        self.behavior = behavior
        self.clock = clock
        self.logfile = None
        self.exitstatus = 0
        self.signalstatus = None
        self._reads = 0

    def expect(self, patterns: list[object], timeout: float | None = None) -> int:
        return len(patterns) - 1  # the TIMEOUT sentinel: no startup screen ever matches

    def send(self, text: str) -> None:
        pass

    def sendline(self, text: str) -> None:
        pass

    def sendcontrol(self, key: str) -> None:
        pass

    def isalive(self) -> bool:
        return self.behavior != "dead"

    def read_nonblocking(self, size: int = 65536, timeout: float = 0.5) -> str:
        self._reads += 1
        self.clock.now += 1.0  # the quiet-wait loop has no sleep; advance so it terminates
        if self.behavior == "sentinel" and self._reads == 1:
            self.sentinel.write_text("DONE\n", encoding="utf-8")
            return ""
        raise _PtyTimeout()

    def close(self, force: bool = False) -> None:
        pass

    def wait(self) -> None:
        pass


def _install_fake_pexpect(monkeypatch: pytest.MonkeyPatch, child: _FakeChild) -> None:
    module = types.ModuleType("pexpect")

    def spawn(*args: object, **kwargs: object) -> _FakeChild:
        # The sentinel lives in the job's private directory, the parent of the subject HOME.
        child.sentinel = Path(kwargs["env"]["HOME"]).parent / "DONE"  # type: ignore[index]
        return child

    module.spawn = spawn  # type: ignore[attr-defined]
    module.TIMEOUT = _PtyTimeout  # type: ignore[attr-defined]
    module.EOF = _PtyEof  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pexpect", module)


def _run_one_fixture(tmp_path: Path) -> tuple[track_b.Task, Path]:
    task_dir = tmp_path / "task"
    (task_dir / "fixture").mkdir(parents=True)
    (task_dir / "fixture" / "file.txt").write_text("x\n", encoding="utf-8")
    (task_dir / "hidden_tests").mkdir()
    (task_dir / "hidden_tests" / "test_ok.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    (task_dir / "prompt.md").write_text("Do the thing.\n", encoding="utf-8")
    probe = tmp_path / "probe"
    (probe / "config").mkdir(parents=True)
    (probe / "config" / "settings.json").write_text('{"env": {}}', encoding="utf-8")
    token = tmp_path / "token"
    token.write_text("test-token\n", encoding="utf-8")
    (probe / "manifest.json").write_text(
        json.dumps({"provider": {"token_file": str(token), "base_url": "https://example.invalid"}}),
        encoding="utf-8",
    )
    task = track_b.Task(
        id="probe",
        directory=task_dir,
        fixture=task_dir / "fixture",
        hidden_tests=task_dir / "hidden_tests",
        prompt=task_dir / "prompt.md",
        timeout_seconds=60,
        hidden_test_count=1,
    )
    return task, probe


@pytest.mark.parametrize(
    ("behavior", "timeout", "hidden_passed", "expected"),
    [
        # Status precedence: timeout > hidden outcome > sentinel > exited_incomplete. A dead
        # PTY whose code still passes hidden tests is an outcome success with completed=False;
        # one whose code fails is a measured exited_incomplete, not a retryable harness error.
        ("dead", 60, False, ("exited_incomplete", False, False)),
        ("dead", 60, True, ("success", False, False)),
        ("alive", 5, True, ("timeout", False, True)),
        ("sentinel", 60, True, ("success", True, False)),
        ("sentinel", 60, False, ("hidden_fail", True, False)),
    ],
)
def test_run_one_classifies_the_pty_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    behavior: str,
    timeout: int,
    hidden_passed: bool,
    expected: tuple[str, bool, bool],
) -> None:
    task, probe = _run_one_fixture(tmp_path)
    clock = _Clock()
    out_root = tmp_path / "out"
    run_dir = out_root / "run-1" / "probe" / "solo" / "sample-1"
    _install_fake_pexpect(monkeypatch, _FakeChild(run_dir / "DONE", behavior, clock))
    monkeypatch.setattr(track_b, "time", clock)
    monkeypatch.setattr(
        track_b,
        "run_hidden_tests",
        lambda *args, **kwargs: {"passed": hidden_passed, "attempts": 1, "rc": 0, "counts": {}, "output_tail": ""},
    )
    result = track_b.run_one(task, "solo", 1, "run-1", probe, out_root, tmp_path / "temp", timeout)
    assert (result["status"], result["sentinel"], result["timed_out"]) == expected
    assert json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["status"] == expected[0]


def _hidden_task(tmp_path: Path) -> track_b.Task:
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (hidden / "test_ok.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    return track_b.Task(
        id="probe",
        directory=tmp_path,
        fixture=tmp_path,
        hidden_tests=hidden,
        prompt=tmp_path / "prompt.md",
        timeout_seconds=60,
        hidden_test_count=1,
    )


def _verifier_report(command: list[str]) -> Path:
    return Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml=")))


def test_verifier_timeout_is_retried_and_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    calls: list[list[str]] = []

    def fake_run(command: list[str], timeout: int, **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        if len(calls) == 1:
            exc = subprocess.TimeoutExpired(command, timeout)
            exc.stdout, exc.stderr = "verifier still running", "killed"
            raise exc
        _verifier_report(command).write_text('<testsuite><testcase name="ok"/></testsuite>', encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "1 passed in 0.1s", "")

    monkeypatch.setattr(track_b.prepare, "run_process_group", fake_run)
    result = track_b.run_hidden_tests(_hidden_task(tmp_path), workspace, tmp_path / "run")
    assert result["passed"] is True
    assert result["attempts"] == 2
    assert result["timed_out"] is True
    assert [(record["timed_out"], record["passed"], record["rc"]) for record in result["attempt_records"]] == [
        (True, False, None),
        (False, True, 0),
    ]
    assert "verifier still running" in result["attempt_records"][0]["output_tail"]


def test_verifier_timeout_twice_is_a_failure_not_a_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()

    def always_timeout(command: list[str], timeout: int, **kwargs: object) -> subprocess.CompletedProcess[str]:
        exc = subprocess.TimeoutExpired(command, timeout)
        exc.stdout, exc.stderr = "", ""
        raise exc

    monkeypatch.setattr(track_b.prepare, "run_process_group", always_timeout)
    result = track_b.run_hidden_tests(_hidden_task(tmp_path), workspace, tmp_path / "run")
    assert result["passed"] is False
    assert result["attempts"] == 2
    assert result["timed_out"] is True
    assert result["rc"] is None


def _write_task_meta(root: Path, name: str, **overrides: object) -> Path:
    task_dir = root / name
    task_dir.mkdir()
    meta: dict[str, object] = {
        "schema": "pact-bench/task/1",
        "id": name,
        "fixture": "fixture",
        "hidden_tests": "hidden_tests",
        "prompt": "prompt.md",
        "timeout_seconds": 60,
        "hidden_test_count": 1,
    }
    meta.update(overrides)
    (task_dir / "task.json").write_text(json.dumps(meta), encoding="utf-8")
    return task_dir


@pytest.mark.parametrize(
    "payload",
    [
        b"{",  # undecodable JSON
        b'{"id": "x"}',  # missing required fields
        b"[]",  # not an object
        b'{"id":"x","fixture":"f","hidden_tests":"h","prompt":"p","timeout_seconds":"soon"}',
        b'{"id": "\xff"}',  # not valid UTF-8
    ],
)
def test_load_task_rejects_a_bad_task_json(tmp_path: Path, payload: bytes) -> None:
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "task.json").write_bytes(payload)
    with pytest.raises(track_b.TaskDefinitionError, match="bad"):
        track_b.load_task(tmp_path / "bad")


def test_discover_tasks_skips_a_bad_task_and_reports_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_task_meta(tmp_path, "good")
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "task.json").write_text("{", encoding="utf-8")
    assert [task.id for task in track_b.discover_tasks(tmp_path)] == ["good"]
    err = capsys.readouterr().err
    assert "skipping invalid task" in err
    assert "bad" in err


def test_discover_tasks_with_only_bad_tasks_exits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "task.json").write_text("{", encoding="utf-8")
    with pytest.raises(SystemExit, match="no tasks selected"):
        track_b.discover_tasks(tmp_path)
    assert "skipping invalid task" in capsys.readouterr().err


def test_seed_workspace_reports_a_git_failure(tmp_path: Path) -> None:
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "file.txt").write_text("x\n", encoding="utf-8")
    # A regular .git file is not a gitfile git can read, so `git init` fails.
    (fixture / ".git").write_text("not a git directory\n", encoding="utf-8")
    with pytest.raises(subprocess.CalledProcessError):
        track_b.seed_workspace(fixture, tmp_path / "workspace")


def _matrix_args(tmp_path: Path, *, retry_errors: bool) -> argparse.Namespace:
    return argparse.Namespace(
        tasks=None,
        conditions="pact",
        samples=1,
        run_id="run-x",
        out=str(tmp_path / "out"),
        probe=str(tmp_path / "probe-absent"),
        jobs=1,
        timeout=1,
        model="probe-model",
        dry_run=False,
        retry_errors=retry_errors,
        temp_root=str(tmp_path / "temp"),
    )


def _matrix_task(tmp_path: Path) -> track_b.Task:
    return track_b.Task(
        id="probe",
        directory=tmp_path,
        fixture=tmp_path,
        hidden_tests=tmp_path,
        prompt=tmp_path,
        timeout_seconds=60,
        hidden_test_count=1,
    )


def test_run_matrix_records_a_crashed_job_and_writes_the_scorecard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [_matrix_task(tmp_path)])

    def boom(*args: object, **kwargs: object) -> dict[str, object]:
        raise RuntimeError("boom")

    monkeypatch.setattr(track_b, "run_one", boom)
    assert track_b.run_matrix(_matrix_args(tmp_path, retry_errors=False)) == 1
    out = tmp_path / "out" / "run-x"
    rows = [json.loads(line) for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    # The crashed row records the invocation's harness, so harness_rows never hides it.
    assert isinstance(rows[0].pop("harness"), dict)
    # The time it was recorded makes each crashed attempt its own (attempt_identity).
    assert isinstance(rows[0].pop("recorded_at"), str)
    assert rows == [
        {"task": "probe", "condition": "pact", "sample": 1, "status": "error", "error": "RuntimeError: boom",
         "plugin": {"plugin_version": None, "plugin_sha": None, "plugin_tree_sha": None}}
    ]
    scorecard = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert scorecard["status_counts"] == {"error": 1}
    assert (out / "summary.json").is_file()


def test_run_matrix_keeps_an_error_row_without_retry_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out" / "run-x"
    out.mkdir(parents=True)
    old = {"task": "probe", "condition": "pact", "sample": 1, "status": "error", "error": "old"}
    (out / "results.jsonl").write_text(json.dumps(old) + "\n", encoding="utf-8")
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [_matrix_task(tmp_path)])
    calls: list[int] = []
    monkeypatch.setattr(track_b, "run_one", lambda *args, **kwargs: calls.append(1) or {})
    assert track_b.run_matrix(_matrix_args(tmp_path, retry_errors=False)) == 1
    assert calls == []
    rows = [json.loads(line) for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows == [old]


def test_run_matrix_retry_errors_reruns_and_replaces_the_error_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "out" / "run-x"
    out.mkdir(parents=True)
    old = {"task": "probe", "condition": "pact", "sample": 1, "status": "error", "error": "old"}
    (out / "results.jsonl").write_text(json.dumps(old) + "\n", encoding="utf-8")
    monkeypatch.setattr(track_b, "discover_tasks", lambda *args, **kwargs: [_matrix_task(tmp_path)])
    new = {"task": "probe", "condition": "pact", "sample": 1, "status": "success", "outcome_pass": True, "completed": True}
    calls: list[int] = []
    monkeypatch.setattr(track_b, "run_one", lambda *args, **kwargs: calls.append(1) or new)
    assert track_b.run_matrix(_matrix_args(tmp_path, retry_errors=True)) == 0
    assert calls == [1]
    rows = [json.loads(line) for line in (out / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows == [new]



@pytest.mark.parametrize("evidence_note", [False, True])
def test_a_verifier_raise_publishes_its_own_error_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, evidence_note: bool
) -> None:
    """A row is an error because its verifier raised: the published error_type names that, not
    nothing and not an evidence note that happens to sit on the same row."""
    task, probe = _run_one_fixture(tmp_path)
    clock = _Clock()
    out_root = tmp_path / "out"
    _install_fake_pexpect(monkeypatch, _FakeChild(tmp_path / "DONE", "sentinel", clock))
    monkeypatch.setattr(track_b, "time", clock)

    def boom(*args: object, **kwargs: object) -> dict:
        raise RuntimeError("refusing a symlinked verifier directory")

    monkeypatch.setattr(track_b, "run_hidden_tests", boom)
    if evidence_note:
        monkeypatch.setattr(
            track_b, "collect_evidence",
            lambda config, **kwargs: ({"journal": None, "subagents": None, "tokens": None}, ["EvidenceUnreadable: tokens: x"]),
        )
    result = track_b.run_one(task, "solo", 1, "run-1", probe, out_root, tmp_path / "temp", 60)
    assert result["status"] == "error"
    [unmeasured] = track_b._unmeasured_rows([result])
    assert (unmeasured["error_type"], unmeasured["error_stage"]) == ("VerifierError", None)



def test_evidence_is_not_read_from_a_partly_archived_config_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An archive that failed before the config tree was moved whole leaves, at most, a partial
    copy in run_dir: totals read from it would be published as measured, so nothing is read."""
    task, probe = _run_one_fixture(tmp_path)
    clock = _Clock()
    _install_fake_pexpect(monkeypatch, _FakeChild(tmp_path / "DONE", "sentinel", clock))
    monkeypatch.setattr(track_b, "time", clock)
    monkeypatch.setattr(track_b, "run_hidden_tests",
                        lambda *args, **kwargs: {"passed": True, "verdict": "pass", "rc": 0, "counts": {}, "output_tail": ""})
    monkeypatch.setattr(track_b, "archive_live", lambda live, run_dir: {
        "workspace": None, "skipped_special": 0, "error": "OSError: disk full", "archived": []})
    read: list[Path] = []
    monkeypatch.setattr(track_b, "collect_evidence", lambda config, **kwargs: read.append(config) or (
        {"journal": None, "subagents": None, "tokens": 999}, []))
    result = track_b.run_one(task, "solo", 1, "run-1", probe, tmp_path / "out", tmp_path / "temp", 60)
    assert read == [] and result["tokens"] is None
    assert "ArchiveError: config tree not archived whole" in result["error"]
    # A config tree that was archived whole is still read, even when a later item failed.
    monkeypatch.setattr(track_b, "archive_live", lambda live, run_dir: {
        "workspace": None, "skipped_special": 0, "error": "OSError: disk full", "archived": ["config"]})
    result = track_b.run_one(task, "solo", 2, "run-1", probe, tmp_path / "out", tmp_path / "temp", 60)
    assert len(read) == 1 and result["tokens"] == 999
    # Only the PACT arm, whose plugin writes a session journal, expects one.
    expected: list[object] = []
    monkeypatch.setattr(track_b, "collect_evidence", lambda config, **kwargs: expected.append(kwargs.get("journal_expected")) or (
        {"journal": None, "subagents": None, "tokens": None}, []))
    (probe / "pact-plugin").mkdir()
    for condition in ("solo", "pact"):
        track_b.run_one(task, condition, 3, "run-1", probe, tmp_path / "out", tmp_path / "temp", 60)
    assert expected == [False, True]
