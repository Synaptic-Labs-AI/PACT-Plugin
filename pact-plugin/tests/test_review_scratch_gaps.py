"""Arms for review_scratch.py branches the r01 review found untested.

Each arm pins one deletion- or refusal-deciding branch so that breaking the
branch reds the arm: the future-slack edge of the sweep's liveness rule, the
heartbeat's foreign-owner refusal, the private-root owner check, and the
identity re-check before a swept root's final rmdir.
"""

import json
import os
import tempfile
import types

import pytest

import review_scratch  # pyright: ignore[reportMissingImports]  # conftest adds scripts/ to sys.path

NOW = 2_000_000_000
HOUR = 3600
OWN = "11111111"


@pytest.fixture(autouse=True)
def _isolate_temp_dirs(tmp_path, monkeypatch):
    """No arm may reach the real temp directory: begin sweeps dirname(root)."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.delenv("PACT_REVIEW_ORPHAN_HOURS", raising=False)


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)


def run(capsys, *argv):
    rc = review_scratch.main(list(argv))
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def _fake_stat(st, **overrides):
    fields = {
        name: getattr(st, name)
        for name in (
            "st_mode", "st_ino", "st_dev", "st_uid", "st_gid", "st_size", "st_mtime", "st_ctime"
        )
    }
    fields.update(overrides)
    return types.SimpleNamespace(**fields)


def make_session_root(parent, tag, files, age_hours=200):
    """A marked root holding a round directory, every file aged past the orphan age."""
    root = parent / f"pact-review-{tag}"
    root.mkdir(mode=0o700)
    marker = root / review_scratch.SESSION_MARKER
    marker.write_text(tag + "\n", encoding="utf-8")
    paths = [marker]
    for relative in files:
        target = root / relative
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")
        paths.append(target)
    stamp = NOW - age_hours * HOUR
    for path in paths:
        os.utime(path, (stamp, stamp))
    return root


def make_review_root(tmp_path, tag="0a1b2c3d"):
    root = tmp_path / f"pact-review-{tag}"
    root.mkdir(mode=0o700)
    marker = root / review_scratch.SESSION_MARKER
    marker.write_text(tag + "\n", encoding="utf-8")
    return root, marker


@pytest.mark.parametrize(("ahead_seconds", "kept"), [(HOUR, True), (HOUR + 1, False)])
def test_sweep_counts_a_file_exactly_one_hour_ahead(tmp_path, capsys, clock, ahead_seconds, kept):
    """A file at most 1 h in the future is live evidence; one second past it is ignored."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt", "r01/ahead.txt"))
    ahead = NOW + ahead_seconds
    os.utime(root / "r01" / "ahead.txt", (ahead, ahead))
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    payload = json.loads(out)
    assert root.is_dir() is kept
    if kept:
        reasons = {os.path.basename(item["path"]): item["reason"] for item in payload["skipped"]}
        assert reasons.get(root.name, "<absent>").startswith("live: ")
    else:
        assert payload["swept"] == [str(root)]


@pytest.mark.parametrize("command", ["begin", "end", "prune"])
def test_heartbeat_refuses_a_foreign_owned_marker(tmp_path, capsys, monkeypatch, command):
    """The marker's owner is read from the descriptor the heartbeat opened."""
    root, marker = make_review_root(tmp_path)
    os.utime(marker, (1_000, 1_000))
    marker_id = (marker.stat().st_dev, marker.stat().st_ino)
    real_fstat = os.fstat

    def foreign_marker(fd):
        st = real_fstat(fd)
        if (st.st_dev, st.st_ino) == marker_id:
            return _fake_stat(st, st_uid=os.geteuid() + 1)
        return st

    monkeypatch.setattr(review_scratch.os, "fstat", foreign_marker)
    session = root.name[len(review_scratch.ROOT_PREFIX):]
    argv = {
        "begin": ("begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"),
        "end": ("end", "--root", str(root), "--label", "r01"),
        "prune": ("prune", "--root", str(root), "--keep", "1"),
    }[command]
    rc, _out, err = run(capsys, *argv, "--session", session)
    assert rc == review_scratch.REFUSED, err
    assert "session marker must be owned by the current user" in err
    assert marker.stat().st_mtime == 1_000


