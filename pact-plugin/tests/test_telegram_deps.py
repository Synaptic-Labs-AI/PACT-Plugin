"""
Tests for pact-plugin/telegram/deps.py

Tests cover:
1. check_dependencies: detecting missing/present packages
2. install_dependencies: pip subprocess invocation, success/failure, timeout
3. get_dependency_status: per-package status reporting
4. get_optional_dependency_status: voice transcription availability
"""

import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from helpers import CHILD_PYTHON, env_without_pytest_vars

from telegram.deps import (
    check_dependencies,
    install_dependencies,
    get_dependency_status,
    get_optional_dependency_status,
    REQUIRED_PACKAGES,
)


# =============================================================================
# check_dependencies Tests
# =============================================================================

class TestCheckDependencies:
    """Tests for check_dependencies -- detecting missing packages."""

    def test_returns_empty_when_all_present(self):
        """Should return empty list when all dependencies are importable."""
        with patch("telegram.deps.importlib.import_module") as mock_import:
            mock_import.return_value = MagicMock()
            result = check_dependencies()

        assert result == []

    def test_returns_missing_packages(self):
        """Should return pip names of missing packages."""
        def side_effect(name):
            if name == "mcp":
                raise ImportError("No module named 'mcp'")
            return MagicMock()

        with patch("telegram.deps.importlib.import_module", side_effect=side_effect):
            result = check_dependencies()

        assert "mcp" in result

    def test_returns_all_missing_when_none_installed(self):
        """Should return all packages when none are importable."""
        with patch("telegram.deps.importlib.import_module", side_effect=ImportError):
            result = check_dependencies()

        assert len(result) == len(REQUIRED_PACKAGES)


# =============================================================================
# install_dependencies Tests
# =============================================================================

class TestInstallDependencies:
    """Tests for install_dependencies -- pip installation subprocess."""

    def test_success_with_requirements_file(self, tmp_path):
        """Should succeed when pip installs from requirements.txt."""
        mock_result = MagicMock()
        mock_result.returncode = 0

        with patch("telegram.deps.subprocess.run", return_value=mock_result):
            with patch("telegram.deps.REQUIREMENTS_FILE", tmp_path / "requirements.txt"):
                # Create the file so it exists
                (tmp_path / "requirements.txt").write_text("mcp>=1.25\nhttpx>=0.27\n")
                with patch("telegram.deps.check_dependencies", return_value=[]):
                    success, msg = install_dependencies(quiet=True)

        assert success is True
        assert "successfully" in msg.lower()

    def test_failure_when_pip_fails(self):
        """Should return failure when pip returns non-zero."""
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stderr = "ERROR: Could not install"
        mock_result.stdout = ""

        with patch("telegram.deps.subprocess.run", return_value=mock_result):
            success, msg = install_dependencies()

        assert success is False
        assert "pip install failed" in msg

    def test_failure_on_timeout(self):
        """Should handle pip timeout gracefully."""
        with patch("telegram.deps.subprocess.run") as mock_run:
            mock_run.side_effect = subprocess.TimeoutExpired(cmd="pip", timeout=120)
            success, msg = install_dependencies()

        assert success is False
        assert "timed out" in msg

    def test_failure_when_pip_not_found(self):
        """Should handle missing pip gracefully."""
        with patch("telegram.deps.subprocess.run") as mock_run:
            mock_run.side_effect = FileNotFoundError("pip not found")
            success, msg = install_dependencies()

        assert success is False
        assert "pip not found" in msg

    def test_success_but_still_missing_warns(self):
        """Should warn when pip succeeds but packages still not importable."""
        mock_result = MagicMock()
        mock_result.returncode = 0

        with patch("telegram.deps.subprocess.run", return_value=mock_result):
            with patch("telegram.deps.check_dependencies", return_value=["mcp"]):
                success, msg = install_dependencies()

        assert success is False
        assert "still not importable" in msg

    def test_fallback_to_direct_install_when_no_requirements(self, tmp_path):
        """Should install packages directly when requirements.txt not found."""
        mock_result = MagicMock()
        mock_result.returncode = 0

        with patch("telegram.deps.REQUIREMENTS_FILE", tmp_path / "nonexistent.txt"):
            with patch("telegram.deps.check_dependencies", side_effect=[["mcp"], []]):
                with patch("telegram.deps.subprocess.run", return_value=mock_result) as mock_run:
                    success, msg = install_dependencies()

        assert success is True
        # Verify "mcp" was passed directly to pip
        call_args = mock_run.call_args[0][0]
        assert "mcp" in call_args

    def test_returns_success_when_already_installed(self, tmp_path):
        """Should return success immediately when all deps already installed."""
        with patch("telegram.deps.REQUIREMENTS_FILE", tmp_path / "nonexistent.txt"):
            with patch("telegram.deps.check_dependencies", return_value=[]):
                success, msg = install_dependencies()

        assert success is True
        assert "already installed" in msg.lower()


