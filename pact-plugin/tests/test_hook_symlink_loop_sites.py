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


def _resolve_as_python_3_12(monkeypatch):
    """Path.resolve as Python 3.12 runs it on a symlink loop: RuntimeError,
    on any interpreter (a later Python returns the looped path instead)."""
    import errno

    real = Path.resolve

    def resolve(self, strict=False):
        found = real(self, strict=strict)
        try:
            os.stat(found)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise RuntimeError(f"Symlink loop from {str(self)!r}") from exc
        return found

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
    else:
        _resolve_as_python_3_12(monkeypatch)
    return request.param


def test_the_stand_in_resolves_a_loop_as_its_python_does(tmp_path, python):
    """Control for the `python` fixture: under "3.12" a loop raises
    RuntimeError, under "3.13" it comes back unresolved, whatever Python runs
    the suite."""
    looped = _loop(tmp_path / "f")
    if python == "3.12":
        with pytest.raises(RuntimeError):
            looped.resolve()
    else:
        assert looped.resolve() == Path(os.path.abspath(looped))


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


def test_a_looped_gitdir_does_not_name_the_common_dir(tmp_path, python):
    """The backlog's worktree roots keep a recorded checkout only when its
    `.git` names the repository's git dir (`_names_common_dir`). A `.git`
    file naming a looped path against a looped common dir is no match.
    RED WHEN backlog resolves with a bare Path.resolve: on 3.13 the two
    unresolved loops compare equal and the checkout would join the roots."""
    from shared import backlog

    looped = _loop(tmp_path / "links")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".git").write_text(f"gitdir: {looped}\n", encoding="utf-8")
    real = tmp_path / "real-git"
    real.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / ".git").write_text(f"gitdir: {real}\n", encoding="utf-8")
    assert backlog._names_common_dir(str(other), real) is True  # control
    assert backlog._names_common_dir(str(checkout), looped) is False


def test_a_looped_first_listed_worktree_is_not_the_root(tmp_path, python):
    """`_lists_first` decides whether the listed worktrees are the root's.
    A looped first record raises, so the caller falls back to the root alone.
    RED WHEN it resolves with a bare Path.resolve: on 3.13 a looped root and
    record compare equal and the listing would be taken as the root's."""
    from shared import backlog

    looped = _loop(tmp_path / "links")
    git_dir = tmp_path / "git"
    git_dir.mkdir()
    main = tmp_path / "main"
    main.mkdir()
    assert backlog._lists_first([[f"worktree {main}"]], main, git_dir) is True  # control
    with pytest.raises(RuntimeError):
        backlog._lists_first([[f"worktree {looped}"]], looped, git_dir)


def test_a_looped_edit_target_is_not_the_project_claude_md(tmp_path, monkeypatch, python):
    """RED WHEN claude_md_manager resolves with a bare Path.resolve: on 3.13
    a looped target and a looped session document compare equal and the
    edit would be gated as a project CLAUDE.md edit."""
    import staleness
    from shared.claude_md_manager import match_project_claude_md

    real = tmp_path / "proj" / "CLAUDE.md"
    real.parent.mkdir()
    real.write_text("x", encoding="utf-8")
    monkeypatch.setattr(staleness, "resolve_session_claude_md_path", lambda: real)
    assert match_project_claude_md(str(real)) == real.resolve()  # control
    looped = _loop(tmp_path / "links")
    monkeypatch.setattr(staleness, "resolve_session_claude_md_path", lambda: looped)
    assert match_project_claude_md(str(looped)) is None
