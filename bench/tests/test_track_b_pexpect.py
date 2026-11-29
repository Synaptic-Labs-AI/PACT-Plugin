"""The pexpect surface run_one drives, against the real library.

bench/tests/test_track_b.py exercises run_one through a fake pexpect module; this file
checks that the calls it fakes behave as assumed in the real one. It needs pexpect, which
bench/.venv carries (bench/bootstrap.sh) and the advisory CI job does not, so each test
skips at run time, never at collection (test_bench_tasks forbids collection skips).
"""
from __future__ import annotations

import io
import os
import shutil
from pathlib import Path

import pytest

# The same keyword set run_one passes to pexpect.spawn.
SPAWN_KW = {"encoding": "utf-8", "codec_errors": "replace", "dimensions": (48, 140), "timeout": 60}


def _pexpect():
    return pytest.importorskip("pexpect", "4.9")


def test_spawn_expect_and_eof_with_run_one_arguments(tmp_path: Path) -> None:
    pexpect = _pexpect()
    child = pexpect.spawn("/bin/echo", ["effort"], cwd=str(tmp_path),
                          env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")}, **SPAWN_KW)
    child.logfile = io.StringIO()
    screens = ["WARNING", "continue", "folder", "effort"]
    assert child.expect(screens + [pexpect.TIMEOUT], timeout=15) == screens.index("effort")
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
    child = pexpect.spawn("/bin/sh", ["-c", f"{stty} size"], cwd=str(tmp_path), env={}, **SPAWN_KW)
    child.expect(pexpect.EOF, timeout=15)
    assert child.before.split() == ["48", "140"]
    child.close(force=True)


def test_interactive_send_and_control_d(tmp_path: Path) -> None:
    pexpect = _pexpect()
    child = pexpect.spawn("/bin/cat", [], cwd=str(tmp_path), env={}, **SPAWN_KW)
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
    child = pexpect.spawn("/bin/sleep", ["60"], cwd=str(tmp_path), env={}, **SPAWN_KW)
    try:
        with pytest.raises(pexpect.TIMEOUT):
            child.read_nonblocking(size=65536, timeout=0.5)
        assert child.isalive()
        child.sendcontrol("c")
        child.expect(pexpect.EOF, timeout=15)
    finally:
        child.close(force=True)
    assert not child.isalive()