# =============================================================================
# get_dependency_status Tests
# =============================================================================

class TestGetDependencyStatus:
    """Tests for get_dependency_status -- per-package status check."""

    def test_reports_all_packages(self):
        """Should report status for all required packages."""
        with patch("telegram.deps.importlib.import_module") as mock_import:
            mock_import.return_value = MagicMock()
            status = get_dependency_status()

        assert len(status) == len(REQUIRED_PACKAGES)
        for import_name, _ in REQUIRED_PACKAGES:
            assert import_name in status

    def test_reports_missing_package(self):
        """Should report False for missing packages."""
        def side_effect(name):
            if name == "mcp":
                raise ImportError()
            return MagicMock()

        with patch("telegram.deps.importlib.import_module", side_effect=side_effect):
            status = get_dependency_status()

        assert status["mcp"] is False
        assert status["httpx"] is True


# =============================================================================
# get_optional_dependency_status Tests
# =============================================================================

class TestGetOptionalDependencyStatus:
    """Tests for get_optional_dependency_status."""

    def test_voice_available_with_api_key(self):
        """Should report voice_transcription=True when OpenAI key configured."""
        mock_config = {"openai_api_key": "sk-test"}
        with patch("telegram.config.load_config", return_value=mock_config):
            status = get_optional_dependency_status()

        assert status["voice_transcription"] is True

    def test_voice_unavailable_without_api_key(self):
        """Should report voice_transcription=False when no OpenAI key."""
        mock_config = {"openai_api_key": None}
        with patch("telegram.config.load_config", return_value=mock_config):
            status = get_optional_dependency_status()

        assert status["voice_transcription"] is False

    def test_voice_unavailable_on_config_error(self):
        """Should report voice_transcription=False when config fails."""
        with patch("telegram.config.load_config", side_effect=Exception("no config")):
            status = get_optional_dependency_status()

        assert status["voice_transcription"] is False


PLUGIN_ROOT = Path(__file__).resolve().parents[1]


def _printed(stdout: str, label: str) -> str:
    prefix = label + " "
    for line in stdout.splitlines():
        if line.startswith(prefix):
            return line[len(prefix):]
    raise AssertionError(f"child never printed {label!r}: {stdout!r}")


