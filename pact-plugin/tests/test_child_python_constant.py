"""Contract tests for ``helpers.CHILD_PYTHON``.

The constant exists so a child launch names the interpreter absolutely no
matter how this process was started. These arms pin the three properties the
sweep depends on: the value is the running interpreter, it resolves a
relative process spelling, and a later chdir cannot change it.
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest

import helpers


def test_child_python_is_the_running_interpreter() -> None:
    assert isinstance(helpers.CHILD_PYTHON, str)
    assert os.path.isabs(helpers.CHILD_PYTHON)
    assert os.path.exists(helpers.CHILD_PYTHON)
    assert os.path.samefile(helpers.CHILD_PYTHON, sys.executable)


def test_reload_under_a_relative_spelling_resolves_the_absolute_path(
    monkeypatch, tmp_path: Path,
) -> None:
    original = sys.executable  # guard-allow-raw-binding
    real = os.path.abspath(original)  # guard-allow-raw-binding
    real_dir = os.path.dirname(real)  # guard-allow-raw-binding
    bindir = os.path.basename(real_dir)  # guard-allow-raw-binding
    physical = os.path.join(os.path.realpath(real_dir), os.path.basename(real))  # guard-allow-raw-binding
    # A symlink to the interpreter's directory plus a `..`-crossing relative
    # spelling: the kernel resolves `link` and then `..` against its target,
    # while lexical normalization cancels them and names a path that does not
    # exist. The construction makes the arm discriminate on any layout, not
    # only where the real interpreter path already contains a symlink. The
    # spelling stays relative to the process cwd (no chdir), so the finally
    # reload below cannot re-resolve the original spelling against a temp
    # directory.
    link = tmp_path / "link"
    os.symlink(real_dir, link)
    base = os.path.relpath(str(tmp_path), start=os.getcwd())
    spelling = os.path.join(  # guard-allow-raw-binding
        base, "link", os.pardir, bindir, os.path.basename(real))
    assert not os.path.exists(os.path.abspath(spelling)), (
        "the lexical spelling unexpectedly exists, so this arm measured "
        "nothing: " + os.path.abspath(spelling))
    monkeypatch.setattr(sys, "executable", spelling)
    try:
        reloaded = importlib.reload(helpers)
        assert reloaded.CHILD_PYTHON == physical, (
            reloaded.CHILD_PYTHON, physical)
        assert os.path.samefile(reloaded.CHILD_PYTHON, real)
    finally:
        monkeypatch.setattr(sys, "executable", original)
        importlib.reload(helpers)


def test_a_chdir_after_import_does_not_change_the_value(monkeypatch, tmp_path: Path) -> None:
    # Stability only: in a normal run sys.executable is already absolute, so
    # a call-time abspath would also pass this arm. The discriminating arm is
    # test_reload_under_a_relative_spelling_resolves_the_absolute_path.
    before = helpers.CHILD_PYTHON
    real = os.path.abspath(sys.executable)  # guard-allow-raw-binding
    monkeypatch.chdir(tmp_path)
    assert helpers.CHILD_PYTHON == before
    assert os.path.samefile(helpers.CHILD_PYTHON, real)


def test_a_relative_spelling_and_a_chdir_leave_the_constant_unchanged(
    monkeypatch, tmp_path: Path
) -> None:
    # Stability of the bound value: the constant was captured at import under
    # the real spelling, so replacing sys.executable and chdir'ing afterwards
    # cannot change it for any import-time capture. The discriminating arm is
    # test_reload_under_a_relative_spelling_resolves_the_absolute_path, which
    # reloads under the relative spelling.
    captured = helpers.CHILD_PYTHON
    real = os.path.abspath(sys.executable)  # guard-allow-raw-binding
    relative = os.path.join(os.curdir, os.path.relpath(real))  # guard-allow-raw-binding
    monkeypatch.setattr(sys, "executable", relative)
    monkeypatch.chdir(tmp_path)
    # Byte-identity, not a recomputed spelling: the bound value may be an
    # absolute-but-unnormalized sys.executable. samefile covers that form.
    assert helpers.CHILD_PYTHON == captured
    assert os.path.samefile(helpers.CHILD_PYTHON, real)


def test_a_broken_or_unresolvable_executable_is_refused_at_import(
        monkeypatch) -> None:
    """A bare name would make os.path.dirname('python3') empty and the
    realpath join name the working directory, so it is refused too. The
    component check refuses a NUL first (an ABSOLUTE NUL would otherwise
    pass os.path.isabs and be stored), and the wrapped resolution exists for
    a genuine OSError such as a relative spelling whose directory was
    removed; both surface as the same documented refusal rather than a bare
    resolution error or a stored unusable path."""
    original = sys.executable  # guard-allow-raw-binding
    for bad in ("", None, "python3", "a\x00b/bin/python3", "/a\x00b/bin/python3"):
        monkeypatch.setattr(sys, "executable", bad)
        try:
            with pytest.raises(RuntimeError) as caught:
                importlib.reload(helpers)
            assert "absolute interpreter path" in str(caught.value), caught.value
        finally:
            monkeypatch.setattr(sys, "executable", original)
            importlib.reload(helpers)


def test_a_missing_resolved_directory_is_the_documented_refusal(
        monkeypatch, tmp_path: Path) -> None:
    """realpath(strict=False) returns a dead path on POSIX, so the explicit
    existence check must refuse it instead of storing a path no child can
    launch. The wrapped OSError arm covers the resolution itself raising.

    The finally block restores the ABSOLUTE constant, not a saved spelling:
    the test has chdir'd to tmp_path, where a relative process spelling no
    longer resolves and the reload would raise.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "executable", os.path.join("missing-r66", "python3"))
    try:
        with pytest.raises(
                RuntimeError, match="needs a sys.executable") as caught:
            importlib.reload(helpers)
        assert "absolute interpreter path" in str(caught.value), caught.value
    finally:
        monkeypatch.setattr(sys, "executable", helpers.CHILD_PYTHON)
        importlib.reload(helpers)


def test_a_resolution_oserror_is_the_documented_refusal(monkeypatch) -> None:
    """The wrapped resolution covers a genuine OSError: a relative spelling
    whose directory was removed must surface the documented refusal, not a
    bare resolution exception. A NUL never reaches this branch because the
    component check refuses it first."""
    original_executable = sys.executable  # guard-allow-raw-binding
    original_realpath = os.path.realpath

    def missing(*args, **kwargs):
        raise OSError("the directory was removed")

    monkeypatch.setattr(sys, "executable", os.path.join("gone", "python3"))
    monkeypatch.setattr(os.path, "realpath", missing)
    try:
        with pytest.raises(
                RuntimeError, match="needs a sys.executable") as caught:
            importlib.reload(helpers)
        assert "absolute interpreter path" in str(caught.value), caught.value
    finally:
        monkeypatch.setattr(os.path, "realpath", original_realpath)
        monkeypatch.setattr(sys, "executable", original_executable)
        importlib.reload(helpers)
