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

All arms except ``test_the_launch_names_the_captured_constant`` import
``archive_pin`` inside a fresh child, after the interpreter spelling is set, so
no module state is shared with the parent. That one arm runs in-process and
patches ``archive_pin._MEMORY_CLI`` and ``subprocess.run`` as seams; it cannot
see a launch-site revert, and the relative-PATH child arm is its acceptance arm
for that.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from helpers import CHILD_PYTHON

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"


def _run_child(program: str, code: str, cwd: Path = PLUGIN_ROOT,
               **kwargs) -> subprocess.CompletedProcess:
    # SCRIPTS_DIR travels in the child's PYTHONPATH instead of a path mutation
    # in the child code: the path-setup pin refuses new carriers.
    child_env = dict(kwargs.pop("env", os.environ))
    existing = child_env.get("PYTHONPATH")
    child_env["PYTHONPATH"] = (
        str(SCRIPTS_DIR) + (os.pathsep + existing if existing else "")
    )
    return subprocess.run(
        [program, "-c", code],
        cwd=str(cwd),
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
    proc = _run_child(os.path.basename(real), code, env=env)  # guard-allow-relative-program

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

    code = (
        "import os, sys\n"
        "assert os.path.isabs(sys.executable), sys.executable\n"
        "import archive_pin\n"
        "assert archive_pin._ABSOLUTE_PYTHON == sys.executable, (\n"
        "    archive_pin._ABSOLUTE_PYTHON, sys.executable)\n"
        "print('EXECUTABLE', sys.executable)\n"
        "print('VALUE', archive_pin._ABSOLUTE_PYTHON)\n"
    )
    proc = _run_child(relative, code)  # guard-allow-relative-program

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
    assert "absolute interpreter path" in proc.stderr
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


def test_a_relative_spelling_under_a_missing_directory_is_refused(
        tmp_path: Path) -> None:
    """realpath(strict=False) returns a dead path on POSIX; the explicit
    existence check must raise the documented refusal, not store it."""
    code = (
        "import sys\n"
        "sys.executable = 'missing-r66/python3'\n"
        "import archive_pin\n")
    proc = _run_child(CHILD_PYTHON, code, cwd=tmp_path)

    assert proc.returncode != 0
    assert "cannot launch the memory CLI" in proc.stderr
    assert "which has no absolute form" in proc.stderr
    assert "absolute interpreter path" in proc.stderr


def test_a_resolution_oserror_is_the_documented_refusal() -> None:
    """The wrapped resolution covers a genuine OSError: a relative spelling
    whose directory was removed must surface the documented RuntimeError,
    not a bare resolution exception. A NUL never reaches this branch because
    the component check refuses it first."""
    code = (
        "import os, sys\n"
        "original = os.path.realpath\n"
        "def _missing(path, *args, **kwargs):\n"
        "    if str(path).endswith('gone'):\n"
        "        raise OSError('the directory was removed')\n"
        "    return original(path, *args, **kwargs)\n"
        "os.path.realpath = _missing\n"
        "sys.executable = 'gone/python3'\n"
        "import archive_pin\n")
    proc = _run_child(CHILD_PYTHON, code)

    assert proc.returncode != 0
    assert "cannot launch the memory CLI" in proc.stderr
    assert "which has no absolute form" in proc.stderr
    assert "absolute interpreter path" in proc.stderr
    assert "OSError" not in proc.stderr, proc.stderr


def test_bare_name_executable_is_refused_at_import() -> None:
    """A bare name has no directory component; the refusal must fire rather
    than naming <cwd>/python3."""
    code = (
        "import sys\n"
        "sys.executable = 'python3'\n"
        "import archive_pin\n"
    )
    proc = _run_child(CHILD_PYTHON, code)

    assert proc.returncode != 0
    assert "cannot launch the memory CLI" in proc.stderr
    assert "which has no absolute form" in proc.stderr
    assert "'python3'" in proc.stderr


def test_nul_executable_is_refused_with_the_documented_type() -> None:
    """A relative NUL is refused by the component check before realpath; the
    import must surface the documented refusal instead of a bare ValueError.
    The wrapped resolution itself covers a genuine OSError."""
    code = (
        "import sys\n"
        "sys.executable = 'a\\x00b/bin/python3'\n"
        "import archive_pin\n"
    )
    proc = _run_child(CHILD_PYTHON, code)

    assert proc.returncode != 0
    assert "cannot launch the memory CLI" in proc.stderr
    assert "which has no absolute form" in proc.stderr
    assert repr("a\x00b/bin/python3") in proc.stderr
    assert "RuntimeError" in proc.stderr
    assert "ValueError" not in proc.stderr


def test_absolute_nul_executable_is_refused_with_the_documented_type() -> None:
    """An ABSOLUTE NUL passes os.path.isabs and the passthrough would store
    it; the component check must refuse it before that branch."""
    code = (
        "import sys\n"
        "sys.executable = '/a\\x00b/bin/python3'\n"
        "import archive_pin\n"
    )
    proc = _run_child(CHILD_PYTHON, code)

    assert proc.returncode != 0
    assert "cannot launch the memory CLI" in proc.stderr
    assert "which has no absolute form" in proc.stderr
    assert repr("/a\x00b/bin/python3") in proc.stderr
    assert "RuntimeError" in proc.stderr
    assert "ValueError" not in proc.stderr


def test_the_launch_names_the_captured_constant(
        tmp_path: Path, monkeypatch) -> None:
    """The launch seam builds argv[0] from ``_ABSOLUTE_PYTHON``, not from a
    fresh ``sys.executable`` lookup. This is a seam-identity check: in a
    normal-spelled pytest process ``sys.executable`` is absolute, so the arm
    cannot see a revert of archive_pin's launch line; the relative-PATH child
    arm below is the one that reddens under that revert. The interceptors in
    test_archive_pin.py compare program identity after ``os.path.abspath``,
    which a raw absolute spelling also satisfies.
    """
    import archive_pin

    cli = tmp_path / "cli.py"
    cli.write_text("", encoding="utf-8")
    monkeypatch.setattr(archive_pin, "_MEMORY_CLI", cli)
    captured = {}

    class _Launched(Exception):
        pass

    def _capture(argv, **kwargs):
        captured["argv"] = list(argv)
        raise _Launched()

    monkeypatch.setattr(archive_pin.subprocess, "run", _capture)
    with pytest.raises(_Launched):
        archive_pin._run_memory_cli(["get", "x"], db_path=None)

    argv0 = captured["argv"][0]
    assert os.path.isabs(argv0), argv0
    assert argv0 == archive_pin._ABSOLUTE_PYTHON, (
        argv0, archive_pin._ABSOLUTE_PYTHON)
    assert os.path.samefile(argv0, CHILD_PYTHON), argv0


def test_the_launch_is_spelling_independent_in_a_relative_path_child(
        tmp_path: Path) -> None:
    """The same seam in a child whose ``sys.executable`` is relative.

    A raw ``sys.executable`` there would put a relative argv[0] into the
    launch; the captured constant keeps it absolute. This is the acceptance
    arm for a launch-site revert: the in-process arm above cannot see one,
    because the pytest process's own spelling is absolute.
    """
    real = CHILD_PYTHON
    relative_bin = os.path.relpath(os.path.dirname(real), start=str(PLUGIN_ROOT))
    env = dict(os.environ)
    env["PATH"] = relative_bin + os.pathsep + env.get("PATH", "")
    cli = tmp_path / "cli.py"
    cli.write_text("", encoding="utf-8")

    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "import archive_pin\n"
        f"archive_pin._MEMORY_CLI = Path({str(cli)!r})\n"
        "captured = {}\n"
        "class _Launched(Exception):\n"
        "    pass\n"
        "def _capture(argv, **kwargs):\n"
        "    captured['argv'] = list(argv)\n"
        "    raise _Launched()\n"
        "archive_pin.subprocess.run = _capture\n"
        "try:\n"
        "    archive_pin._run_memory_cli(['get', 'x'], db_path=None)\n"
        "except _Launched:\n"
        "    pass\n"
        "print('EXECUTABLE', sys.executable)\n"
        "print('VALUE', archive_pin._ABSOLUTE_PYTHON)\n"
        "print('ARGV0', captured['argv'][0])\n"
    )
    proc = _run_child(os.path.basename(real), code, env=env)  # guard-allow-relative-program

    assert proc.returncode == 0, proc.stderr
    executable = _printed(proc.stdout, "EXECUTABLE")
    assert not os.path.isabs(executable), (
        "the child's sys.executable was absolute, so this arm measured "
        "nothing: " + proc.stdout)
    value = _printed(proc.stdout, "VALUE")
    argv0 = _printed(proc.stdout, "ARGV0")
    assert os.path.isabs(value), value
    assert os.path.isabs(argv0), argv0
    assert argv0 == value, (argv0, value)
    assert os.path.samefile(argv0, real), argv0