def test_an_embedded_host_can_import_with_an_empty_executable():
    """The refusal is lazy: a process with an empty sys.executable imports
    telegram.deps instead of raising at import (base behaviour)."""
    env = env_without_pytest_vars()
    env["PYTHONPATH"] = str(PLUGIN_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    code = (
        "import sys\n"
        "sys.executable = ''\n"
        "import telegram.deps\n"
        "print('IMPORTED')\n")
    proc = subprocess.run(
        [str(CHILD_PYTHON), "-c", code], cwd=str(PLUGIN_ROOT),
        capture_output=True, text=True, timeout=120, env=env)
    assert proc.returncode == 0, proc.stderr
    assert "IMPORTED" in proc.stdout


def test_install_refuses_without_launching_when_executable_is_broken(
        monkeypatch):
    """The lazy refusal returns the structured error and never launches pip."""
    import telegram.deps as deps

    launched = []
    monkeypatch.setattr(deps, "_ABSOLUTE_PYTHON", None)
    monkeypatch.setattr(
        deps.subprocess, "run",
        lambda *args, **kwargs: launched.append(args))
    success, message = deps.install_dependencies()
    assert success is False
    assert "no absolute form" in message, message
    assert launched == []


def test_all_installed_short_circuits_before_the_refusal(monkeypatch, tmp_path):
    """A host with every dependency present and no requirements file still
    gets the 'already installed' answer, even with no absolute interpreter."""
    import telegram.deps as deps

    monkeypatch.setattr(deps, "_ABSOLUTE_PYTHON", None)
    monkeypatch.setattr(deps, "REQUIREMENTS_FILE", tmp_path / "absent.txt")
    monkeypatch.setattr(deps, "check_dependencies", lambda: [])
    launched = []
    monkeypatch.setattr(
        deps.subprocess, "run",
        lambda *args, **kwargs: launched.append(args))
    success, message = deps.install_dependencies()
    assert success is True
    assert message == "All dependencies already installed."
    assert launched == []


def _deps_child(code: str, cwd=None):
    env = env_without_pytest_vars()
    env["PYTHONPATH"] = str(PLUGIN_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [str(CHILD_PYTHON), "-c", code], cwd=str(cwd or PLUGIN_ROOT),
        capture_output=True, text=True, timeout=120, env=env)


def test_the_constant_is_none_for_an_empty_executable_in_a_child():
    """The DERIVATION itself yields None for '' -- a bare abspath or a
    deleted empty/non-string branch reds here."""
    proc = _deps_child(
        "import sys\n"
        "sys.executable = ''\n"
        "import telegram.deps as d\n"
        "print('VALUE', d._ABSOLUTE_PYTHON)\n")
    assert proc.returncode == 0, proc.stderr
    assert _printed(proc.stdout, "VALUE") == "None"


def test_the_constant_is_none_for_a_non_string_executable_in_a_child():
    proc = _deps_child(
        "import sys\n"
        "sys.executable = None\n"
        "import telegram.deps as d\n"
        "print('VALUE', d._ABSOLUTE_PYTHON)\n")
    assert proc.returncode == 0, proc.stderr
    assert _printed(proc.stdout, "VALUE") == "None"


def test_the_constant_is_none_for_a_bare_name_executable_in_a_child():
    """A bare name has no directory component; the realpath join would name
    the working directory, so the lazy constant is None."""
    proc = _deps_child(
        "import sys\n"
        "sys.executable = 'python3'\n"
        "import telegram.deps as d\n"
        "print('VALUE', d._ABSOLUTE_PYTHON)\n")
    assert proc.returncode == 0, proc.stderr
    assert _printed(proc.stdout, "VALUE") == "None"


def test_the_constant_is_none_for_a_nul_executable_without_raising_in_a_child():
    """A relative NUL is refused by the component check before realpath; the
    lazy capture must still import and yield None."""
    proc = _deps_child(
        "import sys\n"
        "sys.executable = 'a\\x00b/bin/python3'\n"
        "import telegram.deps as d\n"
        "print('IMPORTED')\n"
        "print('VALUE', d._ABSOLUTE_PYTHON)\n")
    assert proc.returncode == 0, proc.stderr
    assert "IMPORTED" in proc.stdout, proc.stdout
    assert _printed(proc.stdout, "VALUE") == "None"


def test_the_constant_is_none_for_a_missing_resolved_directory(tmp_path):
    """realpath(strict=False) returns a dead path on POSIX; the explicit
    existence check must leave the lazy capture None rather than storing a
    path no child can launch."""
    proc = _deps_child(
        "import sys\n"
        "sys.executable = 'missing-r66/python3'\n"
        "import telegram.deps as d\n"
        "print('IMPORTED')\n"
        "print('VALUE', d._ABSOLUTE_PYTHON)\n", cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "IMPORTED" in proc.stdout, proc.stdout
    assert _printed(proc.stdout, "VALUE") == "None"


def test_the_constant_is_none_when_resolution_raises_oserror_in_a_child():
    """The wrapped resolution yields None for a genuine OSError: a relative
    spelling whose directory was removed must not escape as a bare
    exception. A NUL never reaches this branch because the component check
    refuses it first."""
    proc = _deps_child(
        "import os, sys\n"
        "def _missing(*args, **kwargs):\n"
        "    raise OSError('the directory was removed')\n"
        "os.path.realpath = _missing\n"
        "sys.executable = 'gone/python3'\n"
        "import telegram.deps as d\n"
        "print('IMPORTED')\n"
        "print('VALUE', d._ABSOLUTE_PYTHON)\n")
    assert proc.returncode == 0, proc.stderr
    assert "IMPORTED" in proc.stdout, proc.stdout
    assert _printed(proc.stdout, "VALUE") == "None"


def test_the_constant_is_none_for_an_absolute_nul_executable_in_a_child():
    """An ABSOLUTE NUL passes os.path.isabs and the passthrough would store
    it; the component check must yield None instead."""
    proc = _deps_child(
        "import sys\n"
        "sys.executable = '/a\\x00b/bin/python3'\n"
        "import telegram.deps as d\n"
        "print('IMPORTED')\n"
        "print('VALUE', d._ABSOLUTE_PYTHON)\n")
    assert proc.returncode == 0, proc.stderr
    assert "IMPORTED" in proc.stdout, proc.stdout
    assert _printed(proc.stdout, "VALUE") == "None"


def test_the_install_refuses_in_a_child_with_an_empty_executable():
    """The child's own derivation drives the refusal (no monkeypatched
    constant), and no subprocess is launched."""
    proc = _deps_child(
        "import pathlib, sys\n"
        "sys.executable = ''\n"
        "import telegram.deps as d\n"
        "d.REQUIREMENTS_FILE = pathlib.Path('/nonexistent/requirements.txt')\n"
        "d.check_dependencies = lambda: ['x']\n"
        "launched = []\n"
        "d.subprocess.run = lambda *a, **k: launched.append(a)\n"
        "success, message = d.install_dependencies()\n"
        "print('SUCCESS', success)\n"
        "print('MESSAGE', message)\n"
        "print('LAUNCHED', len(launched))\n")
    assert proc.returncode == 0, proc.stderr
    assert _printed(proc.stdout, "SUCCESS") == "False"
    assert "no absolute form" in _printed(proc.stdout, "MESSAGE")
    assert _printed(proc.stdout, "LAUNCHED") == "0"


def test_a_relative_process_spelling_launches_by_the_absolute_constant():
    """A child found through a relative PATH entry still launches pip by the
    captured absolute constant."""
    relative_bin = os.path.relpath(
        os.path.dirname(CHILD_PYTHON), start=str(PLUGIN_ROOT))
    env = env_without_pytest_vars()
    env["PATH"] = relative_bin + os.pathsep + env.get("PATH", "")
    env["PYTHONPATH"] = str(PLUGIN_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    code = (
        "import sys\n"
        "import telegram.deps as d\n"
        "captured = []\n"
        "class _Launched(Exception):\n"
        "    pass\n"
        "def _capture(argv, **kwargs):\n"
        "    captured.append(list(argv))\n"
        "    raise _Launched()\n"
        "d.subprocess.run = _capture\n"
        "try:\n"
        "    d.install_dependencies()\n"
        "except _Launched:\n"
        "    pass\n"
        "print('EXECUTABLE', sys.executable)\n"
        "print('ARGV0', captured[0][0])\n")
    proc = subprocess.run(
        [os.path.basename(CHILD_PYTHON), "-c", code],  # guard-allow-relative-program
        cwd=str(PLUGIN_ROOT), capture_output=True, text=True, timeout=120,
        env=env)
    assert proc.returncode == 0, proc.stderr
    executable = _printed(proc.stdout, "EXECUTABLE")
    assert not os.path.isabs(executable), proc.stdout
    argv0 = _printed(proc.stdout, "ARGV0")
    assert os.path.isabs(argv0), argv0
    assert os.path.samefile(argv0, CHILD_PYTHON), argv0
