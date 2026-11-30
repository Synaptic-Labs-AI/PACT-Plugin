"""Pins for the isolation scan's guards that a deletion would otherwise leave green.

Each test drives the real track_b.isolation_scan; deleting the guard it names reds it.
"""
from __future__ import annotations

import os
import stat
import types
from pathlib import Path

import pytest

from runner import track_b

TOKEN = "sk-scan-guard-token-0123456789"


def _tree(tmp_path: Path) -> tuple[Path, Path, Path]:
    temp_root = tmp_path / "temp"
    live = temp_root / "pb-own"
    live.mkdir(parents=True)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    return temp_root, live, run_dir


def _needs_permissions() -> None:
    if os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")


class _OsView(types.ModuleType):
    """track_b's view of os with some names replaced: everything else is the real module."""

    def __getattr__(self, name: str) -> object:
        return getattr(os, name)


def _grow_on_first_read(monkeypatch: pytest.MonkeyPatch, path: Path, extra: bytes) -> None:
    """Append extra to path the first time the scan reads it, so the file grows past what
    fstat reported while it is being read. Only track_b's os.read is replaced (track_b.os is
    the os module itself, so patching an attribute on it would change os.read for the whole
    process): track_b gets a view of os whose read is this one."""
    real_read = os.read
    grown = []

    def read(fd: int, n: int) -> bytes:
        if not grown and os.path.realpath(f"/proc/self/fd/{fd}") == str(path.resolve()):
            grown.append(True)
            with open(path, "ab") as fh:
                fh.write(extra)
        return real_read(fd, n)

    view = _OsView("os")
    view.read = read
    monkeypatch.setattr(track_b, "os", view)
    assert os.read is real_read  # the process's own os.read is untouched


def test_an_unlistable_root_is_recorded_and_never_deleted(tmp_path: Path) -> None:
    # run_dir is the operator's side of the run: a root the scan cannot list is recorded as
    # unclean, and it and everything in it are kept.
    _needs_permissions()
    temp_root, live, run_dir = _tree(tmp_path)
    (live / "f.txt").write_text("x\n", encoding="utf-8")
    (run_dir / "evidence.txt").write_text("operator evidence\n", encoding="utf-8")
    run_dir.chmod(0)
    try:
        scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    finally:
        if run_dir.exists():
            run_dir.chmod(stat.S_IRWXU)
    assert (run_dir / "evidence.txt").read_text(encoding="utf-8") == "operator evidence\n"
    [entry] = scan["quarantined"]
    assert entry["reason"].startswith("unlistable root, not removed")
    assert scan["clean"] is False


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs Linux /proc")
def test_a_file_that_grows_past_the_cap_while_read_is_quarantined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # fstat says 80 bytes (under the 100-byte cap); the file grows to 180 during the read.
    monkeypatch.setattr(track_b, "SCAN_FILE_CAP", 100)
    monkeypatch.setattr(track_b, "SCAN_CHUNK", 64)
    temp_root, live, run_dir = _tree(tmp_path)
    growing = live / "growing.bin"
    growing.write_bytes(b"a" * 80)
    _grow_on_first_read(monkeypatch, growing, b"b" * 100)
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    # Masked for the token, then moved to <run_dir>/quarantine, not deleted.
    assert scan["quarantined"] == [
        {"path": "pb-own/growing.bin", "reason": "over_scan_cap", "kept": "quarantine/pb-own/growing.bin", "redacted": True, "masked": 0}
    ]
    assert not growing.exists()
    assert scan["budget_exhausted"] is None


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs Linux /proc")
def test_a_file_that_grows_past_the_run_budget_while_read_spends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The pre-read check passes (0 + 80 <= 100); the bytes actually read (180) exceed it.
    monkeypatch.setattr(track_b, "SCAN_RUN_BUDGET", 100)
    monkeypatch.setattr(track_b, "SCAN_CHUNK", 64)
    temp_root, live, run_dir = _tree(tmp_path)
    growing = live / "growing.bin"
    growing.write_bytes(b"a" * 80)
    _grow_on_first_read(monkeypatch, growing, b"b" * 100)
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    # Masked for the token, then moved to <run_dir>/quarantine, not deleted.
    assert scan["quarantined"] == [
        {"path": "pb-own/growing.bin", "reason": "over_scan_budget", "kept": "quarantine/pb-own/growing.bin", "redacted": True, "masked": 0}
    ]
    assert scan["budget_exhausted"] == "over_scan_budget"


def test_the_redaction_reread_is_charged_to_the_run_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 100 bytes holding the token: reading it costs 100 (within 150), and redacting it reads it
    # again (200), past the budget, so the file is quarantined instead of rewritten and kept.
    monkeypatch.setattr(track_b, "SCAN_RUN_BUDGET", 150)
    temp_root, live, run_dir = _tree(tmp_path)
    secret = live / "leak.txt"
    body = TOKEN.encode()
    secret.write_bytes(body + b"x" * (100 - len(body)))
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    # Masked for the token, then moved to <run_dir>/quarantine, not deleted.
    assert scan["quarantined"] == [
        {"path": "pb-own/leak.txt", "reason": "over_scan_budget", "kept": "quarantine/pb-own/leak.txt", "redacted": True, "masked": 1}
    ]
    assert not secret.exists()
    assert scan["redacted"] == []


def test_a_relative_link_into_the_repository_is_resolved_before_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The link's target text names no absolute repository path; only resolving "../.." against
    # the link's own directory does.
    repo = tmp_path / "fake-repo"
    (repo / "bench").mkdir(parents=True)
    monkeypatch.setattr(track_b, "REPO", repo)
    temp_root, live, run_dir = _tree(tmp_path)
    (live / "f.txt").write_text("x\n", encoding="utf-8")
    sub = live / "sub"
    sub.mkdir()
    target = os.path.relpath(repo / "bench", sub)
    assert str(repo) not in target
    (sub / "link").symlink_to(target)
    scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    assert scan["repo_refs"] == ["pb-own/sub/link"]
    assert scan["clean"] is False


def test_an_unlistable_directory_with_a_locked_subdirectory_is_removed(tmp_path: Path) -> None:
    # outer (mode 000) holds inner (mode 000): removal must open each level before deleting it.
    _needs_permissions()
    temp_root, live, run_dir = _tree(tmp_path)
    (live / "f.txt").write_text("x\n", encoding="utf-8")
    outer = live / "outer"
    inner = outer / "inner"
    inner.mkdir(parents=True)
    (inner / "kept.txt").write_text("y\n", encoding="utf-8")
    inner.chmod(0)
    outer.chmod(0)
    try:
        scan = track_b.isolation_scan([run_dir, live], live, temp_root, [TOKEN], harness_root=run_dir)
    finally:
        for path in (outer, inner):
            if path.exists():
                path.chmod(stat.S_IRWXU)
    assert scan["quarantined"] == [{"path": "pb-own/outer", "reason": "unlistable directory: Permission denied"}]
    assert not outer.exists()