def test_the_relative_branch_resolves_the_physical_directory(
        tmp_path: Path) -> None:
    """A relative spelling through a symlink must resolve PHYSICALLY.

    The PATH entry ``../link/venvbin`` resolves through the kernel to
    ``tmp/deeper/anchor/venvbin``, because ``link`` is a symlink to
    ``deeper/anchor``; a lexical abspath keeps ``link`` unresolved and names
    ``tmp/link/venvbin``. ``_ABSOLUTE_PYTHON`` must name the physical
    directory + basename, samefile with the real interpreter, and differ from
    the lexical path, so substituting ``abspath`` for ``realpath`` in
    archive_pin reddens this arm.

    ``link/../venvbin`` (a ``..`` immediately after the symlink) is NOT
    usable: CPython's PATH search normalizes the literal entry lexically, so
    the entry names no binary it can use; the search falls through to the next
    PATH entry and the child's ``sys.executable`` is that fallback interpreter
    (measured), not the one this arm means to launch. The leading ``..`` here
    survives that search.
    """
    physical_bin = tmp_path / "deeper" / "anchor" / "venvbin"
    physical_bin.mkdir(parents=True)
    child_dir = tmp_path / "child"
    child_dir.mkdir()
    (tmp_path / "link").symlink_to(os.path.join("deeper", "anchor"))
    name = os.path.basename(CHILD_PYTHON)
    (physical_bin / name).symlink_to(CHILD_PYTHON)
    env = dict(os.environ)
    env["PATH"] = (
        os.path.join(os.pardir, "link", "venvbin") + os.pathsep
        + env.get("PATH", ""))
    code = (
        "import os, sys\n"
        "import archive_pin\n"
        "dirname = os.path.dirname(sys.executable)\n"
        "name = os.path.basename(sys.executable)\n"
        "print('EXECUTABLE', sys.executable)\n"
        "print('VALUE', archive_pin._ABSOLUTE_PYTHON)\n"
        "print('PHYSICAL', os.path.join(os.path.realpath(dirname), name))\n"
        "print('LEXICAL', os.path.join(os.path.abspath(dirname), name))\n"
    )
    proc = _run_child(name, code, cwd=child_dir, env=env)  # guard-allow-relative-program

    assert proc.returncode == 0, proc.stderr
    executable = _printed(proc.stdout, "EXECUTABLE")
    assert not os.path.isabs(executable), executable
    assert os.pardir in Path(executable).parts, (
        "the child's spelling lost the leading '..', so this arm measures "
        "nothing: " + executable)
    value = _printed(proc.stdout, "VALUE")
    physical = _printed(proc.stdout, "PHYSICAL")
    lexical = _printed(proc.stdout, "LEXICAL")
    assert physical != lexical, (physical, lexical)
    assert value == physical, (value, physical)
    assert os.path.isabs(value), value
    assert os.path.exists(value), value
    assert os.path.samefile(value, CHILD_PYTHON), value
    assert value != lexical, (value, lexical)
