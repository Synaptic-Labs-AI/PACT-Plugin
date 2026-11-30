"""
Location: pact-plugin/tests/test_store_loop_safe_names.py
Summary: The store layer's two path-name readers (`submodule_admin_path` and
`common_dir_parent_name`) test a path that ends in a symlink loop as it is
spelled, on every Python: 3.12's Path.resolve raises on the loop, and 3.13's
returns it with the part before the loop resolved, which would read the name
of a directory the spelled path never named.
Used by: the test suite; no production code imports it.
"""

import os
from pathlib import Path

import pytest
from test_hook_symlink_loop_sites import _loop, _resolve_as_python_3_12

from scripts.database import common_dir_parent_name, submodule_admin_path


def _resolve_as_python_3_13(monkeypatch):
    """Path.resolve as 3.13 runs it on a loop: no raise, and every link
    before the loop resolved (`os.path.realpath`'s answer)."""
    real = Path.resolve

    def resolve(self, strict=False):
        try:
            return real(self, strict=strict)
        except RuntimeError:
            return Path(os.path.realpath(self))

    monkeypatch.setattr(Path, "resolve", resolve)


@pytest.fixture(params=["3.12", "3.13"])
def python(request, monkeypatch):
    (_resolve_as_python_3_13 if request.param == "3.13" else _resolve_as_python_3_12)(monkeypatch)
    return request.param


def _linked_loop(tmp_path, target):
    """`tmp_path/link/loop-a`: `link` names `target`, and `loop-a` is a loop
    inside it."""
    target.mkdir(parents=True)
    _loop(target)
    (tmp_path / "link").symlink_to(target)
    return tmp_path / "link" / "loop-a"


def test_a_looped_path_through_a_link_is_no_submodule_admin_dir(tmp_path, python):
    """RED WHEN the reader resolves with a bare Path.resolve: on 3.13 the link
    resolves into `.git/modules` and the spelled path is read as one."""
    looped = _linked_loop(tmp_path, tmp_path / "repo" / ".git" / "modules" / "lib")
    assert submodule_admin_path(tmp_path / "repo" / ".git" / "modules" / "lib")  # control
    assert submodule_admin_path(looped) is False


def test_a_looped_common_dir_is_named_by_its_spelled_parent(tmp_path, python):
    """RED WHEN the reader resolves with a bare Path.resolve: on 3.13 the
    link resolves and the name is the link target's folder."""
    looped = _linked_loop(tmp_path, tmp_path / "real" / "target")
    assert common_dir_parent_name(tmp_path / "real" / "target" / "x") == "target"  # control
    assert common_dir_parent_name(looped) == "link"
