"""Child-process pins for the shipped scripts' absolute-interpreter constants.

``scripts/run_fast_suite.py`` and ``scripts/verify_full_collection.py`` capture
``_ABSOLUTE_PYTHON`` at import and use it where their child argv is built.
Those uses are correct only while they exist: with an already-absolute
interpreter every other test stays green if one is dropped, and the defect
returns only for a user who starts the tools through a relative PATH entry.
These arms start the child the way such a user does, drive each script to its
launch seam, and assert the argv it would launch names the interpreter
absolutely.

The arms read the REAL scripts. The red direction is proven by pointing the
same probe builders at a scratch copy with the constant replaced by the raw
``sys.executable``.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from helpers import CHILD_PYTHON, env_without_pytest_vars

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN_ROOT.parent
RUNNER = REPO_ROOT / "scripts" / "run_fast_suite.py"
VERIFIER = REPO_ROOT / "scripts" / "verify_full_collection.py"


def _relative_path_entry() -> str:
    entry = os.path.relpath(
        os.path.dirname(CHILD_PYTHON), start=str(PLUGIN_ROOT))
    assert not os.path.isabs(entry), (
        "this arm needs a relative PATH entry, but the interpreter directory "
        "is absolute relative to the plugin root: " + entry)
    return entry


def _run_child(code: str) -> subprocess.CompletedProcess:
    env = env_without_pytest_vars()
    env["PATH"] = _relative_path_entry() + os.pathsep + env.get("PATH", "")
    return subprocess.run(
        [os.path.basename(CHILD_PYTHON), "-c", code],
        cwd=str(PLUGIN_ROOT), capture_output=True, text=True, timeout=120,
        env=env)


def _printed(stdout: str, label: str) -> str:
    for line in stdout.splitlines():
        if line.startswith(label + " "):
            return line[len(label) + 1:]
    raise AssertionError(f"child never printed {label!r}: {stdout!r}")


def _runner_probe(script: str, plugin_root: Path = PLUGIN_ROOT,
                  repo_root: Path = REPO_ROOT) -> str:
    """Child source that drives both runner launch seams and prints argv[0].

    ``build_argv`` is replaced with the raw ``sys.executable`` spelling it
    returns at this head, and ``_stream`` captures the argv immediately before
    the real launch. Both ``_collect_only`` and ``_run`` are driven, so a
    dropped rewrite at either seam is visible.
    """
    return f'''\
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("runner_probe", {script!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

captured = []


class _Captured(Exception):
    pass


def _capture(argv, cwd, on_line=None):
    captured.append(list(argv))
    raise _Captured()


module.build_argv = lambda *args, **kwargs: [sys.executable, "-m", "pytest"]
module._stream = _capture

for function in (module._collect_only, module._run):
    try:
        function(None, None, None, {str(plugin_root)!r}, {str(repo_root)!r})
    except _Captured:
        pass

print("EXECUTABLE", sys.executable)
for argv in captured:
    print("ARGV0", argv[0])
'''


def _verifier_probe(script: str, repo_root: Path = REPO_ROOT) -> str:
    """Child source that drives the collection guard to its launch seam.

    Three seams are patched so an exported or differently laid-out checkout
    cannot make the pin fail environmentally: ``_repo_root`` returns the real
    repository root, ``_discover`` returns a non-empty corpus, and
    ``_config_problems`` returns no problems. Those are patched SEAMS, not
    production behaviour -- the arm exists to pin the argv expression the
    launch builds. The launch itself (``subprocess.run``) is the real call,
    intercepted only to capture its argv.
    """
    return f'''\
import importlib.util
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("verifier_probe", {script!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

module._repo_root = lambda: Path({str(repo_root)!r})
module._discover = lambda plugin_root, repo_root: frozenset({{"test_probe.py"}})
module._config_problems = lambda repo_root, plugin_root: []

captured = {{}}


class _Captured(Exception):
    pass


def _capture(argv, **kwargs):
    captured["argv"] = list(argv)
    raise _Captured()


module.subprocess.run = _capture
try:
    module.main([])
except _Captured:
    pass

print("EXECUTABLE", sys.executable)
print("ARGV0", captured["argv"][0])
'''


def test_the_runner_uses_the_absolute_interpreter_at_both_launch_seams() -> None:
    proc = _run_child(_runner_probe(str(RUNNER)))

    assert proc.returncode == 0, proc.stderr
    executable = _printed(proc.stdout, "EXECUTABLE")
    assert not os.path.isabs(executable), (
        "the child was not started through a relative PATH entry, so this arm "
        "measures nothing: " + executable)
    argv0s = [line.split(" ", 1)[1] for line in proc.stdout.splitlines()
              if line.startswith("ARGV0 ")]
    assert len(argv0s) == 2, proc.stdout
    for argv0 in argv0s:
        assert os.path.isabs(argv0), argv0
        assert os.path.samefile(argv0, CHILD_PYTHON), argv0


def test_the_collection_guard_uses_the_absolute_interpreter() -> None:
    proc = _run_child(_verifier_probe(str(VERIFIER)))

    assert proc.returncode == 0, proc.stderr
    executable = _printed(proc.stdout, "EXECUTABLE")
    assert not os.path.isabs(executable), (
        "the child was not started through a relative PATH entry, so this arm "
        "measures nothing: " + executable)
    argv0 = _printed(proc.stdout, "ARGV0")
    assert os.path.isabs(argv0), argv0
    assert os.path.samefile(argv0, CHILD_PYTHON), argv0


@pytest.mark.parametrize("broken", ["", None], ids=["empty", "non-string"])
@pytest.mark.parametrize("script,label", [
    (RUNNER, "cannot launch the fast suite"),
    (VERIFIER, "cannot run the full-collection guard"),
], ids=["fast-suite", "full-collection"])
def test_a_broken_executable_is_refused_at_import(
        script: Path, label: str, broken: str | None) -> None:
    """A sys.executable with no absolute form is refused when the script is
    imported, before it can build a child argv from the working directory.

    The refusal is an import-time raise, so its traceback is expected; this
    arm asserts the named message and the script's own path, not the absence
    of a traceback.
    """
    code = (
        "import importlib.util\n"
        "import sys\n"
        f"sys.executable = {broken!r}\n"
        "spec = importlib.util.spec_from_file_location(\n"
        f"    'refusal_probe', {str(script)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "print('IMPORTED')\n"
    )
    proc = _run_child(code)

    assert proc.returncode != 0, proc.stdout
    assert label in proc.stderr, proc.stderr
    assert "which has no absolute form" in proc.stderr, proc.stderr
    assert repr(broken) in proc.stderr, proc.stderr
    assert str(script) in proc.stderr, proc.stderr
    assert "IMPORTED" not in proc.stdout, proc.stdout
