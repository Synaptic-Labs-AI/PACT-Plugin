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
    monkeypatch,
) -> None:
    original = sys.executable
    real = os.path.abspath(original)
    physical = os.path.join(
        os.path.realpath(os.path.dirname(real)), os.path.basename(real))
    relative = os.path.join(os.curdir, os.path.relpath(real))
    assert not os.path.isabs(relative)
    monkeypatch.setattr(sys, "executable", relative)
    try:
        reloaded = importlib.reload(helpers)
        # A relative spelling resolves its directory physically, so the
        # reloaded value equals the physical form (which differs from the
        # abspath spelling when a directory component is a symlink) and is
        # the same file as the interpreter. The equality is what a lexical
        # abspath implementation fails.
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
    real = os.path.abspath(sys.executable)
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
    real = os.path.abspath(sys.executable)
    relative = os.path.join(os.curdir, os.path.relpath(real))
    assert not os.path.isabs(relative)
    monkeypatch.setattr(sys, "executable", relative)
    monkeypatch.chdir(tmp_path)
    # Byte-identity, not a recomputed spelling: the bound value may be an
    # absolute-but-unnormalized sys.executable. samefile covers that form.
    assert helpers.CHILD_PYTHON == captured
    assert os.path.samefile(helpers.CHILD_PYTHON, real)


def test_a_non_string_or_empty_executable_is_refused_at_import(monkeypatch) -> None:
    original = sys.executable
    for bad in ("", None):
        monkeypatch.setattr(sys, "executable", bad)
        try:
            with pytest.raises(RuntimeError):
                importlib.reload(helpers)
        finally:
            monkeypatch.setattr(sys, "executable", original)
            importlib.reload(helpers)