def _patch_owner_for_path(monkeypatch, target):
    """Report another uid for one absolute path's lstat; dir_fd-relative reads stay real."""
    real_stat = os.stat
    target = str(target)

    def patched(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if kwargs.get("dir_fd") is None and os.fspath(path) == target:
            return _fake_stat(st, st_uid=os.geteuid() + 1)
        return st

    monkeypatch.setattr(review_scratch.os, "stat", patched)


def test_private_root_owner_check_refuses_a_foreign_child(tmp_path, monkeypatch):
    child = tmp_path / "r01"
    child.mkdir(mode=0o700)
    _patch_owner_for_path(monkeypatch, child)
    with pytest.raises(review_scratch.Refusal, match="must be owned by the current user"):
        review_scratch.check_dir_safety(str(child), "round", private_root=True)


def test_end_refuses_a_foreign_owned_round_inside_a_private_root(tmp_path, capsys, monkeypatch):
    root, _marker = make_review_root(tmp_path)
    round_dir = root / "r01"
    round_dir.mkdir(mode=0o700)
    (round_dir / "f.txt").write_text("x", encoding="utf-8")
    _patch_owner_for_path(monkeypatch, round_dir)
    session = root.name[len(review_scratch.ROOT_PREFIX):]
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r01", "--session", session)
    assert rc == review_scratch.REFUSED, err
    assert (round_dir / "f.txt").is_file()


def test_prune_keeps_a_foreign_owned_round_inside_a_private_root(tmp_path, capsys, monkeypatch):
    root, _marker = make_review_root(tmp_path)
    round_dir = root / "r01"
    round_dir.mkdir(mode=0o700)
    (round_dir / "f.txt").write_text("x", encoding="utf-8")
    _patch_owner_for_path(monkeypatch, round_dir)
    session = root.name[len(review_scratch.ROOT_PREFIX):]
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0", "--session", session)
    assert rc == 0, err
    assert "not owned by the current user" in err
    assert (round_dir / "f.txt").is_file()
    assert root.is_dir()


def test_sweep_never_removes_a_directory_swapped_in_before_the_rmdir(
    tmp_path, capsys, clock, monkeypatch
):
    """The swept root is cleared through its pinned descriptor; if another directory
    takes its name before the final rmdir, that directory is left and reported."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt",))
    real_clear = review_scratch.clear_dir_fd
    swapped = []

    def clear_then_swap(fd, display_path, failures, warnings):
        real_clear(fd, display_path, failures, warnings)
        if not swapped:
            os.rename(display_path, display_path + "-pinned")
            os.mkdir(display_path, 0o700)
            (parent / os.path.basename(display_path) / "keep.txt").write_text("k", encoding="utf-8")
            swapped.append(display_path)

    monkeypatch.setattr(review_scratch, "clear_dir_fd", clear_then_swap)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert swapped, "the swap hook never ran: the arm did not reach the final rmdir"
    payload = json.loads(out)
    assert rc == review_scratch.DELETE_FAILED, err
    assert [item["error"] for item in payload["failed"]] == ["changed before removal"]
    assert (parent / os.path.basename(swapped[0]) / "keep.txt").is_file()
    assert not root.exists()


def make_leftover(parent, tag, pid, changed_ago):
    """A sweeper's aside: a marked root holding one stale file, the directory itself
    last changed changed_ago seconds before the patched now."""
    leftover = parent / f"{review_scratch.SWEEPING_PREFIX}{tag}-{pid}-0badc0de"
    leftover.mkdir(mode=0o700)
    (leftover / review_scratch.SESSION_MARKER).write_text(tag + "\n", encoding="utf-8")
    (leftover / "r01").mkdir(mode=0o700)
    (leftover / "r01" / "f.txt").write_text("x", encoding="utf-8")
    stale = NOW - 200 * HOUR
    for path in (leftover / review_scratch.SESSION_MARKER, leftover / "r01" / "f.txt"):
        os.utime(path, (stale, stale))
    changed = NOW - changed_ago
    os.utime(leftover, (changed, changed))
    return leftover


@pytest.mark.parametrize(("changed_ago", "kept"), [(HOUR - 1, True), (HOUR, False)])
def test_a_live_sweepers_leftover_is_active_for_under_one_hour(
    tmp_path, capsys, clock, changed_ago, kept
):
    """The PID here is alive (this process); the leftover counts as a running
    sweeper's only while it changed less than one hour ago."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    leftover = make_leftover(parent, "0a1b2c3d", os.getpid(), changed_ago)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    payload = json.loads(out)
    assert leftover.is_dir() is kept
    if kept:
        reasons = {os.path.basename(item["path"]): item["reason"] for item in payload["skipped"]}
        assert reasons.get(leftover.name) == "sweeper running"
    else:
        assert payload["swept"] == [str(leftover)]


def test_a_recent_ctime_alone_marks_a_leftover_active(tmp_path, capsys, clock, monkeypatch):
    """mtime two hours old, ctime a minute old: the newer of the two decides."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    leftover = make_leftover(parent, "0a1b2c3d", os.getpid(), 2 * HOUR)
    real_stat = os.stat

    def recent_ctime(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if kwargs.get("dir_fd") is not None and os.fspath(path) == leftover.name:
            return _fake_stat(st, st_ctime=NOW - 60)
        return st

    monkeypatch.setattr(review_scratch.os, "stat", recent_ctime)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    reasons = {os.path.basename(item["path"]): item["reason"] for item in json.loads(out)["skipped"]}
    assert reasons.get(leftover.name) == "sweeper running"
    assert leftover.is_dir()


def test_a_second_sweeper_leaves_a_live_sweepers_aside_alone(tmp_path, capsys, clock, monkeypatch):
    """The first sweeper stamps its aside after the rename; a second sweeper that
    runs before the first deletes it reads the aside as a running sweeper's."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt",))
    real_judge = review_scratch.judge_liveness_fd
    second = []

    def judge_with_a_concurrent_sweep(fd, display, now, threshold_s):
        name = os.path.basename(display)
        if not second and name.startswith(review_scratch.SWEEPING_PREFIX):
            # Flag first: an inner sweeper that judges this aside must reach the real walk.
            second.append((name, None))
            second[0] = (name, review_scratch.sweep_parent(str(parent), "22222222", 96, False, []))
        return real_judge(fd, display, now, threshold_s)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge_with_a_concurrent_sweep)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert second, "the post-rename re-check never ran on the aside"
    aside, concurrent = second[0]
    reasons = {os.path.basename(item["path"]): item["reason"] for item in concurrent["skipped"]}
    assert reasons.get(aside) == "sweeper running"
    assert concurrent["swept"] == []
    assert rc == 0, err
    assert json.loads(out)["swept"] == [str(root)]
