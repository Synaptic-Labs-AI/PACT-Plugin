"""Contract tests for ``archive_pin._ABSOLUTE_PYTHON``.

The shipped module captures the running interpreter once at import, so a child
launched from another cwd still names it absolutely. These arms pin the four
properties that contract rests on, each in a fresh subprocess because two of
them (the refusal arms) must run before the module is imported:

  * a relative process spelling is captured absolutely and survives a chdir;
  * an already-absolute spelling is passed through BYTE-IDENTICALLY;
  * an empty ``sys.executable`` is refused at import, not launched as the cwd;
  * a non-string ``sys.executable`` is refused with a clear message rather
    than failing inside ``os.path.isabs``.

No module state is shared with the parent: ``archive_pin`` is imported
deliberately inside each child, after the interpreter spelling is set.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from helpers import CHILD_PYTHON

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"


def _run_child(program: str, code: str, **kwargs) -> subprocess.CompletedProcess:
    # SCRIPTS_DIR travels in the child's PYTHONPATH instead of a path mutation
    # in the child code: the path-setup pin refuses new carriers.
    child_env = dict(kwargs.pop("env", os.environ))
    existing = child_env.get("PYTHONPATH")
    child_env["PYTHONPATH"] = (
        str(SCRIPTS_DIR) + (os.pathsep + existing if existing else "")
    )
    return subprocess.run(
        [program, "-c", code],
        cwd=str(PLUGIN_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        env=child_env,
        **kwargs,
    )


def _printed(stdout: str, label: str) -> str:
    for line in stdout.splitlines():
        if line.startswith(label + " "):
            return line[len(label) + 1:]
    raise AssertionError(f"child never printed {label!r}: {stdout!r}")


def test_relative_spelling_is_captured_absolutely_and_survives_a_chdir(
    tmp_path: Path,
) -> None:
    real = CHILD_PYTHON
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    # A PATH entry RELATIVE to the child's cwd is the only launch spelling that
    # leaves sys.executable relative; a relative argv[0] is made absolute by
    # CPython. Non-vacuity is asserted on the child's printed spelling.
    relative_bin = os.path.relpath(os.path.dirname(real), start=str(PLUGIN_ROOT))
    assert not os.path.isabs(relative_bin)
    env = dict(os.environ)
    env["PATH"] = relative_bin + os.pathsep + env.get("PATH", "")

    code = (
        "import os, sys\n"
        "import archive_pin\n"
        "value = archive_pin._ABSOLUTE_PYTHON\n"
        "assert os.path.isabs(value), value\n"
        "assert os.path.samefile(value, sys.executable), "
        "(value, sys.executable)\n"
        "before = value\n"
        f"os.chdir({str(elsewhere)!r})\n"
        "assert archive_pin._ABSOLUTE_PYTHON == before, "
        "archive_pin._ABSOLUTE_PYTHON\n"
        "print('EXECUTABLE', sys.executable)\n"
        "print('VALUE', before)\n"
    )
    proc = _run_child(os.path.basename(real), code, env=env)

    assert proc.returncode == 0, proc.stderr
    assert not os.path.isabs(_printed(proc.stdout, "EXECUTABLE")), (
        "the child's sys.executable was absolute, so this arm measured "
        "nothing: " + proc.stdout)
    value = _printed(proc.stdout, "VALUE")
    assert os.path.isabs(value)
    assert os.path.samefile(value, real)


def test_an_already_absolute_spelling_passes_through_byte_identically() -> None:
    real = CHILD_PYTHON
    # A relative argv[0] containing a slash is made absolute by CPython and its
    # `..` components are preserved, so the child reports an absolute but
    # UNNORMALIZED sys.executable -- exactly the spelling the isabs branch must
    # leave alone. (An absolute argv[0] is normalized by CPython itself, so it
    # cannot produce this case.) The spelling steps out to the plugin root's
    # PARENT first, so it always carries `..`; a plain relpath from the plugin
    # root has none when the interpreter sits under it (a venv at
    # pact-plugin/.venv), which would make this arm red for a layout reason.
    relative = os.path.join(
        os.pardir, os.path.relpath(real, start=str(PLUGIN_ROOT.parent)))
    assert not os.path.isabs(relative)
    assert relative.split(os.sep)[0] == os.pardir

    code = (
        "import os, sys\n"
        "assert os.path.isabs(sys.executable), sys.executable\n"
        "import archive_pin\n"
        "assert archive_pin._ABSOLUTE_PYTHON == sys.executable, (\n"
        "    archive_pin._ABSOLUTE_PYTHON, sys.executable)\n"
        "print('EXECUTABLE', sys.executable)\n"
        "print('VALUE', archive_pin._ABSOLUTE_PYTHON)\n"
    )
    proc = _run_child(relative, code)

    assert proc.returncode == 0, proc.stderr
    executable = _printed(proc.stdout, "EXECUTABLE")
    assert os.path.isabs(executable)
    assert os.path.normpath(executable) != executable, (
        "the child's sys.executable was normalized, so the byte-identity arm "
        "measured nothing: " + executable)
    assert _printed(proc.stdout, "VALUE") == executable


def test_empty_executable_is_refused_at_import_instead_of_launching_the_cwd() -> (
        None):
    code = (
        "import sys\n"
        "sys.executable = ''\n"
        "import archive_pin\n"
    )
    proc = _run_child(CHILD_PYTHON, code)

    assert proc.returncode != 0
    assert "cannot launch the memory CLI" in proc.stderr
    assert "which has no absolute form" in proc.stderr
    assert "''" in proc.stderr


def test_non_string_executable_is_refused_with_the_clear_message() -> None:
    code = (
        "import sys\n"
        "sys.executable = None\n"
        "import archive_pin\n"
    )
    proc = _run_child(CHILD_PYTHON, code)

    assert proc.returncode != 0
    assert "which has no absolute form" in proc.stderr
    assert "TypeError" not in proc.stderr, (
        "the refusal did not fire before os.path.isabs: " + proc.stderr)
