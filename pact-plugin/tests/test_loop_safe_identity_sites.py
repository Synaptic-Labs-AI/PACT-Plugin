"""
Location: pact-plugin/tests/test_loop_safe_identity_sites.py
Summary: Identity-layer path checks that met a symlink loop only through
Path.resolve raising: on Python 3.13 resolve returns the looped path, so
each resolves through loopfree_resolve and treats the loop the same way on
every Python.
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


def test_a_looped_identity_root_narrows_the_gate_without_failing(tmp_path, monkeypatch, python):
    """The legacy gate's roots fall back to the identity root as spelled
    when the listing fails and the root will not resolve (os.path.realpath,
    which never raises). RED WHEN that
    fallback resolves with a bare Path.resolve (3.12 raises out of the read)."""
    from scripts.memory_api import PACTMemory

    looped = _loop(tmp_path / "links")
    memory = PACTMemory.__new__(PACTMemory)
    roots = memory._legacy_gate_roots(looped)
    assert roots[0] == [os.path.realpath(str(looped))], roots


def test_a_looped_identity_root_gives_no_gate_root(tmp_path, python):
    """RED WHEN verified_worktree_roots resolves with a bare Path.resolve:
    on 3.13 the looped root would come back as a gate root."""
    from scripts.project_identity import verified_worktree_roots

    real = tmp_path / "real"
    real.mkdir()
    assert verified_worktree_roots(real, None) == [real.resolve()]  # control
    with pytest.raises(RuntimeError):
        verified_worktree_roots(_loop(tmp_path / "links"), None)
