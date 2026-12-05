"""
Location: pact-plugin/tests/test_scope_symlink_loop.py
Summary: Pins that project_scope's scope predicates REFUSE (return False)
         when `Path.resolve()` raises RuntimeError, which is what Pythons
         before 3.13 raise on a symlink loop; they must never propagate it.
         The session-dir check and the declared-project containment check
         must refuse the same way.
Used by: pytest. Exercises hooks/shared/project_scope.py
         `stays_in_declared_project` and `same_repository`,
         hooks/shared/session_resume.py `_validate_under_pact_sessions`, and
         skills/pact-memory/scripts/working_memory.py
         `_target_is_inside_the_declared_project_dir`.

The patched arms raise RuntimeError on every interpreter, so they are red on
any Python when the `RuntimeError` catches are reverted. The real-loop arm
reproduces the shape itself; project_scope resolves through
`git_helpers.loopfree_resolve`, which raises RuntimeError on a loop on every
Python (3.13's resolve returns the looped path instead), so it is red on a
revert everywhere.

The last arms run `git_helpers.loopfree_resolve` itself on symlink loops made
on disk, with `Path.resolve` as the running interpreter ships it. They hold
on a Python whose resolve raises on a loop and on one whose resolve returns
the looped path.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from shared import project_scope
from shared.git_helpers import loopfree_resolve


@pytest.fixture
def loop(tmp_path):
    first = tmp_path / "loop-a"
    second = tmp_path / "loop-b"
    first.symlink_to(second, target_is_directory=True)
    second.symlink_to(first, target_is_directory=True)
    return first


def _raise_on(monkeypatch, victim: Path):
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if str(self) == str(victim):
            raise RuntimeError(f"Symlink loop from {self!r}")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)


def test_a_looping_declaration_is_refused(tmp_path, monkeypatch):
    declared = tmp_path / "declared"
    declared.mkdir()
    _raise_on(monkeypatch, declared)

    assert project_scope.stays_in_declared_project(
        declared, tmp_path, tmp_path / "CLAUDE.md"
    ) is False


def test_a_looping_resolved_root_is_refused(tmp_path, monkeypatch):
    declared = tmp_path / "declared"
    declared.mkdir()
    resolved = tmp_path / "resolved"
    resolved.mkdir()
    _raise_on(monkeypatch, resolved)

    assert project_scope.stays_in_declared_project(
        declared, resolved, resolved / "CLAUDE.md"
    ) is False


def test_same_repository_refuses_a_looping_base(tmp_path, monkeypatch):
    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.setattr(
        project_scope, "_rev_parse_path", lambda directory, flag: tmp_path / ".git"
    )
    _raise_on(monkeypatch, base)

    assert project_scope.same_repository(tmp_path, base) is False


def test_a_real_symlink_loop_never_raises(tmp_path, loop):
    """The measured shape: on Python 3.12, `stays_in_declared_project(loop,
    ...)` raised RuntimeError before the fix."""
    assert project_scope.stays_in_declared_project(
        loop, tmp_path, tmp_path / "CLAUDE.md"
    ) is False
    assert project_scope.stays_in_declared_project(
        tmp_path, loop, loop / "CLAUDE.md"
    ) is False


def test_a_looping_session_dir_is_not_under_pact_sessions(loop, monkeypatch):
    from shared.session_resume import _validate_under_pact_sessions

    assert _validate_under_pact_sessions(str(loop / "session")) is None
    _raise_on(monkeypatch, loop / "session")
    assert _validate_under_pact_sessions(str(loop / "session")) is None


def test_a_looping_declared_project_contains_nothing(loop, tmp_path, monkeypatch):
    from scripts.working_memory import _target_is_inside_the_declared_project_dir

    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(loop))
    target = tmp_path / "CLAUDE.md"
    assert _target_is_inside_the_declared_project_dir(target) is False
    _raise_on(monkeypatch, loop)
    assert _target_is_inside_the_declared_project_dir(target) is False


def _self_link(root: Path) -> Path:
    link = root / "self"
    link.symlink_to(link)
    return link


def _two_link_cycle(root: Path) -> Path:
    first, second = root / "a", root / "b"
    first.symlink_to(second)
    second.symlink_to(first)
    return first


def _three_link_cycle(root: Path) -> Path:
    first, second, third = root / "a", root / "b", root / "c"
    first.symlink_to(second)
    second.symlink_to(third)
    third.symlink_to(first)
    return first


def _name_under_a_cycle(root: Path) -> Path:
    return _two_link_cycle(root) / "child" / "CLAUDE.md"


def _link_into_a_cycle(root: Path) -> Path:
    _two_link_cycle(root)
    folder = root / "folder"
    folder.mkdir()
    entry = folder / "entry"
    entry.symlink_to(Path("..") / "a")
    return entry


@pytest.mark.parametrize("build", [
    _self_link, _two_link_cycle, _three_link_cycle, _name_under_a_cycle, _link_into_a_cycle,
])
def test_loopfree_resolve_raises_on_a_loop_on_disk(tmp_path, build):
    """RED WHEN a symlink loop comes back as a path: every caller reads
    RuntimeError as "will not resolve", and a returned loop is compared and
    joined as if it named a place."""
    with pytest.raises(RuntimeError):
        loopfree_resolve(build(tmp_path))


def test_loopfree_resolve_answers_as_resolve_does_off_a_loop(tmp_path):
    """CONTROL: a folder, a link to it, a name under the link and a missing
    name resolve to what `Path.resolve` gives, with no raise."""
    folder = tmp_path / "folder"
    folder.mkdir()
    link = tmp_path / "link"
    link.symlink_to(folder, target_is_directory=True)
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "absent")
    for path in (folder, link, link / "child", tmp_path / "missing" / "x", dangling):
        assert loopfree_resolve(path) == path.resolve(), path
    assert loopfree_resolve(link) == folder.resolve()
