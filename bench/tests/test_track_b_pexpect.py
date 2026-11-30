"""The pexpect surface run_one drives, against the real library.

bench/tests/test_track_b.py exercises run_one through a fake pexpect module; this file
checks that the calls it fakes behave as assumed in the real one, using run_one's own
spawn options and startup screens. The real-pexpect tests need pexpect, which bench/.venv
(bench/bootstrap.sh) carries and the bench-harness job builds. Under an interpreter without
pexpect they skip at run time, never at collection (test_bench_tasks forbids collection
skips), and test_real_pexpect_tests_run_on_the_bench_venv then runs them on bench/.venv
instead, so a gate on another interpreter still executes them whenever bench/.venv exists.
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from runner import track_b
from test_track_b import _Clock, _FakeChild, _install_fake_pexpect, _run_one_fixture

SPAWN_KW = track_b.SPAWN_OPTIONS
SCREENS = list(track_b.STARTUP_SCREENS)


def _pexpect():
    return pytest.importorskip("pexpect", "4.9")


def test_real_pexpect_tests_run_on_the_bench_venv() -> None:
    # Fail closed: when this interpreter has no pexpect, the real-pexpect tests skip here, so
    # this module runs again on bench/.venv, where every test must pass and none skip (this
    # one returns at once there, because pexpect imports). Only a
    # checkout with no bench/.venv is left with the skips (bench/runner/README.md says so).
    try:
        import pexpect  # noqa: F401
    except ImportError:
        pass
    else:
        return  # this interpreter ran them itself
    if not track_b.BENCH_PYTHON.exists():
        pytest.skip("no bench/.venv: build it with bench/bootstrap.sh to run the real-pexpect tests")
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTEST_", "PYTHONPATH"))}
    proc = subprocess.run(
        [str(track_b.BENCH_PYTHON), "-m", "pytest", str(Path(__file__)), "-q", "-rA", "-p", "no:cacheprovider",
         "-p", "no:randomly"],
        cwd=track_b.REPO, env=env, capture_output=True, text=True, timeout=300,
    )
    out = proc.stdout + proc.stderr
    # The bare -q summary of a run with nothing skipped, failed or errored.
    assert proc.returncode == 0 and re.search(r"^\d+ passed in ", out, re.M), out


def test_spawn_expect_and_eof_with_run_one_arguments(tmp_path: Path) -> None:
    pexpect = _pexpect()
    child = pexpect.spawn("/bin/echo", ["effort"], cwd=str(tmp_path),
                          env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)}, **SPAWN_KW)
    child.logfile = io.StringIO()
    assert child.expect(SCREENS + [pexpect.TIMEOUT], timeout=15) == SCREENS.index("effort")
    with pytest.raises(pexpect.EOF):
        child.read_nonblocking(size=65536, timeout=5)
    child.close(force=True)
    assert not child.isalive()
    assert isinstance(child.pid, int)
    assert "effort" in child.logfile.getvalue()


def test_terminal_has_run_one_dimensions(tmp_path: Path) -> None:
    pexpect = _pexpect()
    stty = shutil.which("stty")
    if stty is None:
        pytest.skip("stty not on PATH")
    child = pexpect.spawn("/bin/sh", ["-c", f"{stty} size"], cwd=str(tmp_path), env={"HOME": str(tmp_path)}, **SPAWN_KW)
    child.expect(pexpect.EOF, timeout=15)
    assert child.before.split() == [str(n) for n in SPAWN_KW["dimensions"]]
    child.close(force=True)


def test_interactive_send_and_control_d(tmp_path: Path) -> None:
    pexpect = _pexpect()
    child = pexpect.spawn("/bin/cat", [], cwd=str(tmp_path), env={"HOME": str(tmp_path)}, **SPAWN_KW)
    try:
        child.send("\x1b[200~paste\x1b[201~")
        child.sendline("")
        # The line arrives twice, as the terminal's echo and as cat's output, in any chunking.
        assert child.expect(["paste", pexpect.TIMEOUT], timeout=15) == 0
        assert child.expect(["paste", pexpect.TIMEOUT], timeout=15) == 0
        child.sendcontrol("d")
        child.expect(pexpect.EOF, timeout=15)
    finally:
        child.close(force=True)
    assert not child.isalive()


def test_idle_child_read_times_out_and_control_c_ends_it(tmp_path: Path) -> None:
    # sleep writes nothing, so TIMEOUT here does not depend on output timing.
    pexpect = _pexpect()
    child = pexpect.spawn("/bin/sleep", ["60"], cwd=str(tmp_path), env={"HOME": str(tmp_path)}, **SPAWN_KW)
    try:
        with pytest.raises(pexpect.TIMEOUT):
            child.read_nonblocking(size=65536, timeout=0.5)
        assert child.isalive()
        child.sendcontrol("c")
        child.expect(pexpect.EOF, timeout=15)
    finally:
        child.close(force=True)
    assert not child.isalive()


def test_run_one_spawns_with_the_shared_options_and_screens(tmp_path, monkeypatch) -> None:
    # The real-pexpect tests above use these constants, so they cover run_one only if run_one
    # passes them unchanged. This records what run_one hands to a fake pexpect.
    task, probe = _run_one_fixture(tmp_path)
    clock = _Clock()
    out_root = tmp_path / "out"
    child = _FakeChild(out_root / "DONE", "dead", clock)
    _install_fake_pexpect(monkeypatch, child)
    fake = sys.modules["pexpect"]
    spawned: list[dict] = []
    patterns: list[list] = []
    real_spawn, real_expect = fake.spawn, child.expect

    def spawn(*args, **kwargs):
        spawned.append(kwargs)
        return real_spawn(*args, **kwargs)

    def expect(pats, timeout=None):
        patterns.append(list(pats))
        return real_expect(pats, timeout)

    monkeypatch.setattr(fake, "spawn", spawn)
    child.expect = expect
    monkeypatch.setattr(track_b, "time", clock)
    monkeypatch.setattr(track_b, "run_hidden_tests", lambda *a, **k: {
        "passed": False, "attempts": 1, "rc": 0, "counts": {}, "output_tail": ""})
    track_b.run_one(task, "solo", 1, "run-1", probe, out_root, tmp_path / "temp", 60)
    assert len(spawned) == 1
    assert {k: spawned[0].get(k) for k in SPAWN_KW} == SPAWN_KW
    assert patterns and patterns[0][:-1] == SCREENS
