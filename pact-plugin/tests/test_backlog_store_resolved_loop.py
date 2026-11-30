"""
Location: pact-plugin/tests/test_backlog_store_resolved_loop.py
Summary: `backlog_store._resolved`, which the backlog's roots and its
umbrella check compare through, treats a symlink loop as a path that will
not resolve on every Python: it gives the path back unchanged, as 3.12's
raising resolve did, rather than 3.13's unresolved looped path.
Used by: the test suite; no production code imports it.
"""

import os
from pathlib import Path

import pytest

from shared import backlog_store


@pytest.fixture(params=["3.12", "3.13"])
def python(request, monkeypatch):
    if request.param == "3.13":
        real = Path.resolve

        def resolve(self, strict=False):
            try:
                return real(self, strict=strict)
            except RuntimeError:
                return Path(os.path.abspath(self))

        monkeypatch.setattr(Path, "resolve", resolve)
    return request.param


def test_a_loop_comes_back_unchanged(tmp_path, python):
    """RED WHEN _resolved uses a bare Path.resolve (3.13 returns the loop)."""
    (tmp_path / "a").symlink_to(tmp_path / "b")
    (tmp_path / "b").symlink_to(tmp_path / "a")
    relative = Path(os.path.relpath(tmp_path / "a"))
    assert backlog_store._resolved(relative) == relative
    real = tmp_path / "real"
    real.mkdir()
    assert backlog_store._resolved(real) == real.resolve()  # control
