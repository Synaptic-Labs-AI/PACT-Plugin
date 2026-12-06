"""
Location: pact-plugin/tests/test_backlog_memory_dir_override_refusal.py
Summary: The backlog CLI answers a PACT_TEST_MEMORY_DIR that is set but not an
absolute path with its own refusal and exit status, not a Python traceback,
and creates nothing. The real CLI runs as a child process.
Used by: the test suite; no production code imports it.
"""

from __future__ import annotations

import os
from helpers import CHILD_PYTHON
import subprocess
from pathlib import Path

CLI = Path(__file__).resolve().parent.parent / "hooks" / "shared" / "backlog.py"
REFUSED = 65


def _show(tmp_path: Path, **extra: str) -> subprocess.CompletedProcess:
    """Run `backlog.py show` in a folder with no repository in or above it,
    with only the environment named here and the suite's marker redirect."""
    home = tmp_path / "home"
    cwd = tmp_path / "work"
    home.mkdir(exist_ok=True)
    cwd.mkdir(exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "CLAUDE_CONFIG_DIR": str(home / "config"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        **extra,
    }
    # The embedding-marker redirect the suite's conftest sets, so the child's
    # markers land in the test's directory, not the real /tmp.
    if os.environ.get("PACT_TEST_MARKER_DIR"):
        env["PACT_TEST_MARKER_DIR"] = os.environ["PACT_TEST_MARKER_DIR"]
    return subprocess.run(
        [CHILD_PYTHON, str(CLI), "show"],
        capture_output=True, text=True, timeout=60, env=env, cwd=str(cwd),
    )


def test_a_relative_memory_dir_override_is_refused_without_a_traceback(tmp_path):
    """RED WHEN the override's error leaves the CLI as an uncaught exception."""
    done = _show(tmp_path, PACT_TEST_MEMORY_DIR="relative/dir")
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == REFUSED, (done.returncode, done.stderr)
    assert "refused: " in done.stderr and "PACT_TEST_MEMORY_DIR" in done.stderr, done.stderr
    assert "relative/dir" in done.stderr, done.stderr
    assert done.stdout == ""
    assert os.listdir(tmp_path / "work") == []
    assert os.listdir(tmp_path / "home") == []


def test_an_exception_survives_a_memory_package_that_cannot_be_imported(tmp_path, monkeypatch):
    """The override error's class is looked up only to recognise it. RED
    WHEN a failed lookup replaces the exception the command raised."""
    import argparse

    from shared import backlog

    class Original(Exception):
        pass

    def raises(*_args, **_kwargs):
        raise Original("the command's own failure")

    def no_memory_package():
        raise ImportError("no memory package")

    monkeypatch.setattr(backlog, "_handle_write_or_show", raises)
    monkeypatch.setattr(backlog, "_memory_dir_override_error", no_memory_package)
    try:
        backlog._main(argparse.Namespace(command="show"), tmp_path, held=None)
    except Original:
        pass
    else:
        raise AssertionError("the command's exception did not leave _main")


def test_control_without_the_override_the_cli_gives_its_usual_refusal(tmp_path):
    done = _show(tmp_path)
    assert done.returncode == REFUSED, (done.returncode, done.stderr)
    assert "refused: " in done.stderr and "PACT_TEST_MEMORY_DIR" not in done.stderr, done.stderr
