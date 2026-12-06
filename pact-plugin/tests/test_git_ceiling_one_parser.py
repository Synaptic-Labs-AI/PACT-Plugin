"""
Location: pact-plugin/tests/test_git_ceiling_one_parser.py
Summary: GIT_CEILING_DIRECTORIES has one parser
(shared.git_helpers.git_ceiling_directories), used by both marker walks
(shared.project_scope and the memory resolver), and it stops where git
stops. Each case is checked against git itself in a scratch repository.
Used by: pytest.
"""

from __future__ import annotations

import os
import subprocess

import pytest
from fixtures.identity_git import assert_outside_repository
from shared import project_scope
from shared.git_helpers import git_ceiling_directories

from scripts import project_identity

CASES = [
    "{r}/x", "{r}/z/../x", "{r}//x", "{r}/q/../x", "{r}/x/", "{r}/x/.", "{link}", "relative/x",
    ":{r}/x", ":{r}/z/../x", ":{r}//x", ":{r}/x/", ":{r}/x//", ":{r}/x/.", ":{link}",
]


@pytest.fixture
def repo(tmp_path):
    """A scratch repository with `x/y` and `z` inside and a link to `x`
    beside it.

    EVERY CASE ASKS THE INSTALLED GIT, so the comparison holds on any git
    version by construction: a version that stops elsewhere changes both
    sides of it. No case here needs a newer git; one that did would skip by
    version."""
    assert_outside_repository(tmp_path)
    root = tmp_path / "repo"
    (root / "x" / "y").mkdir(parents=True)
    (root / "z").mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (tmp_path / "link").symlink_to(root / "x")
    return root


def _git_finds(repo, value: str) -> bool:
    """Whether git discovers the repository from `<repo>/x/y` with
    GIT_CEILING_DIRECTORIES set to `value`."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = value
    return subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=repo / "x" / "y",
        env=env, capture_output=True, text=True,
    ).returncode == 0


def test_control_the_cases_hold_both_outcomes(repo):
    """The arm below holds the parser to git's answer case by case, so a
    case list where git always found the repository, or always stopped,
    would test one direction only."""
    found = {
        shape: _git_finds(repo, shape.format(r=repo, link=repo.parent / "link")) for shape in CASES
    }
    assert set(found.values()) == {True, False}, found


@pytest.mark.parametrize("shape", CASES)
def test_the_one_parser_stops_where_git_stops(repo, shape, monkeypatch):
    """git discovers the repository from `<r>/x/y` unless the ceiling stops
    it at `<r>/x`; the parser holds `<r>/x` exactly when git stopped, and
    both walks read the same set. RED WHEN a parser normalises an entry git
    keeps as written, or keeps one git cannot resolve."""
    value = shape.format(r=repo, link=repo.parent / "link")
    found = _git_finds(repo, value)
    ceilings = git_ceiling_directories(value)
    assert (os.path.realpath(repo / "x") in ceilings) is (not found), (value, found, ceilings)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", value)
    assert project_scope._git_ceiling_directories() == ceilings
    assert project_identity._git_ceiling_directories() == ceilings
