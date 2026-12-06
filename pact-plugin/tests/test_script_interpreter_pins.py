"""Child-process pins for the shipped scripts' absolute-interpreter constants.

``scripts/run_fast_suite.py`` and ``scripts/verify_full_collection.py`` capture
``_ABSOLUTE_PYTHON`` at import and use it where their child argv is built.
Those uses are correct only while they exist: with an already-absolute
interpreter every other test stays green if one is dropped, and the defect
returns only for a user who starts the tools through a relative PATH entry.
These arms start the child the way such a user does, drive each script to its
launch seam, and assert the argv it would launch names the interpreter
absolutely.

The arms read the REAL scripts and assert that the argv each one captures
names the interpreter absolutely.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

import ci_contract
from helpers import CHILD_PYTHON, env_without_pytest_vars

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN_ROOT.parent
RUNNER = REPO_ROOT / "scripts" / "run_fast_suite.py"
VERIFIER = REPO_ROOT / "scripts" / "verify_full_collection.py"


@pytest.fixture(autouse=True)
def _source_checkout():
    """The repo-level ``scripts/`` tree exists only in a source checkout.

    In an installed plugin cache those paths do not exist, so every arm skips
    loudly (``require_root``'s contract) instead of failing with a file error.
    """
    ci_contract.require_root("the shipped scripts' interpreter pins")


def _relative_path_entry() -> str:
    entry = os.path.relpath(
        os.path.dirname(CHILD_PYTHON), start=str(PLUGIN_ROOT))
    return entry


def _run_child(code: str, cwd: Path = PLUGIN_ROOT,
               path_entry: str | None = None) -> subprocess.CompletedProcess:
    env = env_without_pytest_vars()
    entry = _relative_path_entry() if path_entry is None else path_entry
    env["PATH"] = entry + os.pathsep + env.get("PATH", "")
    return subprocess.run(
        [os.path.basename(CHILD_PYTHON), "-c", code],  # guard-allow-relative-program
        cwd=str(cwd), capture_output=True, text=True, timeout=120,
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


def _constant_probe(script: Path) -> str:
    """Child source that imports a shipped script and prints its constant.

    The child also prints the PHYSICAL and LEXICAL resolutions of its own
    spelling, so the parent can assert the constant names the physical file
    and differs from the abspath-collapsed path without assuming where
    ``tmp_path`` sits in the filesystem.
    """
    return f'''\
import importlib.util
import os
import sys

spec = importlib.util.spec_from_file_location("constant_probe", {str(script)!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

dirname = os.path.dirname(sys.executable)
name = os.path.basename(sys.executable)
print("EXECUTABLE", sys.executable)
print("CONSTANT", module._ABSOLUTE_PYTHON)
print("PHYSICAL", os.path.join(os.path.realpath(dirname), name))
print("LEXICAL", os.path.join(os.path.abspath(dirname), name))
'''


@pytest.mark.parametrize("script", [RUNNER, VERIFIER],
                         ids=["fast-suite", "full-collection"])
def test_the_relative_branch_resolves_the_physical_directory(
        script: Path, tmp_path: Path) -> None:
    """A relative spelling through a symlink must resolve PHYSICALLY.

    The PATH entry ``../link/venvbin`` resolves through the kernel to
    ``tmp/deeper/anchor/venvbin``, because ``link`` is a symlink to
    ``deeper/anchor``; a lexical abspath keeps ``link`` unresolved and names
    ``tmp/link/venvbin``. The imported constant must name the physical
    directory + basename, samefile with the real interpreter, and must differ
    from the lexical path. Substituting ``abspath`` for ``realpath`` in the
    relative branch therefore reddens this arm.

    ``link/../venvbin`` (a ``..`` immediately after the symlink) is NOT usable:
    CPython's PATH search normalizes the literal entry lexically, so the entry
    names no binary it can use; the search falls through to the next PATH entry
    and the child's ``sys.executable`` is that fallback interpreter (measured:
    ``/usr/bin/python3`` in review, an absolute fallback path in a local
    probe), not the interpreter this arm means to launch. The construction
    therefore cannot measure the relative branch. The leading ``..`` here
    survives that search and keeps the child on the intended interpreter.
    """
    physical_bin = tmp_path / "deeper" / "anchor" / "venvbin"
    physical_bin.mkdir(parents=True)
    child_dir = tmp_path / "child"
    child_dir.mkdir()
    (tmp_path / "link").symlink_to(os.path.join("deeper", "anchor"))
    name = os.path.basename(CHILD_PYTHON)
    (physical_bin / name).symlink_to(CHILD_PYTHON)
    path_entry = os.path.join(os.pardir, "link", "venvbin")
    proc = _run_child(_constant_probe(script), cwd=child_dir,
                      path_entry=path_entry)

    assert proc.returncode == 0, proc.stderr
    executable = _printed(proc.stdout, "EXECUTABLE")
    assert not os.path.isabs(executable), executable
    assert os.pardir in Path(executable).parts, (
        "the child's spelling lost the leading '..', so this arm measures "
        "nothing: " + executable)
    constant = _printed(proc.stdout, "CONSTANT")
    physical = _printed(proc.stdout, "PHYSICAL")
    lexical = _printed(proc.stdout, "LEXICAL")
    assert physical != lexical, (physical, lexical)
    assert constant == physical, (constant, physical)
    assert os.path.isabs(constant), constant
    assert os.path.exists(constant), constant
    assert os.path.samefile(constant, CHILD_PYTHON), constant
    assert constant != lexical, (constant, lexical)


@pytest.mark.parametrize(
    "broken", ["", None, "python3", "a\x00b/bin/python3", "/a\x00b/bin/python3"],
    ids=["empty", "non-string", "bare-name", "nul", "absolute-nul"])
@pytest.mark.parametrize("script,label", [
    (RUNNER, "cannot launch the fast suite"),
    (VERIFIER, "cannot run the full-collection guard"),
], ids=["fast-suite", "full-collection"])
def test_a_broken_executable_is_refused_at_import(
        script: Path, label: str, broken: str | None) -> None:
    """A sys.executable with no absolute form, including a NUL-containing
    one, is refused when the script is imported, before it can build a child
    argv from the working directory; the component check refuses the NUL
    before realpath, and the wrapped resolution covers a genuine OSError.

    The refusal is an import-time raise, so its traceback is expected; this
    arm asserts the named message and the script's own path, not the absence
    of a traceback, and pins the documented refusal type.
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
    assert "absolute interpreter path" in proc.stderr, proc.stderr
    assert repr(broken) in proc.stderr, proc.stderr
    assert str(script) in proc.stderr, proc.stderr
    assert "IMPORTED" not in proc.stdout, proc.stdout
    assert "RuntimeError" in proc.stderr, proc.stderr
    assert "ValueError" not in proc.stderr, proc.stderr


