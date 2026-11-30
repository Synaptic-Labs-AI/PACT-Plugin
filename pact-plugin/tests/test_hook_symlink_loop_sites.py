"""
Location: pact-plugin/tests/test_hook_symlink_loop_sites.py
Summary: The hook-side containment checks treat a symlink loop as a path
that will not resolve on every Python. Python 3.12's Path.resolve raises
RuntimeError on a loop; 3.13 returns the looped path unresolved, which sits
lexically under the root and would pass a parents check. Each check resolves
through shared.git_helpers.loopfree_resolve, which raises on both.
Used by: the test suite; no production code imports it.
"""

import os
from pathlib import Path

import pytest


def _resolve_as_python_3_13(monkeypatch):
    """Path.resolve as Python 3.13 runs it on a symlink loop: the path comes
    back unresolved instead of raising RuntimeError (measured, 3.13.18)."""
    real = Path.resolve

    def resolve(self, strict=False):
        try:
            return real(self, strict=strict)
        except RuntimeError:
            return Path(os.path.abspath(self))

    monkeypatch.setattr(Path, "resolve", resolve)


def _loop(folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "loop-a").symlink_to(folder / "loop-b")
    (folder / "loop-b").symlink_to(folder / "loop-a")
    return folder / "loop-a"


@pytest.fixture(params=["3.12", "3.13"])
def python(request, monkeypatch):
    if request.param == "3.13":
        _resolve_as_python_3_13(monkeypatch)
    return request.param


def test_a_looped_previous_session_dir_is_refused(tmp_path, monkeypatch, python):
    """RED WHEN session_resume resolves with a bare Path.resolve."""
    from shared.session_resume import _validate_under_pact_sessions

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    sessions = tmp_path / "cfg" / "pact-sessions"
    looped = _loop(sessions / "slug")
    (sessions / "slug" / "real").mkdir()
    assert _validate_under_pact_sessions(str(sessions / "slug" / "real")) is not None  # control
    assert _validate_under_pact_sessions(str(looped)) is None


def test_a_looped_harvest_session_dir_is_not_contained(tmp_path, monkeypatch, python):
    """RED WHEN pact_harvest resolves with a bare Path.resolve."""
    from shared.pact_harvest import _session_dir_is_contained

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    sessions = tmp_path / "cfg" / "pact-sessions"
    looped = _loop(sessions / "slug")
    (sessions / "slug" / "real").mkdir()
    assert _session_dir_is_contained(str(sessions / "slug" / "real")) is True  # control
    assert _session_dir_is_contained(str(looped)) is False


def test_a_looped_target_is_not_inside_the_declared_project_dir(tmp_path, monkeypatch, python):
    """RED WHEN working_memory resolves with a bare Path.resolve."""
    from scripts.working_memory import _target_is_inside_the_declared_project_dir

    project = tmp_path / "proj"
    looped = _loop(project)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    assert _target_is_inside_the_declared_project_dir(project / "CLAUDE.md") is True  # control
    assert _target_is_inside_the_declared_project_dir(looped) is False
