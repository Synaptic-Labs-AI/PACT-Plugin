from __future__ import annotations

import json
import os
import subprocess
import sys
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
    assert track_b._junit_counts(plain) == empty
    # UTF-16: the ASCII marker is not contiguous in the bytes and expat would expand the
    # entity, so this arm is what a raw-byte scan misses.
    utf16 = tmp_path / "utf16.xml"
    utf16.write_bytes(('<?xml version="1.0" encoding="utf-16"?>' + body).encode("utf-16"))
    assert track_b._junit_counts(utf16) == empty
    # A normal report still parses, so the guard refuses the payload rather than all reports.
    normal = tmp_path / "normal.xml"
    normal.write_text('<testsuite><testcase name="ok"/></testsuite>', encoding="utf-8")
    assert track_b._junit_counts(normal) == {"passed": 1, "failed": 0, "skipped": 0, "xfailed": 0}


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


def test_timeout_is_one_key_read_by_the_aggregation() -> None:
    # run_one writes timed_out; the aggregation must read that same key, timeout-first.
    row = {"task": "a", "condition": "pact", "timed_out": True, "status": "timeout", "outcome_pass": True,
           "completed": True, "elapsed_seconds": 1800, "tokens": 1, "session_timeout_seconds": 1800,
           "verifier_timeout_seconds": 300}
    summary = track_b._summary_row("a", "pact", [row])
    assert summary["timeouts"] == 1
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
    env = track_b._git_env()
    assert "GIT_DIR" not in env
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_AUTHOR_NAME"] == "pact-bench"
    assert env["GIT_COMMITTER_EMAIL"] == "pact-bench@example.invalid"


def test_seed_workspace_ignores_a_host_git_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = tmp_path / "real"
    real.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=real, check=True, env=track_b._git_env())
    (real / "keep.txt").write_text("keep\n", encoding="utf-8")
    subprocess.run(["git", "add", "keep.txt"], cwd=real, check=True, env=track_b._git_env())
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=real, check=True, env=track_b._git_env())
    base = subprocess.run(
        ["git", "-C", str(real), "rev-parse", "HEAD"], capture_output=True, text=True, env=track_b._git_env()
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
        ["git", "-C", str(real), "rev-parse", "HEAD"], capture_output=True, text=True, env=track_b._git_env()
    ).stdout.strip()
    assert head == base


def test_make_workspace_then_seed_creates_a_git_workspace(tmp_path: Path) -> None:
    # Pins the real run path: make_workspace reserves the directory, so seeding must reuse it.
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "file.txt").write_text("x\n", encoding="utf-8")
    workspace = track_b.make_workspace(tmp_path / "run", tmp_path / "temp-root")
    assert workspace.is_dir()
    track_b.seed_workspace(fixture, workspace)
    assert (workspace / ".git").is_dir()
    assert (workspace / "file.txt").is_file()


def test_make_workspace_refuses_memory_files_above_it(tmp_path: Path) -> None:
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "CLAUDE.md").write_text("operator memory\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        track_b.make_workspace(tmp_path / "run", tmp_path)


def test_build_env_disables_memory_and_sets_the_fixed_identity(tmp_path: Path) -> None:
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
    assert env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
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
    # The module must import in a pexpect-free interpreter so CI executes these tests.
    assert "pexpect" not in vars(track_b)