@pytest.mark.parametrize("script,label", [
    (RUNNER, "cannot launch the fast suite"),
    (VERIFIER, "cannot run the full-collection guard"),
], ids=["fast-suite", "full-collection"])
def test_a_relative_spelling_under_a_missing_directory_is_refused(
        script: Path, label: str, tmp_path: Path) -> None:
    """realpath(strict=False) returns a dead path on POSIX; the explicit
    existence check must raise the documented refusal before a child launch
    names a missing interpreter."""
    code = (
        "import importlib.util\n"
        "import sys\n"
        "sys.executable = 'missing-r66/python3'\n"
        "spec = importlib.util.spec_from_file_location(\n"
        f"    'missing_probe', {str(script)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "print('IMPORTED')\n"
    )
    proc = _run_child(code, cwd=tmp_path,
                      path_entry=os.path.dirname(CHILD_PYTHON))

    assert proc.returncode != 0, proc.stdout
    assert label in proc.stderr, proc.stderr
    assert "which has no absolute form" in proc.stderr, proc.stderr
    assert "absolute interpreter path" in proc.stderr, proc.stderr
    assert "IMPORTED" not in proc.stdout, proc.stdout


@pytest.mark.parametrize("script,label", [
    (RUNNER, "cannot launch the fast suite"),
    (VERIFIER, "cannot run the full-collection guard"),
], ids=["fast-suite", "full-collection"])
def test_a_resolution_oserror_is_the_documented_refusal(
        script: Path, label: str) -> None:
    """The wrapped resolution covers a genuine OSError: a relative spelling
    whose directory was removed must surface the documented RuntimeError,
    not a bare resolution exception. A NUL never reaches this branch because
    the component check refuses it first."""
    code = (
        "import importlib.util\n"
        "import os\n"
        "import sys\n"
        "original = os.path.realpath\n"
        "def _missing(path, *args, **kwargs):\n"
        "    if str(path).endswith('gone'):\n"
        "        raise OSError('the directory was removed')\n"
        "    return original(path, *args, **kwargs)\n"
        "os.path.realpath = _missing\n"
        "sys.executable = 'gone/python3'\n"
        "spec = importlib.util.spec_from_file_location(\n"
        f"    'oserror_probe', {str(script)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "print('IMPORTED')\n"
    )
    proc = _run_child(code)

    assert proc.returncode != 0, proc.stdout
    assert label in proc.stderr, proc.stderr
    assert "which has no absolute form" in proc.stderr, proc.stderr
    assert "absolute interpreter path" in proc.stderr, proc.stderr
    assert "OSError" not in proc.stderr, proc.stderr
    assert "IMPORTED" not in proc.stdout, proc.stdout
    assert "RuntimeError" in proc.stderr, proc.stderr
