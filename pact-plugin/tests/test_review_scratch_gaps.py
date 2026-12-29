"""Arms for review_scratch.py branches no other test covered.

Each arm pins one branch that decides a deletion, a refusal, an exit code or what a
line says, so that breaking the branch reds the arm. The tests are grouped by the
rule they pin; a comment above a group names it where the test names do not.
"""

import contextlib
import ctypes
import errno
import fcntl
import json
import multiprocessing
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest
from helpers import CHILD_PYTHON

import review_scratch  # pyright: ignore[reportMissingImports]  # conftest adds scripts/ to sys.path
from test_review_scratch import (
    HOUR,
    NOW,
    OWN,
    _changelog_entry,
    _fake_stat,
    _fresh_noreplace_lookup,  # noqa: F401
    _isolate_temp_dirs,  # noqa: F401
    _moved_during_begin,
    _mount_apart,
    _moved_since,
    _owner_bits_back,  # noqa: F401
    _past_a_ctime_tick,
    _q,
    _reasons,
    _shown,
    _skip_unless_the_native_rename_works,
    _skip_where_an_open_directory_must_stay,
    clock,  # noqa: F401
    needs_non_root,
)


@pytest.fixture
def no_root_lock(monkeypatch):
    """This process's commands find no lock support on the root's filesystem, so another
    command, here or in its own process, can work in the root in the middle of them."""
    def flock(_fd, _operation):
        raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP))

    monkeypatch.setattr(fcntl, "flock", flock)
    monkeypatch.setattr(review_scratch, "ROOT_LOCK_SECONDS", 0)  # so an error taken for a held lock fails at once


@pytest.fixture(autouse=True)
def _no_child_outlives_its_test():
    """A forked command still running when its test ends, or fails, would go on changing files."""
    yield
    for child in multiprocessing.active_children():
        child.terminate()
        child.join(60)


def run(capsys, *argv):
    rc = review_scratch.main(list(argv))
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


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


@pytest.mark.parametrize(
    ("ahead_seconds", "live"),
    [(review_scratch.FUTURE_SLACK_SECONDS, True), (review_scratch.FUTURE_SLACK_SECONDS + 1, False)],
)
def test_sweep_counts_a_file_exactly_one_hour_ahead(tmp_path, capsys, clock, ahead_seconds, live):
    """A file at most 1 h in the future is live evidence; one second past it
    keeps the root unjudged as dated in the future."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt", "r01/ahead.txt"))
    ahead = NOW + ahead_seconds
    os.utime(root / "r01" / "ahead.txt", (ahead, ahead))
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    payload = json.loads(out)
    assert root.is_dir() and payload["swept"] == [], payload
    reasons = _reasons(payload)
    if live:
        assert reasons.get(root.name, "<absent>").startswith("live: ")
    else:
        assert reasons.get(root.name) == "no-evidence: contents dated in the future", payload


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
    """Report another uid for one directory's lstat, by its absolute path or by its
    name in its open parent; dir_fd-relative reads in any other directory stay real."""
    real_stat = os.stat
    target = Path(target)
    parent = real_stat(target.parent)

    def patched(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        dir_fd = kwargs.get("dir_fd")
        if dir_fd is None:
            named = os.fspath(path) == str(target)
        else:
            at = os.fstat(dir_fd)
            named = os.fspath(path) == target.name and (at.st_dev, at.st_ino) == (parent.st_dev, parent.st_ino)
        if named:
            return _fake_stat(st, st_uid=os.geteuid() + 1)
        return st

    monkeypatch.setattr(review_scratch.os, "stat", patched)


def test_private_root_owner_check_refuses_a_foreign_child(tmp_path, monkeypatch):
    child = tmp_path / "r01"
    child.mkdir(mode=0o700)
    _patch_owner_for_path(monkeypatch, child)
    with pytest.raises(review_scratch.Refusal, match=r"^round must be owned by the current user: "):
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
    # The private root's own owner check refused, not the shared-root check or another refusal.
    assert err == (
        f"review-scratch: refused: round must be owned by the current user: {_q(os.path.realpath(round_dir))}\n"
    ), err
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
    # The private root's own owner check, not the shared-root one ("... or group/other-writable").
    assert (
        f"review-scratch: warning: skipped {_q(os.path.realpath(round_dir))}: not owned by the current user\n"
    ) in err, err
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
    real_unlink = os.unlink
    swapped = []

    def unlink_then_swap(path, *args, **kwargs):
        real_unlink(path, *args, **kwargs)
        aside = [name for name in os.listdir(parent) if name.startswith(review_scratch.SWEEPING_PREFIX)]
        if path == review_scratch.SESSION_MARKER and kwargs.get("dir_fd") is not None and aside and not swapped:
            # The marker goes last, so the delete is past its last pass: swap before the final rmdir.
            display_path = str(parent / aside[0])
            os.rename(display_path, display_path + "-pinned")
            os.mkdir(display_path, 0o700)  # empty, so only the identity check keeps an rmdir off it
            swapped.append(display_path)

    monkeypatch.setattr(review_scratch.os, "unlink", unlink_then_swap)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert swapped, "the swap hook never ran: the arm did not reach the final rmdir"
    payload = json.loads(out)
    assert rc == review_scratch.DELETE_FAILED, err
    assert [item["error"] for item in payload["failed"]] == ["changed before removal"]
    assert (parent / os.path.basename(swapped[0])).is_dir()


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


@pytest.mark.parametrize(
    "pid", [os.getpid(), 424242, 0, 9999999999], ids=["this-process", "no-such-process", "zero", "past-pid_t"]
)
@pytest.mark.parametrize(
    ("changed_ago", "kept"),
    [(review_scratch.LEFTOVER_ACTIVE_SECONDS - 1, True), (review_scratch.LEFTOVER_ACTIVE_SECONDS, False)],
)
def test_a_leftover_is_active_for_under_one_hour_whatever_its_pid(
    tmp_path, capsys, clock, changed_ago, kept, pid
):
    """A leftover counts as a running sweeper's only while it changed less than
    one hour ago, whatever PID its name carries: a live one (this process) does
    not keep an older aside, and one no process has here (a sweeper in another
    PID namespace looks like that), PID 0 or one past pid_t does not let a
    recent aside be taken over."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    leftover = make_leftover(parent, "0a1b2c3d", pid, changed_ago)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    payload = json.loads(out)
    assert leftover.is_dir() is kept
    if kept:
        reasons = _reasons(payload)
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
    reasons = _reasons(json.loads(out))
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

    def judge_with_a_concurrent_sweep(fd, display, now, threshold_s, deadline, **kwargs):
        name = os.path.basename(display)
        if not second and name.startswith(review_scratch.SWEEPING_PREFIX):
            # Flag first: an inner sweeper that judges this aside must reach the real walk.
            second.append((name, None))
            second[0] = (name, review_scratch.sweep_parent(
                str(parent), "22222222", review_scratch.DEFAULT_ORPHAN_HOURS, False, []
            ))
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge_with_a_concurrent_sweep)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert second, "the post-rename re-check never ran on the aside"
    aside, concurrent = second[0]
    reasons = _reasons(concurrent)
    assert reasons.get(aside) == "sweeper running"
    assert concurrent["swept"] == []
    assert rc == 0, err
    assert json.loads(out)["swept"] == [str(root)]


def _sweep_a_root_recreated_during_the_recheck(tmp_path, capsys, monkeypatch):
    """Sweep a stale root; while its aside is re-judged, recreate the original name as an
    empty directory and report the aside live, so the sweep must rename it back."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt",))

    def judge_live_after_a_recreate(fd, display, now, threshold_s, deadline, **kwargs):
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX):
            root.mkdir(mode=0o700)
            return ("fresh", "recreated")
        return ("stale", "")

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge_live_after_a_recreate)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    asides = [p.name for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)]
    assert list(root.iterdir()) == [], "the recreated root was replaced by the aside"
    assert len(asides) == 1, sorted(p.name for p in parent.iterdir())
    message = f"live after rename; left as {parent}/{asides[0]} because {root.name} exists"  # a reason stays unquoted
    left = _q(f"{parent}/{asides[0]}")
    assert f"review-scratch: warning: live after rename; left as {left} because {_q(root.name)} exists" in err
    reasons = _reasons(json.loads(out))
    assert reasons[root.name] == message


def test_the_rename_back_never_replaces_a_recreated_root(tmp_path, capsys, clock, monkeypatch):
    """With the existence check blinded, the native no-replace rename alone keeps
    a root recreated after the check (rename onto an empty directory succeeds).
    On Linux the native call must work (renameat2 with RENAME_NOREPLACE), so a
    wrong flag or a missing call fails here; elsewhere this is skipped where the
    filesystem refuses the call (EINVAL, EOPNOTSUPP and the like), since the
    helper then falls back to the check this test blinds."""
    _skip_unless_the_native_rename_works(tmp_path, "the check alone keeps a recreated root there")
    monkeypatch.setattr(review_scratch, "_name_taken_at", lambda _fd, _name: False)
    _sweep_a_root_recreated_during_the_recheck(tmp_path, capsys, monkeypatch)


def _failing_native(err):
    def native(*_args):
        ctypes.set_errno(err)
        return -1

    return (native, review_scratch.RENAME_NOREPLACE)


def _distinct_errno_names(*names):
    """The names among NAMES that exist here, one per errno value (the first
    name wins), so an alias such as EOPNOTSUPP == ENOTSUP on Linux runs once."""
    seen = {}
    for name in names:
        if hasattr(errno, name):
            seen.setdefault(getattr(errno, name), name)
    return list(seen.values())


@pytest.mark.parametrize("native", [None, *_distinct_errno_names("ENOSYS", "EINVAL", "ENOTSUP", "EOPNOTSUPP")])
def test_without_native_no_replace_the_rename_back_checks_first(
    tmp_path, capsys, clock, monkeypatch, native
):
    """No native call, or one whose call or flag is unsupported, falls back to check-then-rename."""
    found = None if native is None else _failing_native(getattr(errno, native))
    monkeypatch.setattr(review_scratch, "_native_noreplace", lambda: found)
    _sweep_a_root_recreated_during_the_recheck(tmp_path, capsys, monkeypatch)


@pytest.mark.parametrize("command", ["end", "prune"])
def test_heartbeat_rewrites_a_whitespace_only_marker(tmp_path, capsys, command):
    """End and prune replace a marker that reads blank, as begin does."""
    root, marker = make_review_root(tmp_path)
    marker.write_text("  \n", encoding="utf-8")
    session = root.name[len(review_scratch.ROOT_PREFIX):]
    argv = {
        "end": ("end", "--root", str(root), "--label", "r01"),
        "prune": ("prune", "--root", str(root), "--keep", "1"),
    }[command]
    rc, _out, err = run(capsys, *argv, "--session", session)
    assert rc == 0, err
    assert marker.read_text(encoding="utf-8") == session + "\n"


def test_the_usage_lists_begin_orphan_hours():
    """The begin usage line names --orphan-hours."""
    doc = review_scratch.__doc__ or ""
    begin = doc[doc.index("  begin  "):doc.index("  end  ")]
    assert f"[--orphan-hours {review_scratch.DEFAULT_ORPHAN_HOURS:g}]" in begin, begin


COMMANDS = Path(review_scratch.__file__).resolve().parent.parent / "commands"
ONE_ROUND = "valid for this round only: for a later round, use only the path the lead sends and never construct one, and write nothing into a round after the lead ends it"


def test_task_b_template_and_list_carry_the_one_round_rule():
    """The Task B template's SCRATCH text and the Task B list both carry the rule."""
    lines = (COMMANDS / "peer-review.md").read_text(encoding="utf-8").splitlines()
    template = [line for line in lines if "SCRATCH: your scratch path is" in line]
    carries = [line for line in lines if "Task B's `description` carries the review mission" in line]
    assert len(template) == 1 and ONE_ROUND in template[0]
    assert len(carries) == 1 and ONE_ROUND in carries[0]


def _stale_parent(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt", "r01/sub/old.txt"))
    return parent, root


def test_sweep_refuses_a_session_that_is_not_8_hex(tmp_path, capsys, clock):
    """A loose tag such as aaaaaaaa-6fce would drop the own-session skip; the refusal
    comes before any walk, so a stale foreign root a sweep would delete is kept."""
    parent, stale = _stale_parent(tmp_path)
    rc, out, err = run(capsys, "sweep", "--session", "aaaaaaaa-6fce", "--parent", str(parent))
    assert rc == review_scratch.USAGE, err
    assert "exactly 8 lowercase hex" in err
    assert (stale / "r01" / "old.txt").is_file()


def test_a_non_hex_begin_skips_the_sweep_and_keeps_every_stale_root(tmp_path, capsys, clock):
    """Begin accepts a tag sweep refuses; the sweep command that finishes what a
    round-start sweep leaves takes only an 8-hex --session, so begin skips the sweep
    with a warning and keeps its own exit. The stale root of the 8-hex tag its own
    tag starts with (pact-review-aaaaaaaa, not its own root) and a stale foreign root
    are both kept."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    prefix_root = make_session_root(parent, "aaaaaaaa", files=("r01/old.txt",))
    other = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt",))
    root = parent / "pact-review-aaaaaaaa-6fce"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", "aaaaaaaa-6fce",
        "--label", "r01", "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert (
        "review-scratch: warning: sweep skipped: --session \"aaaaaaaa-6fce\" is not 8 "
        "lowercase hex characters, which the sweep command requires, so no sweep command "
        "could finish what this sweep leaves\n"
    ) in err
    assert json.loads(out)["swept"] == []
    assert prefix_root.is_dir() and other.is_dir()
    assert (root / "r01" / "tmp").is_dir()


def _wrap_up_review_scratch_order():
    """The keep-99 prune, sweep and keep-0 prune in the order wrap-up's step 3 bullet runs them."""
    lines = (COMMANDS / "wrap-up.md").read_text(encoding="utf-8").splitlines()
    bullet = [line for line in lines if line.startswith("- **Sweep review scratch**")]
    assert len(bullet) == 1, "wrap-up.md no longer has exactly one review-scratch bullet"
    sweeps = [m.start() for m in re.finditer(r" sweep --session 3f2a9c1e", bullet[0])]
    prunes = [m.start() for m in re.finditer(r'prune --session 3f2a9c1e --root "[^"]*" --keep 0', bullet[0])]
    assert sweeps and prunes, (sweeps, prunes)
    assert bullet[0].startswith("- **Sweep review scratch**: first run the prune named below with `--keep 99`"), bullet[0]
    if max(sweeps) > min(prunes):
        return ["prune", "prune-keep-99", "sweep"]  # a sweep after the --keep 0 prune: the replay then fails
    return ["prune-keep-99", "sweep", "prune"]


def test_wrap_up_sweeps_a_named_aside_only_once_the_user_needs_nothing_from_it():
    text = (COMMANDS / "wrap-up.md").read_text(encoding="utf-8")
    [bullet] = [line for line in text.splitlines() if line.startswith("- **Sweep review scratch**")]
    assert (
        "first run the prune named below with `--keep 99` in place of `--keep 0`, by the timeout, "
        "waiting, re-run and reporting rules given for it there, and start no sweep until it has finished. If its last "
        "run ends in any way other than exit 0 or 4, or prints a `could not look for other roots of this session` warning, "
        "skip the sweep, tell the user that it was skipped and why, and go on with the prune below; exit 4 alone does not bar "
        "the sweep. Then, when a "
        "line printed by a review-scratch command of this session, that prune included, named an aside of this session "
        "(`.pact-review-sweeping-`, then this session's tag) that is still there, ask the user whether anything more is needed "
        "from it; unless the user has said that nothing is, skip the sweep, tell the user that it was skipped and the aside's "
        "path, and go on with the prune below."
    ) in bullet


def test_wrap_ups_sweep_keeps_a_root_an_earlier_sweep_could_not_delete(tmp_path, capsys, monkeypatch):
    """A sweep that fails to delete a dead root
    records it in this session's own root; wrap-up, replayed in the order its
    step 3 states, must read that record (exit 0, the cached line) rather than
    prune the own root first and fail on the same root again."""
    box = [NOW]
    monkeypatch.setattr(review_scratch, "_now", lambda: box[0])
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    own = make_session_root(parent, OWN, files=("r01/live.txt",), age_hours=0)
    stuck = make_session_root(parent, "0a1b2c3d", files=("r01/f.txt",))
    real_unlink = os.unlink

    def undeletable(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", "f.txt")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", undeletable)
    sweep = ("sweep", "--session", OWN, "--parent", str(parent))
    rc, _out, err = run(capsys, *sweep)
    assert rc == review_scratch.DELETE_FAILED, err

    box[0] = NOW + 2 * HOUR  # the session ends later, inside the orphan age
    steps = {
        "sweep": sweep,
        "prune-keep-99": ("prune", "--session", OWN, "--root", str(own), "--keep", "99"),
        "prune": ("prune", "--session", OWN, "--root", str(own), "--keep", "0"),
    }
    results = {}
    for step in _wrap_up_review_scratch_order():
        results[step] = run(capsys, *steps[step])
    assert results["prune-keep-99"][0] == 0, results["prune-keep-99"][2]
    rc, _out, err = results["sweep"]
    assert rc == 0, f"wrap-up's sweep failed on the root again: {err}"
    assert 'although it is stale: "cannot delete: ' in err and '(cached)";' in err, err
    assert results["prune"][0] == 0, results["prune"][2]
    assert not own.exists()
    assert (stuck / "r01" / "f.txt").is_file(), "the root the sweep could not delete was removed"


def test_a_disabled_non_hex_begin_says_nothing_about_the_sweep(tmp_path, capsys, clock):
    """With an orphan age of 0 the sweep does nothing, so a begin
    with a non-8-hex tag prints no sweep line at all, the tag warning included."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    other_root = make_session_root(parent, "aaaaaaaa", files=("r01/old.txt",))
    root = parent / "pact-review-aaaaaaaa-6fce"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", "aaaaaaaa-6fce",
        "--label", "r01", "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == 0, err
    # begin prints paths under parent, whose own name can hold the word.
    assert [line for line in err.splitlines() if "sweep" in line.replace(str(parent), "")] == [], err
    assert json.loads(out)["swept"] == []
    assert other_root.is_dir()


def test_a_non_hex_begin_gets_no_pasteable_sweep_command(tmp_path, capsys, monkeypatch):
    """Sweep refuses a non-hex tag, so begin's exit-3 hint never prints one."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    root = tmp_path / "pact-review-test"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", "test", "--label", "r01", "--min-free-gb", "15"
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    # The sweep never ran, so the hint says so rather than promising one.
    assert "; the sweep did not run (--session is not 8 lowercase hex characters)" in err, err
    assert "are swept after" not in err
    assert " sweep --session" not in err


@pytest.mark.parametrize("source", ["--orphan-hours 0", "PACT_REVIEW_ORPHAN_HOURS=0"])
def test_an_exit3_hint_names_what_disabled_the_sweep(tmp_path, capsys, monkeypatch, source):
    """An exit-3 begin whose sweep is disabled names the flag or the
    environment variable that set the age to 0."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    argv = ["begin", "--root", str(tmp_path / f"pact-review-{OWN}"), "--session", OWN,
            "--label", "r01", "--min-free-gb", "15"]
    if source.startswith("--"):
        argv += ["--orphan-hours", "0"]
    else:
        monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
    rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert f"; the sweep is disabled ({source})" in err, err


def test_an_exit3_begin_with_a_bad_orphan_age_env_says_why_the_sweep_did_not_run(
    tmp_path, capsys, monkeypatch
):
    """A bad PACT_REVIEW_ORPHAN_HOURS skips begin's sweep, so its exit-3
    hint names that error, and no sweep summary line reports an age never used."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "12")
    rc, out, err = run(
        capsys, "begin", "--root", str(tmp_path / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r01", "--min-free-gb", "15",
    )
    message = "orphan age must be 0 (disabled) or at least 24 hours: 12 (from PACT_REVIEW_ORPHAN_HOURS)"
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    assert f"; the sweep did not run ({message})" in err, err
    assert f"review-scratch: warning: sweep skipped: {message}\n" in err, err
    assert "review-scratch: sweep parent=" not in err, "a skipped sweep printed a summary line"
    assert "are swept after" not in err


def _unjudged_cases():
    def walk_limit(monkeypatch, root, parent):
        # The depth cap: the sweep command has no entry cap.
        monkeypatch.setattr(review_scratch, "WALK_DEPTH_LIMIT", 1)
        return "walk-limit"

    def mount_point(monkeypatch, root, parent):
        sub_ino = (root / "r01" / "sub").stat().st_ino
        real_stat = os.stat

        def other_device(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            return _fake_stat(st, st_dev=st.st_dev + 1) if st.st_ino == sub_ino else st

        monkeypatch.setattr(review_scratch.os, "stat", other_device)
        return f"cannot judge: mount point at {_q(str(root / 'r01' / 'sub'))}"

    def fd_exhaustion(monkeypatch, root, parent):
        real_open = os.open

        def no_fds(path, *args, **kwargs):
            if path == root.name:
                raise OSError(errno.EMFILE, "Too many open files")
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch.os, "open", no_fds)
        return "cannot open: [Errno 24] Too many open files; if this repeats, raise the open-file limit (ulimit -n)"

    def unreadable_entry(monkeypatch, root, parent):
        real_stat = os.stat

        def denied(path, *args, **kwargs):
            if path == root.name:
                raise PermissionError(errno.EACCES, "Permission denied")
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch.os, "stat", denied)
        return "unreadable: [Errno 13] Permission denied"

    def bad_marker(monkeypatch, root, parent):
        marker = root / review_scratch.SESSION_MARKER
        marker.unlink()
        marker.mkdir()
        return f"marker: session marker must be a regular file: {_q(str(marker))}"

    def round_probe(monkeypatch, root, parent):
        (root / review_scratch.SESSION_MARKER).unlink()

        def broken(_fd):
            raise OSError(errno.EIO, "I/O error")

        monkeypatch.setattr(review_scratch, "_has_round_dir", broken)
        return f"cannot judge: {_q(str(root))}: [Errno 5] I/O error"

    def after_rename(monkeypatch, root, parent):
        real_judge = review_scratch.judge_liveness_fd
        calls = []

        def stale_then_limit(fd, display, now, threshold_s, deadline, **kwargs):
            calls.append(display)
            return real_judge(fd, display, now, threshold_s, deadline, **kwargs) if len(calls) == 1 else ("walk-limit", "")

        monkeypatch.setattr(review_scratch, "judge_liveness_fd", stale_then_limit)
        return "walk-limit after rename"

    def after_rename_error(monkeypatch, root, parent):
        real_judge = review_scratch.judge_liveness_fd
        calls = []

        def stale_then_error(fd, display, now, threshold_s, deadline, **kwargs):
            calls.append(display)
            if len(calls) == 1:
                return real_judge(fd, display, now, threshold_s, deadline, **kwargs)
            return ("error", "mount point at X")

        monkeypatch.setattr(review_scratch, "judge_liveness_fd", stale_then_error)
        return "cannot judge after rename: mount point at X"

    def unsafe_mode(monkeypatch, root, parent):
        root.chmod(0o770)
        return "group/other-writable"

    def other_device_root(monkeypatch, root, parent):
        root_ino, real_stat = root.stat().st_ino, os.stat

        def apart(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            return _fake_stat(st, st_dev=st.st_dev + 1) if st.st_ino == root_ino else st

        monkeypatch.setattr(review_scratch.os, "stat", apart)
        return "other device"

    def mounted_root(monkeypatch, root, parent):
        _mount_apart(monkeypatch, root)
        return review_scratch.MOUNT_ROOT_REASON

    def no_marker(monkeypatch, root, parent):
        (root / review_scratch.SESSION_MARKER).unlink()
        (root / "r01").rename(root / "notes")
        return review_scratch.NO_MARKER_REASON

    def unreadable_directory(monkeypatch, root, parent):
        (root / "r01" / "sub").chmod(0o300)
        return f"cannot judge: unreadable directory {_q(str(root / 'r01' / 'sub'))}"

    return [
        walk_limit, mount_point, fd_exhaustion, unreadable_entry, bad_marker, round_probe,
        after_rename, after_rename_error, unsafe_mode, other_device_root, mounted_root, no_marker,
        pytest.param(unreadable_directory, marks=needs_non_root),
    ]


@pytest.mark.parametrize("case", _unjudged_cases(), ids=lambda case: case.__name__)
def test_sweep_names_every_root_it_keeps_without_judging(tmp_path, capsys, clock, monkeypatch, case):
    """Each path below that keeps a root without a liveness verdict prints the root
    and its reason, so an operator can remove it by hand. Tested elsewhere, with their own
    advice: a marker naming another session, an empty or refilled unmarked root, contents
    dated only ahead. A root another user owns is kept without a line
    (test_sweep_skips_a_foreign_owned_root)."""
    parent, root = _stale_parent(tmp_path)
    reason = case(monkeypatch, root, parent)
    try:
        rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    finally:
        for sub in root.glob("r01/sub"):
            sub.chmod(0o700)
    assert rc == 0, err
    assert root.is_dir()
    line = [x for x in err.splitlines() if x.startswith(review_scratch.UNJUDGED_PREFIX)]
    assert len(line) == 1, err
    # The reason exactly: it ends at the "; " before the advice, so a longer reason does not pass.
    assert line[0].startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(str(root))} without judging it: {reason}; "), line[0]


def test_an_exit3_begin_names_the_roots_kept_without_judging(tmp_path, capsys, clock, monkeypatch):
    """The free-space refusal lists each unjudged root, here one kept for the
    entry limit, which only the sweep command judges again."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 1)
    parent, stale = _stale_parent(tmp_path)
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "15"
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    kept = (
        f"{review_scratch.UNJUDGED_PREFIX}{_q(str(stale))} without judging it: entry-limit; "
        "run the sweep command, which has no entry limit, to judge it"
    )
    assert kept in err.splitlines(), err
    summary = "the sweep kept 1 root(s) without judging them for a lasting reason (listed below)"
    assert summary in err
    assert err.index(summary) < err.index(kept), "the kept roots print above the line that says below"
    assert stale.is_dir()


class _OrderedListing:
    """A scandir iterator whose entries come in a forced order."""

    def __init__(self, it, order):
        entries = list(it)
        it.close()
        if order == "reversed":
            entries.reverse()
        self._entries = iter(entries)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._entries)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize("order", ["natural", "reversed"])
def test_a_running_delete_keeps_its_aside_active(tmp_path, capsys, monkeypatch, order):
    """The deleting sweeper offers to re-stamp the aside at each directory it enters
    and stamps it once STAMP_EVERY_SECONDS have passed since its last stamp, so a
    delete that outlives LEFTOVER_ACTIVE_SECONDS still reads as active. The aside is
    stat'ed at the unlink of the first file of r01/a and r01/b and again at the
    second's: the clock passes the active window (and so the stamp interval) at the
    first, after its directory was entered, so that stat reads stale, and only the
    stamp at the directory entered after it makes the second read active.

    One arm takes the filesystem's own listing order and the other its reverse, so the
    two delete r01/a and r01/b in both orders, whatever that order is. Only unlinks
    inside r01/a and r01/b are judged: the marker is unlinked last, after r01 is
    removed, which sets the aside's mtime to the real time, and the fake clock reads
    that as about a year old."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    make_session_root(parent, "0a1b2c3d", files=("r01/a/f1.txt", "r01/b/f2.txt"))
    clock = [NOW]
    monkeypatch.setattr(review_scratch, "_now", lambda: clock[0])
    real_unlink = os.unlink
    seen = []

    def unlink_and_age(path, *args, **kwargs):
        aside = [p for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)]
        if aside and path in ("f1.txt", "f2.txt"):
            if not seen:
                clock[0] = NOW + 2 * HOUR  # the delete has now run past the active window
            seen.append(os.stat(aside[0], follow_symlinks=False))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", unlink_and_age)
    if order != "natural":
        real_scandir = os.scandir
        monkeypatch.setattr(
            review_scratch.os, "scandir", lambda path=".": _OrderedListing(real_scandir(path), order)
        )
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 0, err
    assert len(seen) == 2, "the delete did not reach both files"
    assert not review_scratch._leftover_active(seen[0]), "the first stat already read a stamp past the window"
    assert review_scratch._leftover_active(seen[-1]), "the aside looked abandoned mid-delete"


# --- begin --lane and a lane directory with no marker -------------------------

UNMARKED = "lane directory exists without its marker: "
RESIDUE_WARNING = "had no marker and was empty or held only an empty tmp"
CHANGED = "changed before begin registered it"
CANNOT_INSPECT = "cannot inspect lane directory with no marker "


def _lane_begin(capsys, root, lane=None, label="r01", keep="2", min_free="0"):
    argv = ["begin", "--root", str(root), "--session", "3f2a9c1e", "--label", label, "--min-free-gb", min_free,
            "--keep", keep]
    if lane is not None:
        argv += ["--lane", lane]
    return run(capsys, *argv)


@pytest.fixture
def lane_root(tmp_path, capsys):
    """A root holding rounds r00 and r01, so a lane begin with --keep 1 prunes r00."""
    root = tmp_path / "pact-review-3f2a9c1e"
    for label in ("r00", "r01"):
        rc, _out, err = _lane_begin(capsys, root, label=label)
        assert rc == review_scratch.OK, err
    return root


def test_begin_lane_refuses_a_lane_directory_with_no_marker(lane_root, capsys):
    """A reviewer's directory named like the lane is not registered, so a later
    begin never clears its tmp; the refusal writes no marker and clears nothing."""
    lane = lane_root / "r01" / "sec-x"
    (lane / "tmp").mkdir(parents=True)
    (lane / "tmp" / "f").write_text("keep")
    (lane / "f2").write_text("keep")
    rc, out, err = _lane_begin(capsys, lane_root, "sec-x", keep="1")
    assert rc == review_scratch.REFUSED, err
    assert out == ""
    assert (lane_root / "r00").is_dir(), "the refused begin pruned a round"
    assert f"review-scratch: refused: {UNMARKED}{_q(lane)}; begin left it in place and cleared nothing in it" in err
    assert not (lane_root / "r01" / ".pact-review-lane-sec-x").exists()
    rc, _out, err = _lane_begin(capsys, lane_root, label="r02")
    assert rc == review_scratch.OK, err
    assert (lane / "tmp" / "f").read_text() == "keep"
    assert (lane / "f2").read_text() == "keep"


@pytest.mark.parametrize("shape", [
    "a file beside an empty tmp", "a file in tmp", "a file only", "a directory beside an empty tmp",
])
def test_begin_lane_refuses_an_unmarked_lane_holding_more_than_an_empty_tmp(lane_root, capsys, shape):
    lane = lane_root / "r01" / "sec-x"
    lane.mkdir()
    if shape == "a file beside an empty tmp":
        (lane / "tmp").mkdir()
        (lane / "f2").write_text("keep")
    elif shape == "a file in tmp":
        (lane / "tmp").mkdir()
        (lane / "tmp" / "f").write_text("keep")
    elif shape == "a file only":
        (lane / "f2").write_text("keep")
    else:
        (lane / "tmp").mkdir()
        (lane / "other").mkdir()
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.REFUSED, err
    assert f"review-scratch: refused: {UNMARKED}{_q(lane)}" in err
    assert not (lane_root / "r01" / ".pact-review-lane-sec-x").exists()
    assert RESIDUE_WARNING not in err


@pytest.mark.parametrize("with_tmp", [False, True])
def test_begin_lane_registers_a_stopped_lane_begins_residue_with_a_warning(lane_root, capsys, with_tmp):
    """A lane begin stopped between its mkdir and its marker write leaves the lane
    empty or holding only an empty tmp; its re-run registers that lane."""
    lane = lane_root / "r01" / "sec-x"
    lane.mkdir()
    if with_tmp:
        (lane / "tmp").mkdir()
    rc, out, err = _lane_begin(capsys, lane_root, "sec-x", keep="1")
    assert rc == review_scratch.OK, err
    assert not (lane_root / "r00").exists(), "the control: this lane begin prunes r00"
    assert json.loads(out)["lane"] == str(lane)
    assert (lane_root / "r01" / ".pact-review-lane-sec-x").is_file()
    assert f"review-scratch: warning: lane {_q(lane)} {RESIDUE_WARNING}" in err


def test_begin_lane_rerun_with_its_marker_present_succeeds_without_a_warning(lane_root, capsys):
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.OK, err
    work = lane_root / "r01" / "sec-x" / "tmp" / "f"
    work.write_text("work")
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.OK and work.read_text() == "work", err
    assert UNMARKED not in err and RESIDUE_WARNING not in err


def test_begin_lane_that_recreates_its_round_registers_the_lane(tmp_path, capsys):
    root = tmp_path / "pact-review-3f2a9c1e"
    rc, _out, err = _lane_begin(capsys, root, "sec-x")
    assert rc == review_scratch.OK, err
    assert "this --lane begin recreated it empty" in err
    assert (root / "r01" / ".pact-review-lane-sec-x").is_file()
    assert UNMARKED not in err and RESIDUE_WARNING not in err


def test_a_lane_rewritten_after_its_root_is_recreated_is_refused_and_ended_with_the_round(tmp_path, capsys):
    """The root-moved case peer-review.md covers: the root is gone, the cold begin
    recreates it, and a warm reviewer writing into its lane makes the lane again with
    no marker; the lane re-run refuses it, clearing nothing, and end still removes it."""
    root = tmp_path / "pact-review-3f2a9c1e"
    for lane in (None, "sec-x"):
        rc, _out, err = _lane_begin(capsys, root, lane)
        assert rc == review_scratch.OK, err
    root.rename(tmp_path / "gone")
    rc, _out, err = _lane_begin(capsys, root)
    assert rc == review_scratch.OK, err
    lane = root / "r01" / "sec-x"
    lane.mkdir()
    (lane / "notes.md").write_text("keep")
    rc, _out, err = _lane_begin(capsys, root, "sec-x")
    assert rc == review_scratch.REFUSED, err
    assert f"review-scratch: refused: {UNMARKED}{_q(lane)}" in err
    assert (lane / "notes.md").read_text() == "keep"
    rc, _out, err = run(capsys, "end", "--root", str(root), "--session", "3f2a9c1e", "--label", "r01")
    assert rc == review_scratch.OK, err
    assert not (root / "r01").exists()


def test_begin_lane_rerun_after_a_rolled_back_marker_write_succeeds(lane_root, capsys, monkeypatch):
    real = review_scratch.write_lane_marker

    def failing(*args, **kwargs):
        raise review_scratch.UsageError("cannot write lane marker: injected")

    monkeypatch.setattr(review_scratch, "write_lane_marker", failing)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.USAGE, err
    assert not (lane_root / "r01" / "sec-x").exists()
    monkeypatch.setattr(review_scratch, "write_lane_marker", real)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.OK, err
    assert (lane_root / "r01" / ".pact-review-lane-sec-x").is_file()
    assert UNMARKED not in err and RESIDUE_WARNING not in err


def test_begin_lane_refuses_a_lane_directory_made_after_its_check(lane_root, capsys, monkeypatch):
    """A lane directory that appears between the pre-prune check and begin's own
    mkdir is judged again before the marker: refused, no marker, nothing removed."""
    lane = lane_root / "r01" / "sec-x"
    real = review_scratch.ensure_private_child

    def racing(parent_fd, name, display_path):
        if name == "sec-x":
            lane.mkdir()
            (lane / "f2").write_text("keep")
        return real(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", racing)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.REFUSED, err
    line = _refusal_line(err)  # the lane's own refusal: one naming the round is read as the whole round's
    assert line.startswith(f"review-scratch: refused: {UNMARKED}{_q(lane)}; ") and "; pruned=" in line, line
    assert _q(lane_root / "r01") not in line, line
    assert not (lane_root / "r01" / ".pact-review-lane-sec-x").exists()
    assert (lane / "f2").read_text() == "keep"


@pytest.mark.parametrize("help_text, clause", [
    ("HELP_SWEEP", "deleted like any other, including one that carries the sweeping session's own tag"),
    ("HELP_BEGIN", "writing no marker and clearing nothing in that lane"),
    ("HELP_BEGIN", "that one is registered, with a warning once its marker is written, unless begin then fails and removes that marker."),
    ("HELP_BEGIN", "one made or filled after that check is refused once begin has pruned, and the refusal names the rounds pruned= already"),
    ("HELP_BEGIN", "never another begin's, removes the lane only if it made it and it is empty, and otherwise leaves it in place. "
                   "A begin killed between writing that marker and this check leaves the marker, and a later begin that keeps the "
                   "round then clears that lane's tmp, with what was put there."),
])
def test_help_states_the_lane_and_own_tag_rules(help_text, clause):
    assert clause in " ".join(getattr(review_scratch, help_text).split()), (help_text, clause)


def test_begin_lane_warns_of_residue_only_once_its_marker_is_written(lane_root, capsys, monkeypatch):
    """A residue lane judged at the pre-prune check but refused later (here exit 3,
    free space) is not registered, so the warning saying it was is not printed."""
    lane = lane_root / "r01" / "sec-x"
    lane.mkdir()
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _path: types.SimpleNamespace(free=0))
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x", min_free="1")
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert not (lane_root / "r01" / ".pact-review-lane-sec-x").exists()
    assert RESIDUE_WARNING not in err


def test_begin_lane_warns_of_residue_adopted_after_its_pre_prune_check(lane_root, capsys, monkeypatch):
    """An empty lane that appears between the pre-prune check and begin's own mkdir
    is residue: registered, with the same warning as one found before the prune."""
    lane = lane_root / "r01" / "sec-x"
    real = review_scratch.ensure_private_child

    def racing(parent_fd, name, display_path):
        if name == "sec-x" and not lane.exists():
            lane.mkdir()
        return real(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", racing)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.OK, err
    assert (lane_root / "r01" / ".pact-review-lane-sec-x").is_file()
    assert f"review-scratch: warning: lane {_q(lane)} {RESIDUE_WARNING}" in err


@pytest.mark.parametrize("made", [True, False], ids=["made-by-this-begin", "found-as-residue"])
def test_begin_lane_refusal_says_what_becomes_of_the_lane(lane_root, capsys, monkeypatch, made):
    """A lane this begin made is removed again when it is empty by the rollback, and
    the refusal says so; one it found stays in place, and the refusal says that."""
    lane = lane_root / "r01" / "sec-x"
    if not made:
        lane.mkdir(mode=0o700)
    monkeypatch.setattr(review_scratch, "unmarked_lane_is_residue", lambda *_args: False)
    if not made:
        monkeypatch.setattr(review_scratch, "check_unmarked_lane", lambda *_args: None)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.REFUSED, err
    kept = "" if made else " and left the lane in place"
    said = f"{_q(lane)} {CHANGED} (it gained content); begin removed its own marker{kept}; if that directory is still "
    said += "there, choose another --lane name or move it out of the round, then re-run"
    assert said in err, err
    assert ("; begin removed the lane it made; pruned=-" in err) is made and "begin left the lane it made" not in err, err
    assert lane.exists() is not made and "failed=" not in err, err


def test_begin_lane_never_says_it_left_a_lane_that_is_gone(lane_root, capsys, monkeypatch):
    """A lane begin found, moved away before the check that follows its marker, is
    not said to be left in place."""
    lane = lane_root / "r01" / "sec-x"
    lane.mkdir(mode=0o700)
    real = review_scratch.write_lane_marker

    def written_then_moved(*args, **kwargs):
        created = real(*args, **kwargs)
        os.rename(lane, lane_root.parent / "moved")
        return created

    monkeypatch.setattr(review_scratch, "write_lane_marker", written_then_moved)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.REFUSED and not lane.exists(), err
    assert f"{_q(lane)} {CHANGED} (cannot inspect it: " in err, err
    assert "begin removed its own marker; if that directory is still there" in err and "in place" not in err, err


def test_begin_lane_refuses_a_lane_filled_just_after_its_marker(lane_root, capsys, monkeypatch):
    """Content written into the lane just after its marker is written is caught by the
    check that follows: begin removes its own marker, refuses with exit 2 and
    leaves the lane, content and all, in place (named in failed=)."""
    lane = lane_root / "r01" / "sec-x"
    real = review_scratch.write_lane_marker

    def filling(*args, **kwargs):
        created = real(*args, **kwargs)
        (lane / "clone.txt").write_text("keep")
        return created

    monkeypatch.setattr(review_scratch, "write_lane_marker", filling)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.REFUSED, err
    line = _refusal_line(err)  # the lane's own refusal: one naming the round is read as the whole round's
    assert line.startswith(f"review-scratch: refused: lane directory {_q(lane)} {CHANGED} (it gained content); "), line
    assert "; begin removed its own marker; if that directory" in line, line
    assert "; begin left the lane it made in place; pruned=-" in line and _q(lane_root / "r01") not in line, line
    assert not (lane_root / "r01" / ".pact-review-lane-sec-x").exists()
    assert (lane / "clone.txt").read_text() == "keep"
    assert f"failed={_q(lane)}" in err
    assert RESIDUE_WARNING not in err


def test_begin_lane_never_removes_another_begins_marker(lane_root, capsys, monkeypatch, no_root_lock):
    """Two lane begins for one lane: A creates the marker, content lands in the lane,
    then B finds A's marker and proceeds without re-checking a lane it did not
    register, so it exits 0 and leaves A's marker there; A then finds the content and refuses,
    removing that marker, its own, so B's lane ends unregistered and a later begin clears
    nothing in it."""
    lane = lane_root / "r01" / "sec-x"
    real = review_scratch.write_lane_marker
    marker = lane_root / "r01" / ".pact-review-lane-sec-x"
    created_by, b_rc, marker_after_b = [], [], []

    def concurrent(*args, **kwargs):
        # Recorded, not asserted here: an assert raised inside begin reads as exit 5.
        created = real(*args, **kwargs)
        created_by.append(created)
        if len(created_by) == 1:
            (lane / "notes.txt").write_text("written before B")
            b_rc.append(review_scratch.main([
                "begin", "--root", str(lane_root), "--session", "3f2a9c1e", "--label", "r01",
                "--min-free-gb", "0", "--keep", "5", "--lane", "sec-x",
            ]))
            marker_after_b.append(marker.exists())
            (lane / "tmp" / "work").write_text("B's reviewer")
        return created

    monkeypatch.setattr(review_scratch, "write_lane_marker", concurrent)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x", keep="5")
    assert created_by == [True, False], "A creates the marker, then B finds it"
    assert b_rc == [review_scratch.OK], err
    assert marker_after_b == [True], "B removed a marker it did not create"
    assert rc == review_scratch.REFUSED, err
    assert CHANGED in err
    assert not marker.exists()
    monkeypatch.setattr(review_scratch, "write_lane_marker", real)
    rc, _out, err = _lane_begin(capsys, lane_root, label="r02", keep="5")
    assert rc == review_scratch.OK, err
    assert (lane / "tmp" / "work").read_text() == "B's reviewer"
    assert (lane / "notes.txt").read_text() == "written before B"


@needs_non_root
def test_begin_lane_refuses_an_unmarked_lane_it_cannot_inspect(lane_root, capsys):
    lane = lane_root / "r01" / "sec-x"
    (lane / "tmp").mkdir(parents=True)
    (lane / "tmp" / "f").write_text("keep")
    os.chmod(lane / "tmp", 0o000)
    try:
        rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
        assert rc == review_scratch.REFUSED, err
        assert f"review-scratch: refused: {CANNOT_INSPECT}{_q(lane)}: " in err
        assert not (lane_root / "r01" / ".pact-review-lane-sec-x").exists()
        rc, _out, err = _lane_begin(capsys, lane_root, label="r02")
        assert rc == review_scratch.OK, err
    finally:
        os.chmod(lane / "tmp", 0o700)
    assert (lane / "tmp" / "f").read_text() == "keep"


@pytest.mark.parametrize("arm", ["round", "lane"])
def test_begin_lane_names_the_path_it_could_not_open_for_the_lane_check(lane_root, capsys, monkeypatch, arm):
    """An unrepaired EACCES opening the round for the unmarked-lane check refuses as
    the round's own path, not the lane's; one inspecting the lane stays the lane's."""
    round_dir, lane = lane_root / "r01", lane_root / "r01" / "sec-x"
    lane.mkdir()
    failed = []
    if arm == "round":
        real = review_scratch.open_dir_at

        def refusing(parent_fd, name, *args, **kwargs):
            if name == "r01" and not failed:
                failed.append(None)
                raise PermissionError(errno.EACCES, "Permission denied", name)
            return real(parent_fd, name, *args, **kwargs)

        monkeypatch.setattr(review_scratch, "open_dir_at", refusing)
        head = f"review-scratch: refused: cannot open round directory {_q(round_dir)}: [Errno 13] Permission denied"
    else:
        real_residue = review_scratch.unmarked_lane_is_residue

        def refusing_residue(round_fd, name):
            if not failed:
                failed.append(None)
                raise PermissionError(errno.EACCES, "Permission denied", name)
            return real_residue(round_fd, name)

        monkeypatch.setattr(review_scratch, "unmarked_lane_is_residue", refusing_residue)
        head = f"review-scratch: refused: {CANNOT_INSPECT}{_q(lane)}: [Errno 13] Permission denied"
    real_begin, raised = review_scratch.cmd_begin, []

    def recording_begin(*args, **kwargs):
        try:
            return real_begin(*args, **kwargs)
        except Exception as exc:
            raised.append(type(exc))
            raise

    monkeypatch.setattr(review_scratch, "cmd_begin", recording_begin)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x", keep="1")
    assert failed == [None]
    assert rc == review_scratch.REFUSED, err
    # The class routes the refusal: a LaneRefusal is about a path in the round, a plain Refusal about the round.
    assert raised == [review_scratch.LaneRefusal if arm == "lane" else review_scratch.Refusal], raised
    line = _refusal_line(err)
    assert line.startswith(head), line
    assert (CANNOT_INSPECT in line) is (arm == "lane"), line
    assert (lane_root / "r00").is_dir(), "the refused begin pruned a round"
    assert not (lane_root / "r01" / ".pact-review-lane-sec-x").exists()


def test_a_marker_that_cannot_be_checked_counts_as_present(lane_root, capsys, monkeypatch):
    """lane_marker_present_at reads an error other than absence as a marker, so the
    late check defers to the marker write; a lane made with content after the
    pre-prune check is then caught after that write, never registered."""
    lane = lane_root / "r01" / "sec-x"
    marker = review_scratch.LANE_MARKER_PREFIX + "sec-x"
    real_stat, real_ensure = review_scratch.os.stat, review_scratch.ensure_private_child

    def eio_stat(path, *args, **kwargs):
        if path == marker and kwargs.get("dir_fd") is not None:
            raise OSError(errno.EIO, "Input/output error", path)
        return real_stat(path, *args, **kwargs)

    def racing(parent_fd, name, display_path):
        if name == "sec-x" and not lane.exists():
            lane.mkdir()
            (lane / "f2").write_text("keep")
            monkeypatch.setattr(review_scratch.os, "stat", eio_stat)
        return real_ensure(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", racing)
    round_fd = os.open(lane_root / "r00", os.O_RDONLY | os.O_DIRECTORY)
    try:
        monkeypatch.setattr(review_scratch.os, "stat", eio_stat)
        assert review_scratch.lane_marker_present_at(round_fd, "sec-x") is True
    finally:
        monkeypatch.setattr(review_scratch.os, "stat", real_stat)
        os.close(round_fd)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.REFUSED, err
    assert CHANGED in err and UNMARKED not in err
    assert not (lane_root / "r01" / ".pact-review-lane-sec-x").exists()
    assert (lane / "f2").read_text() == "keep"


@needs_non_root
@pytest.mark.parametrize("refusal", [
    ValueError("chmod: cannot use dir_fd and follow_symlinks together"),
    NotImplementedError("chmod: follow_symlinks unavailable on this platform"),
], ids=["ValueError", "NotImplementedError"])
def test_open_dir_at_reports_a_no_follow_chmod_cpython_refuses_as_the_denial(tmp_path, monkeypatch, refusal):
    """Without /proc, a platform listing chmod in supports_follow_symlinks repairs a
    mode-000 directory with a no-follow chmod. CPython raises ValueError (with
    dir_fd) or NotImplementedError when fchmodat refuses AT_SYMLINK_NOFOLLOW; that
    is a failed repair, so the PermissionError stands rather than exit 5."""
    (tmp_path / "locked").mkdir(mode=0o000)
    real_chmod = os.chmod
    monkeypatch.setattr(review_scratch, "PROC_FD_DIR", str(tmp_path / "no-proc"))

    calls = []

    def refusing_chmod(*args, **kwargs):
        calls.append((args, kwargs))
        raise refusal

    monkeypatch.setattr(review_scratch.os, "chmod", refusing_chmod)
    monkeypatch.setattr(review_scratch.os, "supports_follow_symlinks", {refusing_chmod})
    parent_fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(PermissionError):
            review_scratch.open_dir_at(parent_fd, "locked")
    finally:
        os.close(parent_fd)
        real_chmod(tmp_path / "locked", 0o700)
    # The PermissionError is the repair's, not the first open's: the no-follow chmod ran once.
    assert len(calls) == 1, calls
    assert calls[0][1].get("follow_symlinks") is False, calls


def _refusal_line(err):
    lines = [line for line in err.splitlines() if line.startswith("review-scratch: refused: ")]
    assert len(lines) == 1, err
    return lines[0]


@needs_non_root
def test_begin_lane_refuses_a_lane_it_cannot_inspect_after_its_marker(lane_root, capsys, monkeypatch):
    """An error re-checking the lane after this run's marker write refuses as a
    change: the marker is removed, the lane and its content left in place."""
    lane = lane_root / "r01" / "sec-x"
    real = review_scratch.write_lane_marker

    def locking(*args, **kwargs):
        created = real(*args, **kwargs)
        (lane / "tmp" / "work").write_text("keep")
        os.chmod(lane / "tmp", 0o000)
        return created

    monkeypatch.setattr(review_scratch, "write_lane_marker", locking)
    try:
        rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    finally:
        os.chmod(lane / "tmp", 0o700)
    assert rc == review_scratch.REFUSED, err
    assert f"lane directory {_q(lane)} {CHANGED} (cannot inspect it: [Errno 13] Permission denied" in err
    assert "begin removed its own marker; if that directory" in err and "; begin left the lane it made in place; pruned=-" in err
    assert not (lane_root / "r01" / ".pact-review-lane-sec-x").exists()
    assert (lane / "tmp" / "work").read_text() == "keep"


def test_begin_lane_says_to_remove_its_marker_by_hand_when_it_cannot(lane_root, capsys, monkeypatch):
    lane = lane_root / "r01" / "sec-x"
    marker = review_scratch.LANE_MARKER_PREFIX + "sec-x"
    real_marker, real_unlink = review_scratch.write_lane_marker, review_scratch.os.unlink

    def filling(*args, **kwargs):
        created = real_marker(*args, **kwargs)
        (lane / "f2").write_text("keep")
        return created

    def stuck(path, *args, **kwargs):
        if path == marker and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EPERM, "Operation not permitted", path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "write_lane_marker", filling)
    monkeypatch.setattr(review_scratch.os, "unlink", stuck)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.REFUSED, err
    assert (
        f"lane directory {_q(lane)} {CHANGED} (it gained content); begin could not remove its own marker "
        f"([Errno 1] Operation not permitted: {marker!r}), so remove it by hand; if that directory"
    ) in err
    assert (lane_root / "r01" / marker).is_file()
    assert (lane / "f2").read_text() == "keep"


def _run_to_exit(capsys, *argv):
    """run(), with argparse's usage-error exit read as the exit code main returns."""
    try:
        return run(capsys, *argv)
    except SystemExit as exc:
        captured = capsys.readouterr()
        return exc.code, captured.out, captured.err


LONG_ZEROS = "0." + "0" * 400  # a mantissa this long underflows to 0 by itself


@pytest.mark.parametrize("source", ["flag", "env"])
@pytest.mark.parametrize("value", [
    "1e-400", "-1e-400", "5e-999", "0.0001e-400", "\u0661e-400", "\uff11e-400", "\u0660.\u0661e-400",
    LONG_ZEROS + "1", LONG_ZEROS + "1e5",
], ids=lambda value: value if len(value) < 40 else f"long-zero-decimal{value[402:]}")
def test_an_orphan_age_that_underflows_to_zero_is_refused_not_a_disabled_sweep(
    tmp_path, capsys, monkeypatch, source, value
):
    """Only a zero as written turns the sweep off; a written nonzero value whose
    float is 0.0 is below the 24 h minimum and exits 1."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    argv = ["sweep", "--session", OWN, "--parent", str(parent)]
    if source == "flag":
        argv.append(f"--orphan-hours={value}")
    else:
        monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", value)
    rc, out, err = _run_to_exit(capsys, *argv)
    assert rc == review_scratch.USAGE, err
    assert out == ""
    assert f"orphan age must be 0 (disabled) or at least 24 hours: {value}" in err


@pytest.mark.parametrize("source", ["flag", "env"])
@pytest.mark.parametrize("value", [
    "0", "0.0", "-0", "0e5", ".0", "00", "\u0660", "\uff10e5", LONG_ZEROS, LONG_ZEROS + "e5",
], ids=lambda value: value if len(value) < 40 else f"long-zero{value[402:]}")
def test_an_orphan_age_written_as_zero_still_disables_the_sweep(
    tmp_path, capsys, monkeypatch, clock, source, value
):
    """A zero as written, in any digit form float() reads, turns the sweep off: a
    stale foreign root it would otherwise delete is kept."""
    parent, stale = _stale_parent(tmp_path)
    argv = ["sweep", "--session", OWN, "--parent", str(parent)]
    if source == "flag":
        argv.append(f"--orphan-hours={value}")
    else:
        monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", value)
    rc, _out, err = _run_to_exit(capsys, *argv)
    assert rc == review_scratch.OK, err
    assert "orphan_hours=0" in err
    assert (stale / "r01" / "old.txt").is_file()


def test_a_begin_with_an_underflowing_orphan_age_is_refused(tmp_path, capsys):
    rc, _out, err = _run_to_exit(
        capsys, "begin", "--root", str(tmp_path / "pact-review-3f2a9c1e"), "--session", "3f2a9c1e",
        "--label", "r01", "--min-free-gb", "0", "--orphan-hours", "1e-400",
    )
    assert rc == review_scratch.USAGE, err
    assert err.splitlines()[0] == (
        "review-scratch: error: argument --orphan-hours: orphan age must be 0 (disabled) or at least 24 hours: 1e-400"
    ), err
    assert not (tmp_path / "pact-review-3f2a9c1e").exists()


def test_begin_counts_a_cap_round_whose_removal_failed_in_kept(lane_root, capsys, monkeypatch):
    """A round the --keep cap chose whose removal failed is still in the root: it is
    reported in failed= (exit 4) and counted in kept=, like every listed round left."""
    real_remove = review_scratch.safe_remove_at
    stuck = lane_root / "r00"

    def failing(root_fd, label, path, *args, **kwargs):
        if label == "r00":
            return [review_scratch._Failure((path, "OSError: [Errno 5] Input/output error"))]
        return real_remove(root_fd, label, path, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "safe_remove_at", failing)
    rc, _out, err = _lane_begin(capsys, lane_root, label="r02", keep="2")
    assert rc == review_scratch.DELETE_FAILED, err
    assert stuck.is_dir()
    assert f"failed={_q(stuck)}" in err, err
    assert " kept=3 pruned=0 " in err, err


@pytest.mark.parametrize("race", [False, True], ids=["made-by-begin", "made-by-another-first"])
def test_begin_names_a_root_by_what_its_create_met(tmp_path, capsys, monkeypatch, race):
    """A root absent at begin's look but made by someone else before begin's mkdir is
    one begin found, so its failed open reads 'cannot open root'; one begin made
    itself reads 'cannot create root'. Exit 1 either way."""
    root = tmp_path / "pact-review-3f2a9c1e"
    real = os.path.realpath(tmp_path) + "/pact-review-3f2a9c1e"
    real_mkdir = review_scratch.os.mkdir

    def mkdir(path, *args, **kwargs):
        if os.fspath(path) == real and race:
            real_mkdir(path, *args, **kwargs)  # another session wins the race
            raise FileExistsError(errno.EEXIST, "File exists", path)
        return real_mkdir(path, *args, **kwargs)

    def denied(path, *args, **kwargs):
        raise PermissionError(errno.EACCES, "Permission denied", path)

    monkeypatch.setattr(review_scratch.os, "mkdir", mkdir)
    monkeypatch.setattr(review_scratch, "_fchmod_private_dir", denied)
    rc, out, err = _lane_begin(capsys, root)
    assert rc == review_scratch.USAGE, err
    assert out == ""
    verb = "open" if race else "create"
    assert f"review-scratch: error: cannot {verb} root {_q(real)}: [Errno 13] Permission denied" in err, err


def test_begin_counts_kept_rounds_through_the_root_it_holds(lane_root, capsys, monkeypatch):
    """kept= is judged through the root descriptor begin holds, not the root's path:
    a root renamed after begin's last at-path check still holds its rounds, so they
    are counted though the absolute paths now name nothing."""
    real_check, checks, moved = review_scratch.ensure_root_at_path, [], []

    def check_then_move(*args, **kwargs):
        real_check(*args, **kwargs)
        checks.append(kwargs.get("creating", False))
        if checks.count(True) == 2:  # the last check, just before the count
            lane_root.rename(lane_root.with_name(lane_root.name + "-moved"))
            moved.append(True)

    monkeypatch.setattr(review_scratch, "ensure_root_at_path", check_then_move)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x", keep="5")
    assert rc == review_scratch.OK, err
    assert moved == [True], "the rename never ran: the begin did not reach its last check of the root"
    # begin made nothing at the old path (kept= was counted through the root it
    # holds), and r00 stayed in the moved root.
    assert not os.path.lexists(lane_root), os.listdir(lane_root)
    assert (lane_root.with_name(lane_root.name + "-moved") / "r00").is_dir()
    lines = [line for line in err.splitlines() if line.startswith("review-scratch: begin r01 ")]
    assert len(lines) == 1, err
    assert " kept=2 pruned=0 " in lines[0], err
    assert _moved_since("begin", lane_root) in err.splitlines(), err


@pytest.mark.parametrize("deleting", [False, True], ids=["moved", "moved-and-being-deleted"])
@pytest.mark.parametrize("lane", [None, "sec-y"], ids=["new-round", "lane-in-a-round-that-was-there"])
def test_begin_refuses_a_root_moved_aside_after_its_last_step(lane_root, capsys, monkeypatch, lane, deleting):
    """A sweep that takes the root once begin has written its record, the last step, makes
    begin refuse as for a root moved while it created the round, also when that sweep has
    started on the round: no JSON, and what it made is gone from the root it holds. A round
    that was there stays whole, with its other lane."""
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.OK, err
    (lane_root / "r01" / "sec-x" / "notes").write_text("keep")
    label = "r02" if lane is None else "r01"
    aside = lane_root.with_name(f"{review_scratch.SWEEPING_PREFIX}3f2a9c1e-424242-0badc0de")
    before = {path.relative_to(lane_root) for path in lane_root.rglob("*")}
    real_write, moved = review_scratch.write_begin_record, []

    def write_then_move(*args, **kwargs):
        record = real_write(*args, **kwargs)
        lane_root.rename(aside)
        if deleting:
            (aside / label).chmod(0o1700)
        moved.append(True)
        return record

    monkeypatch.setattr(review_scratch, "write_begin_record", write_then_move)
    rc, out, err = _lane_begin(capsys, lane_root, lane, label=label, keep="5")
    assert moved == [True] and (rc, out) == (review_scratch.REFUSED, ""), err
    assert (
        f"review-scratch: refused: cannot create scratch directory {_q(lane_root / label)}: root moved while begin was "
        f"creating the round (most likely another session's sweep): {_q(lane_root)}; re-run begin; pruned=-"
    ) in err, err
    assert 'failed="' not in err and not os.path.lexists(lane_root), err
    assert {path.relative_to(aside) for path in aside.rglob("*")} == before, err
    assert (aside / "r01" / "sec-x" / "notes").read_text() == "keep"


@pytest.mark.parametrize("swept", [True, False], ids=["sweep-aside", "other-name"])
def test_an_exit_5_begin_names_what_it_made_in_a_root_moved_aside(tmp_path, capsys, monkeypatch, swept):
    """made= is judged through the root begin holds, not the absolute paths: a root a
    sweep moved aside before begin stopped on an unexpected error still holds the
    directories begin made, so its exit-5 report names them, after a warning naming
    where the root now is (found by the held root's identity among this session's
    asides; any other new name is unknown)."""
    root = tmp_path / "pact-review-3f2a9c1e"
    name = f"{review_scratch.SWEEPING_PREFIX}3f2a9c1e-{os.getpid()}-0badc0de" if swept else root.name + "-aside"
    aside = root.with_name(name)
    real_check = review_scratch.ensure_root_at_path

    def move_then_stop(*args, **kwargs):
        if kwargs.get("creating"):  # the check after the round and its tmp are made
            # Another aside of this session, first in name order, which the report must not name.
            (tmp_path / f"{review_scratch.SWEEPING_PREFIX}3f2a9c1e-1-00000000").mkdir(mode=0o700)
            root.rename(aside)  # a sweep moves the root aside
            raise RuntimeError("stopped")
        return real_check(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "ensure_root_at_path", move_then_stop)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", "3f2a9c1e", "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == review_scratch.INTERNAL_ERROR, err
    lines = err.splitlines()
    stops = [n for n, line in enumerate(lines) if "begin stopped before it finished" in line]
    assert len(stops) == 1, err
    assert lines[stops[0]].endswith(f"; made={_q(root / 'r01')}, {_q(root / 'r01' / 'tmp')}"), err
    assert lines[stops[0] - 1] == _moved_since("begin", root, aside if swept else None), err
    assert sum("root moved since begin opened it" in line for line in lines) == 1, err
    assert (aside / "r01" / "tmp").is_dir()


def test_an_exit_5_begin_never_names_a_directory_under_a_link_swapped_in(tmp_path, capsys, monkeypatch):
    """A link swapped in at the round's name before begin stopped on an unexpected
    error leads to another tmp, which begin never made: made= names neither the link nor
    the tmp under it, and no root-moved warning is given for a root that kept its name."""
    _skip_where_an_open_directory_must_stay()
    root = tmp_path / "pact-review-3f2a9c1e"
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "tmp").mkdir(parents=True)
    real_check = review_scratch.ensure_root_at_path

    def swap_then_stop(*args, **kwargs):
        if kwargs.get("creating"):
            os.rmdir(root / "r01" / "tmp")
            os.rmdir(root / "r01")
            (root / "r01").symlink_to(elsewhere)
            raise RuntimeError("stopped")
        return real_check(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "ensure_root_at_path", swap_then_stop)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", "3f2a9c1e", "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == review_scratch.INTERNAL_ERROR, err
    stops = [line for line in err.splitlines() if "begin stopped before it finished" in line]
    assert len(stops) == 1, err
    assert "made=" not in stops[0], err
    assert "root moved since begin opened it" not in err, err
    assert (elsewhere / "tmp").is_dir()


@needs_non_root
def test_present_at_judges_each_intermediate_without_following_a_link(tmp_path, monkeypatch):
    """present_at walks the directories above the last component from the root
    descriptor: a nested hit is present, a missing intermediate and a link swapped in
    at one are not, and a directory it cannot search (mode 000), as an intermediate or
    as the last one's parent, counts as present (fail closed). The second arm runs
    without O_PATH and with an open that refuses a link with ELOOP, as Darwin's does
    (Linux refuses it with ENOTDIR), so the link takes the ELOOP branch to the same
    answer. No descriptor stays open."""
    root = tmp_path / "root"
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "b" / "c").write_text("x")
    (root / "locked" / "inner").mkdir(parents=True)
    (root / "link").symlink_to(root / "a")
    real = os.path.realpath(root)
    cases = [
        (os.path.join(real, "a", "b", "c"), True),
        (os.path.join(real, "gone", "b", "c"), False),
        (os.path.join(real, "link", "b", "c"), False),
        (os.path.join(real, "locked", "inner", "f"), True),
        (os.path.join(real, "locked", "f"), True),
    ]
    real_open = os.open

    def darwin_open(path, flags, mode=0o777, *, dir_fd=None):
        if flags & os.O_NOFOLLOW and dir_fd is not None:
            try:
                os.readlink(path, dir_fd=dir_fd)
            except OSError:
                pass
            else:
                raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), path)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    os.chmod(root / "locked", 0)
    proc = "/proc/self/fd"
    try:
        for darwin in (False, True):
            if darwin:
                monkeypatch.delattr(os, "O_PATH", raising=False)
                monkeypatch.setattr(os, "open", darwin_open)
            root_fd = real_open(real, os.O_RDONLY | os.O_DIRECTORY)
            try:
                before = sorted(os.listdir(proc)) if os.path.isdir(proc) else None
                got = [review_scratch.present_at(root_fd, real, path) for path, _ in cases]
                after = sorted(os.listdir(proc)) if os.path.isdir(proc) else None
            finally:
                os.close(root_fd)
            assert got == [want for _, want in cases], (darwin, got)
            assert before == after, (darwin, before, after)
    finally:
        os.chmod(root / "locked", 0o700)


def test_an_exit_5_begin_warns_of_a_link_left_at_the_roots_name(tmp_path, capsys, monkeypatch):
    """A link at the root's name pointing at the root begin holds is not the root:
    begin judges the name without following it, so its exit-5 report warns that the
    root moved and names the aside it is in."""
    root = tmp_path / "pact-review-3f2a9c1e"
    aside = tmp_path / f"{review_scratch.SWEEPING_PREFIX}3f2a9c1e-{os.getpid()}-0badc0de"
    real_check = review_scratch.ensure_root_at_path

    def move_link_then_stop(*args, **kwargs):
        if kwargs.get("creating"):
            root.rename(aside)
            root.symlink_to(aside)
            raise RuntimeError("stopped")
        return real_check(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "ensure_root_at_path", move_link_then_stop)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", "3f2a9c1e", "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == review_scratch.INTERNAL_ERROR, err
    assert _moved_since("begin", root, aside, advised=True) in err.splitlines(), err


def test_prune_keep_0_keeps_the_marker_of_a_root_still_holding_a_round(tmp_path, capsys, monkeypatch):
    """A round whose failed leftover sits under a link swapped in above it drops out
    of failed= (that path is not in the root), yet the round stays in the root and the
    marker with it; the root is reported left, not removed, and a later sweep deletes it."""
    root, marker = make_review_root(tmp_path, "3f2a9c1e")
    x = root / "r01" / "a" / "x"
    x.mkdir(parents=True, mode=0o700)
    (x / "y").write_text("left")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "y").write_text("not in the root")  # so the path is there when the link is followed
    real_remove = review_scratch.safe_remove_at

    def fail_under_a_link(parent_fd, name, display_path, warnings, **kwargs):
        if name != "r01":
            return real_remove(parent_fd, name, display_path, warnings, **kwargs)
        if not x.is_symlink():
            x.rename(tmp_path / "x-moved")
            x.symlink_to(elsewhere)
        return [(os.path.join(display_path, "a", "x", "y"), "PermissionError: denied")]

    with monkeypatch.context() as patch:
        patch.setattr(review_scratch, "safe_remove_at", fail_under_a_link)
        rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0", "--session", "3f2a9c1e")
    assert marker.is_file(), err
    assert (root / "r01").is_dir()
    lines = [line for line in err.splitlines() if line.startswith("review-scratch: prune keep=")]
    assert len(lines) == 1 and " root=left" in lines[0], err
    assert _q(x / "y") not in err, err
    assert rc == review_scratch.DELETE_FAILED, err
    result, err = _sweep_long_after(capsys, monkeypatch, tmp_path)
    assert result["swept"] == [str(root)], err


@pytest.mark.parametrize("platform, libc_has_it", [
    ("sunos5", True), ("linux", False), ("darwin", False),
], ids=["other-platform", "linux-libc-without-renameat2", "darwin-libc-without-renameatx_np"])
def test_no_native_no_replace_rename_reports_false_for_the_fallback(monkeypatch, platform, libc_has_it):
    """Where no native no-replace rename exists (another platform, or a libc lacking
    renameat2 or renameatx_np), the lookup gives None and the rename reports False,
    the answer on which a caller takes its own fallback (no caller runs here);
    nothing is renamed."""
    class Libc:
        def __getattr__(self, name):
            if libc_has_it:
                return lambda *_a: 0
            raise AttributeError(name)

    monkeypatch.setattr(review_scratch.sys, "platform", platform)
    monkeypatch.setattr(ctypes, "CDLL", lambda *_a, **_k: Libc())
    assert review_scratch._native_noreplace() is None
    assert review_scratch._rename_noreplace_at("a", "b", -1) is False


@pytest.mark.parametrize("code, outcome", [
    (errno.ENOSYS, False), (errno.EINVAL, False), (errno.EOPNOTSUPP, False),
    (errno.EEXIST, FileExistsError), (errno.EACCES, PermissionError),
], ids=["enosys", "einval", "eopnotsupp", "eexist", "eacces"])
def test_an_unsupported_native_no_replace_rename_falls_back(monkeypatch, code, outcome):
    """A native call that fails because it or its flag is unsupported (ENOSYS, EINVAL,
    EOPNOTSUPP) reports False so the caller falls back; an existing target raises
    FileExistsError and any other errno raises the matching OSError."""
    def failing(*_args):
        ctypes.set_errno(code)
        return -1

    monkeypatch.setattr(review_scratch, "_noreplace_call", [(failing, 0)])
    if outcome is False:
        assert review_scratch._rename_noreplace_at("a", "b", -1) is False
    else:
        with pytest.raises(outcome):
            review_scratch._rename_noreplace_at("a", "b", -1)



@pytest.mark.parametrize("kind", ["file", "dir", "dir-000", "symlink"])
def test_an_entry_put_in_during_prune_keep_0_leaves_the_root_unmarked_for_the_sweep(
    tmp_path, capsys, monkeypatch, kind
):
    """An entry another writer puts into the root after prune --keep 0 listed it is
    not a name this tool makes, so it does not keep the session marker: the marker
    goes, the 'prune kept root' warning names the entry, and a later sweep from
    another session, past the orphan age, keeps the root as no-marker, so the entry
    survives."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = parent / "pact-review-3f2a9c1e"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", "3f2a9c1e", "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == review_scratch.OK, err
    notes = root / "notes"
    real_present = review_scratch.leftovers_still_present
    made = []

    def write_notes_then_check(*args, **kwargs):
        if not made:
            made.append(kind)
            if kind == "file":
                notes.write_text("hand-made")
            elif kind == "symlink":
                notes.symlink_to(tmp_path)
            else:
                (notes / "inner").mkdir(parents=True)
                if kind == "dir-000":
                    os.chmod(notes, 0)
        return real_present(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "leftovers_still_present", write_notes_then_check)
    try:
        rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
        assert made == [kind], err
        assert rc == review_scratch.OK, err
        assert not (root / review_scratch.SESSION_MARKER).exists(), err
        assert f"it holds entries that are not rounds or review-scratch files: {_q(notes)}" in err, err
        monkeypatch.setattr(review_scratch, "_now", lambda: time.time() + 1000 * HOUR)
        rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent), "--orphan-hours", "24")
        assert rc == review_scratch.OK, err
        assert json.loads(out)["swept"] == [], out
        assert _reasons(json.loads(out)).get(root.name) == review_scratch.NO_MARKER_REASON, out
        assert os.path.lexists(notes), err
    finally:
        if kind == "dir-000" and os.path.lexists(notes):
            os.chmod(notes, 0o700)


def test_prune_keep_0_keeps_the_marker_when_it_cannot_list_the_root_at_the_end(tmp_path, capsys, monkeypatch):
    """A root prune --keep 0 cannot list again once its rounds are gone keeps its
    session marker (fail closed): it cannot tell whether a round of its own is
    still there."""
    root, marker = make_review_root(tmp_path, "3f2a9c1e")
    (root / "r01").mkdir(mode=0o700)
    real_scandir = os.scandir
    calls = []

    def refuse_the_final_listing(path="."):
        if sys._getframe(1).f_code.co_name == "_left_unmarkable":
            calls.append(path)
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return real_scandir(path)

    monkeypatch.setattr(review_scratch.os, "scandir", refuse_the_final_listing)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert calls, err
    assert not (root / "r01").exists(), err
    assert marker.is_file(), err
    assert rc == review_scratch.DELETE_FAILED, err


@pytest.mark.parametrize("failing", ["stat", "rmdir"])
def test_prune_keep_0_keeps_the_marker_when_it_cannot_judge_a_late_cache_directory(
    tmp_path, capsys, monkeypatch, failing
):
    """A directory put at the sweep cache's name after prune --keep 0 removed the
    root's children, whose lstat or rmdir then fails (EACCES), may be this tool's
    as far as prune can tell: the session marker stays and the root is left."""
    root, marker = make_review_root(tmp_path, "3f2a9c1e")
    (root / "r01").mkdir(mode=0o700)
    late = root / review_scratch.SWEEP_CACHE
    real_present, real_call = review_scratch.leftovers_still_present, getattr(os, failing)
    refused = []

    def put_in_then_check(*args, **kwargs):
        late.mkdir(mode=0o700, exist_ok=True)
        return real_present(*args, **kwargs)

    def refusing(path, *args, **kwargs):
        if path == late.name and kwargs.get("dir_fd") is not None and late.is_dir():
            refused.append(path)
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
        return real_call(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "leftovers_still_present", put_in_then_check)
    monkeypatch.setattr(review_scratch.os, failing, refusing)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert refused, err
    assert marker.is_file() and late.is_dir(), err
    assert rc == review_scratch.DELETE_FAILED and " root=left" in err, err


def _fd_listing():
    return sorted(os.listdir("/proc/self/fd"))


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs /proc/self/fd to list open descriptors")
@pytest.mark.parametrize(
    "pending",
    ["refusal", "below-threshold", "unmeasurable", "unmeasurable-after-its-prune", None],
    ids=["refusal-in-flight", "exit-3-below-threshold", "exit-3-unmeasurable",
         "exit-3-unmeasurable-after-its-prune", "no-error-in-flight"],
)
@pytest.mark.parametrize("failing", ["moved-root-check", "root-close"])
def test_a_begin_cleanup_failure_never_replaces_the_error_in_flight(tmp_path, capsys, monkeypatch, pending, failing):
    """Every cleanup step in begin's finally runs whatever the others do. A step that
    fails while an outcome is already pending (a refusal leaving, exit 2, or an exit-3
    refusal already printed and returned) is printed as its own warning line and that
    outcome keeps its exit and message; with nothing pending, a failed look at what begin made
    is the error (exit 5), while a failed close is a warning and begin keeps its exit 0 and
    its JSON. No descriptor stays open."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    if pending == "refusal":

        def refuse(*_args):
            raise review_scratch.Refusal("refused-first")

        monkeypatch.setattr(review_scratch, "refresh_session_marker_at", refuse)
    elif pending is not None:
        # Each exit-3 return in begin: measured low twice, unmeasurable at once, or
        # measured low and then unmeasurable after its extra prune.
        readings = {"below-threshold": [0, 0], "unmeasurable": [], "unmeasurable-after-its-prune": [0]}[pending]

        def measure(_path):
            if not readings:
                raise OSError(errno.EIO, os.strerror(errno.EIO))
            return readings.pop(0)

        monkeypatch.setattr(review_scratch, "measure_free", measure)
    if failing == "moved-root-check":
        what = "judge what it made and whether its root moved"
        boom = RuntimeError("second")

        def broken(*_args):
            raise boom

        monkeypatch.setattr(review_scratch, "root_moved_line", broken)
    else:
        what = f"close {_q(os.path.realpath(root))}"
        boom = OSError(errno.EIO, os.strerror(errno.EIO))
        real_close = os.close

        def close_then_fail(fd):
            target = os.readlink(f"/proc/self/fd/{fd}")
            real_close(fd)
            if target == os.path.realpath(root):
                raise boom  # begin closes the root's descriptor only in its cleanup

        monkeypatch.setattr(review_scratch.os, "close", close_then_fail)
    before = _fd_listing()
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", "3f2a9c1e", "--label", "r01",
        "--min-free-gb", "1" if pending not in (None, "refusal") else "0", "--orphan-hours", "0",
    )
    after = _fd_listing()
    assert before == after, (before, after)
    usable = pending is None and failing == "root-close"
    assert bool(out) is usable, out
    error = _q(f"{type(boom).__name__}: {review_scratch._error_text(boom)}")
    lines = err.splitlines()
    warning = f"review-scratch: warning: begin could not {what}: {error}"
    if pending == "refusal":
        assert rc == review_scratch.REFUSED, err
        assert lines[-1] == "review-scratch: refused: refused-first", err
        assert warning in lines[:-1], err
    elif pending is not None:
        assert rc == review_scratch.BELOW_THRESHOLD, err
        refusal = (
            "review-scratch: refused: 0.0 GiB free at " if pending == "below-threshold"
            else "review-scratch: refused: cannot measure free space at "
        )
        assert lines[0].startswith(refusal), err
        assert lines.count(warning) == 1, err
        assert "unexpected error" not in err, err
    elif usable:
        assert rc == review_scratch.OK and json.loads(out)["round_dir"] == str(root / "r01"), err
        assert lines.count(warning) == 1 and "unexpected error" not in err, err
    else:
        assert rc == review_scratch.INTERNAL_ERROR, err
        assert lines[-1] == f"review-scratch: error: begin stopped on an unexpected error: {error}", err
        assert "begin could not" not in err, err


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs /proc/self/fd to list open descriptors")
def test_a_failed_identity_check_closes_the_directory_it_opened(tmp_path, monkeypatch):
    """When the fstat that checks an opened directory against the identity its
    caller saw fails, the descriptor is closed before the error propagates."""
    target = tmp_path / "root"
    target.mkdir(mode=0o700)
    st = os.stat(target)

    real_fstat = os.fstat

    def failing_fstat(fd):
        # review_scratch.os is the os module itself: fail only the helper's own call.
        if sys._getframe(1).f_code.co_name != "_fchmod_private_dir":
            return real_fstat(fd)
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr(review_scratch.os, "fstat", failing_fstat)
    before = _fd_listing()
    with pytest.raises(OSError):
        review_scratch._fchmod_private_dir(str(target), expect=(st.st_dev, st.st_ino))
    assert _fd_listing() == before


def test_begin_prints_its_rename_back_warning_when_it_then_refuses(tmp_path, capsys, clock):
    """A begin that renames this session's idle aside back to the root's name and
    then refuses (here its round holds tmp as a plain file) still prints the
    renamed-back warning before the refusal, so the move is never silent."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = parent / "pact-review-3f2a9c1e"
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}3f2a9c1e-{os.getpid()}-0badc0de"
    (aside / "r01").mkdir(parents=True, mode=0o700)
    os.chmod(aside, 0o700)
    (aside / review_scratch.SESSION_MARKER).write_text("3f2a9c1e\n", encoding="utf-8")
    (aside / "r01" / "tmp").write_text("not a directory")
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", "3f2a9c1e", "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == review_scratch.REFUSED, err
    assert out == "", out
    assert root.is_dir() and not aside.exists(), err
    lines = err.splitlines()
    assert lines[-1].startswith("review-scratch: refused: "), err
    assert (
        f"review-scratch: warning: begin renamed {_q(aside)}, an earlier root of this session that a sweep "
        f"moved aside, back to {_q(root)}"
    ) in lines[:-1], err


def _place(path, kind, outside):
    """Make kind at path: a file, a symlink to the directory outside or to nothing, or
    an empty or non-empty directory."""
    if kind == "file":
        path.write_text("hand-made")
    elif kind == "symlink":
        path.symlink_to(outside)
    elif kind == "dangling-symlink":
        path.symlink_to(outside / "nothing")
    else:
        path.mkdir(mode=0o700)
        if kind == "full-dir":
            (path / "inner.txt").write_text("hand-made")


def _prune_keep_0_with(tmp_path, capsys, monkeypatch, name, kind, late):
    """begin r01, then prune --keep 0 with kind at name in the root, made before
    the prune (judged by the children pass) or at its first leftovers check
    (judged by _left_unmarkable). The prune fails
    (exit 4) only where it leaves the root with its marker: a late entry of the tool's
    own, which its rmdir finds. Returns (root, entry, outside, err)."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700, parents=True)
    root = parent / "pact-review-3f2a9c1e"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", "3f2a9c1e", "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == review_scratch.OK, err
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("not the tool's")
    entry = root / name
    made = []
    with monkeypatch.context() as patch:
        if late:
            real_present = review_scratch.leftovers_still_present

            def place_then_check(*args, **kwargs):
                if not made:
                    made.append(name)
                    _place(entry, kind, outside)
                return real_present(*args, **kwargs)

            patch.setattr(review_scratch, "leftovers_still_present", place_then_check)
        else:
            _place(entry, kind, outside)
            made.append(name)
        rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    left = (root / review_scratch.SESSION_MARKER).exists()
    assert made == [name] and rc == (review_scratch.DELETE_FAILED if left else review_scratch.OK), err
    return root, entry, outside, err


def _judged_foreign(err, entry):
    """Whether prune's 'prune kept root' warning names entry as hand-made."""
    line = next((item for item in err.splitlines() if "not rounds or review-scratch files" in item), "")
    return _q(entry) in line


_LATE_NAMES = ["r99", review_scratch.SWEEP_CACHE, review_scratch.SWEEP_CACHE + ".4242.tmp", "notes"]
_LATE_KINDS = ["file", "symlink", "empty-dir", "full-dir"]


@pytest.mark.parametrize("kind", _LATE_KINDS)
@pytest.mark.parametrize("name", _LATE_NAMES)
def test_a_late_entry_is_judged_as_the_children_pass_judges_it(tmp_path, capsys, monkeypatch, name, kind):
    """prune --keep 0 judges an entry put in after its listing as its children pass
    judges the same name and type found by the listing: hand-made (named in the
    'prune kept root' warning) only for a name this tool does not make or a
    non-empty directory at the marker or cache names. A late hand-made entry takes
    the session marker with it."""
    _root, entry, _outside, before = _prune_keep_0_with(tmp_path / "before", capsys, monkeypatch, name, kind, False)
    late_root, late_entry, _outside, after = _prune_keep_0_with(tmp_path / "late", capsys, monkeypatch, name, kind, True)
    expected = name == "notes" or (kind == "full-dir" and review_scratch._is_marker_or_cache(name))
    assert _judged_foreign(before, entry) is expected, before
    assert _judged_foreign(after, late_entry) is expected, after
    if expected:
        assert not (late_root / review_scratch.SESSION_MARKER).exists(), after


def _sweep_long_after(capsys, monkeypatch, parent):
    monkeypatch.setattr(review_scratch, "_now", lambda: time.time() + 1000 * HOUR)
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent), "--orphan-hours", "24")
    assert rc == review_scratch.OK, err
    return json.loads(out), err


@pytest.mark.parametrize("name", [review_scratch.SWEEP_CACHE, review_scratch.SWEEP_CACHE + ".4242.tmp"])
def test_a_late_full_directory_at_a_cache_name_leaves_the_root_unmarked_for_the_sweep(
    tmp_path, capsys, monkeypatch, name
):
    """A non-empty directory put in at a sweep-cache name after prune --keep 0
    listed the root is hand-made, as the children pass judges it: the marker
    goes, the warning names it, and a later sweep keeps the root with it."""
    root, entry, _outside, err = _prune_keep_0_with(tmp_path, capsys, monkeypatch, name, "full-dir", True)
    assert not (root / review_scratch.SESSION_MARKER).exists(), err
    assert _judged_foreign(err, entry), err
    result, err = _sweep_long_after(capsys, monkeypatch, root.parent)
    assert result["swept"] == [], err
    assert _reasons(result).get(root.name) == review_scratch.NO_MARKER_REASON, result
    assert (entry / "inner.txt").read_text() == "hand-made"


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        (name, kind) for name in ("r99", review_scratch.SWEEP_CACHE)
        for kind in ("file", "symlink", "dangling-symlink")
    ],
)
def test_a_late_entry_of_a_tool_name_keeps_the_marker_and_never_reaches_a_link_target(
    tmp_path, capsys, monkeypatch, name, kind
):
    """A file or symlink put in at a round or sweep-cache name after prune --keep 0
    listed the root is the tool's own, as the children pass judges it (it
    unlinks such an entry): the marker stays, and a later sweep removes the root
    with the entry, never what a link points to."""
    root, entry, outside, err = _prune_keep_0_with(tmp_path, capsys, monkeypatch, name, kind, True)
    assert (root / review_scratch.SESSION_MARKER).is_file(), err
    assert not _judged_foreign(err, entry), err
    assert "a round made after prune" not in err, err  # only a directory gets the late-round warning
    result, err = _sweep_long_after(capsys, monkeypatch, root.parent)
    assert result["swept"] == [str(root)], err
    assert [name for name in os.listdir(root.parent) if "3f2a9c1e" in name] == [], err  # nor left in an aside
    assert (outside / "keep.txt").read_text() == "not the tool's"


@pytest.mark.parametrize("mode", [0o750, 0o705, 0o710, 0o740, 0o704], ids=["0750", "0705", "0710", "0740", "0704"])
def test_a_root_prune_calls_shared_is_kept_by_the_sweep(tmp_path, capsys, monkeypatch, mode):
    """A root with any group or other bit is shared to prune, which keeps its marker
    and a round-named file it will not unlink there; a later sweep keeps that root
    with a reason, so the file survives both."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = parent / "pact-review-3f2a9c1e"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", "3f2a9c1e", "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == review_scratch.OK, err
    os.chmod(root, mode)
    (root / "r99").write_text("hand-made")
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == review_scratch.OK and (root / review_scratch.SESSION_MARKER).is_file(), err
    result, err = _sweep_long_after(capsys, monkeypatch, parent)
    assert result["swept"] == [], err
    assert {"path": str(root), "reason": "group/other-accessible"} in result["skipped"], result
    assert f"sweep kept {_q(root)} without judging it: group/other-accessible" in err, err
    assert (root / "r99").read_text() == "hand-made"


def test_a_shared_root_prune_leaves_is_kept_only_until_a_begin_makes_it_private(tmp_path, capsys, monkeypatch):
    """prune's line on such a root names that limit: after the session's next begin a sweep
    past the age deletes the root with its hand-made files."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root, _marker = make_review_root(parent, "3f2a9c1e")
    (root / "notes").write_text("hand-made")
    os.chmod(root, 0o750)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "0")
    assert rc == review_scratch.OK and _root_lines(err) == [_unjudged_line(root)], err
    rc, _out, err = run(capsys, "begin", *_ARGS, str(root), "--label", "r01", "--min-free-gb", "0", "--orphan-hours", "0")
    assert rc == review_scratch.OK and (root / "notes").is_file(), err
    result, err = _sweep_long_after(capsys, monkeypatch, parent)
    assert result["swept"] == [str(root)] and not root.exists(), err


def test_prune_names_an_entry_put_in_just_before_it_removes_the_root(tmp_path, capsys, monkeypatch):
    """An entry put into the root after prune --keep 0's last listing and before
    its removal of the root is named in the 'prune kept root' warning, beside
    the root's failure in failed=."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    (root / "r01").mkdir(mode=0o700)
    late = root / "late notes"
    real_rmdir_root = review_scratch.rmdir_root

    def put_in_then_rmdir(*args):
        late.write_text("hand-made")
        return real_rmdir_root(*args)

    monkeypatch.setattr(review_scratch, "rmdir_root", put_in_then_rmdir)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == review_scratch.DELETE_FAILED, err
    assert f"failed={_q(root)}" in err, err
    assert _judged_foreign(err, late), err
    assert late.read_text() == "hand-made"


def _late_round_line(path):
    return (
        f"review-scratch: warning: prune kept {_q(path)}: a round made after prune listed the root, so the root is "
        "kept"
    )


@pytest.mark.parametrize(
    ("window", "name", "code"),
    [
        ("prune_root_children", "r99", review_scratch.OK),
        ("leftovers_still_present", "r99", review_scratch.DELETE_FAILED),
        ("rmdir_root", "r99", review_scratch.DELETE_FAILED),
        ("rmdir_root", "r01", review_scratch.DELETE_FAILED),
    ],
    ids=["before-the-children-pass", "after-its-listing", "before-the-root-goes", "a-pruned-name-made-again"],
)
def test_prune_names_a_late_round_directory_once(
    tmp_path, capsys, monkeypatch, window, name, code
):
    """A round-named directory put into the root at any point after prune --keep 0
    listed it is named in one warning. The exit code is as without that warning,
    and the round and the root stay. A pruned name made again is late even when it
    has the pruned round's identity."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    (root / "r01").mkdir(mode=0o700)
    late = root / name
    listings = []
    real_children = review_scratch.prune_root_children
    real_window = getattr(review_scratch, window)

    def children(*args, **kwargs):
        listings.append(kwargs["listed"])
        return real_children(*args, **kwargs)

    def put_in_then(*args, **kwargs):
        if not late.exists():
            late.mkdir(mode=0o700)
            (late / "notes").write_text("hand-made")
            if name == "r01":
                listings[0][name] = review_scratch._listed_identity(os.lstat(late))  # a reused inode
        return (children if window == "prune_root_children" else real_window)(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "prune_root_children", children)
    monkeypatch.setattr(review_scratch, window, put_in_then)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == code, err
    assert " root=left" in err, err
    assert err.splitlines().count(_late_round_line(late)) == 1, err
    assert err.count(_q(late)) == 1, err
    assert (late / "notes").read_text() == "hand-made"


def test_prune_names_a_listed_round_replaced_after_its_failed_removal_as_late(tmp_path, capsys, monkeypatch):
    """A listed round whose removal failed and whose name then holds another
    directory is a late round, named once."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    (root / "r01").mkdir(mode=0o700)
    monkeypatch.setattr(
        review_scratch, "safe_remove_at",
        lambda _fd, _name, path, *_args, **_kwargs: [(os.path.join(path, "gone"), "OSError: [Errno 5] EIO")],
    )
    real_left = review_scratch.leftovers_still_present

    def replaced_then_left(*args, **kwargs):
        if not (tmp_path / "old").exists():
            os.rename(root / "r01", tmp_path / "old")
            (root / "r01").mkdir(mode=0o700)
        return real_left(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "leftovers_still_present", replaced_then_left)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == review_scratch.DELETE_FAILED, err
    assert err.splitlines().count(_late_round_line(root / "r01")) == 1, err


def test_prune_gives_a_late_round_it_skipped_as_unsafe_no_second_warning(tmp_path, capsys, monkeypatch):
    """A late round the children pass already named in a 'skipped' warning gets no
    late-round warning."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    late = root / "r99"
    real_children, real_reason = review_scratch.prune_root_children, review_scratch.dir_unsafe_reason

    def children(*args, **kwargs):
        late.mkdir(mode=0o700)
        return real_children(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "prune_root_children", children)
    monkeypatch.setattr(
        review_scratch, "dir_unsafe_reason",
        lambda path, **kwargs: "unsafe here" if path == str(late) else real_reason(path, **kwargs),
    )
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == review_scratch.OK, err
    assert f"review-scratch: warning: skipped {_q(late)}: unsafe here" in err.splitlines(), err
    assert err.count(_q(late)) == 1, err


def test_a_left_root_whose_name_cannot_be_read_counts_as_still_there(tmp_path, monkeypatch):
    """An lstat error other than a missing name does not say the root moved: prune
    then says that its look was incomplete instead of nothing."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    root_st = os.lstat(root)

    def denied(*_args, **_kwargs):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))

    monkeypatch.setattr(review_scratch.os, "lstat", denied)
    monkeypatch.setattr(review_scratch.os, "open", denied)
    assert review_scratch.look_at_left_root(str(root), root_st) == ("here", None)


def test_the_look_at_a_left_root_skips_an_entry_gone_since_it_was_listed(tmp_path, monkeypatch):
    """An entry removed between the listing and its stat is left out; the others stay."""
    root, marker = make_review_root(tmp_path, "3f2a9c1e")
    (root / "gone.txt").write_text("x")
    real_scandir = os.scandir

    @contextlib.contextmanager
    def listed_then_removed(fd):
        with real_scandir(fd) as entries:
            found = list(entries)
        (root / "gone.txt").unlink()
        yield iter(found)

    monkeypatch.setattr(review_scratch.os, "scandir", listed_then_removed)
    place, entries = review_scratch.look_at_left_root(str(root), os.lstat(root))
    assert place == "here" and entries is not None
    assert [name for name, _ in entries] == [marker.name]


def test_the_look_at_a_left_root_does_not_follow_a_link_put_at_its_name(tmp_path, monkeypatch):
    """A root moved away and linked to from its old name reads as replaced: the link
    is not the root."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    root_st, real_open = os.lstat(root), os.open

    def linked_then_open(path, *args, **kwargs):
        if path == str(root):
            os.rename(root, tmp_path / "elsewhere")
            root.symlink_to(tmp_path / "elsewhere")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "open", linked_then_open)
    assert review_scratch.look_at_left_root(str(root), root_st) == ("replaced", None)


def test_prune_names_a_round_failed_inside_once_when_it_is_made_again_before_the_look(tmp_path, capsys, monkeypatch):
    """A path under a listed round is in failed=, so that round's name, holding
    another directory by the time prune looks at the root, gets no second line."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    stuck = root / "r01" / "stuck"
    stuck.mkdir(mode=0o700, parents=True)
    monkeypatch.setattr(
        review_scratch, "safe_remove_at",
        lambda _fd, _name, path, *_args, **_kwargs: [(os.path.join(path, "stuck"), "OSError: [Errno 5] EIO")],
    )
    real_look = review_scratch.look_at_left_root

    def made_again_then_look(*args):
        os.rename(root / "r01", tmp_path / "old")
        stuck.mkdir(mode=0o700, parents=True)
        return real_look(*args)

    monkeypatch.setattr(review_scratch, "look_at_left_root", made_again_then_look)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == review_scratch.DELETE_FAILED, err
    assert f"failed={_q(stuck)}" in err, err
    assert "a round made after prune" not in err, err


def test_prune_gives_a_listed_round_it_failed_to_remove_no_late_round_warning(tmp_path, capsys, monkeypatch):
    """A listed round still there because its own removal failed, on a path that is
    gone by the end and so is not in failed=, is not called a late round."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    (root / "r01").mkdir(mode=0o700)
    monkeypatch.setattr(
        review_scratch, "safe_remove_at",
        lambda _fd, _name, path, *_args, **_kwargs: [(os.path.join(path, "gone"), "OSError: [Errno 5] EIO")],
    )
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == review_scratch.DELETE_FAILED, err
    assert (root / "r01").is_dir() and f"failed={_q(root)}" in err, err
    assert "a round made after prune" not in err, err


def test_a_failed_late_round_is_named_only_in_failed(tmp_path, capsys, monkeypatch):
    """A round named in failed= gets no late-round warning, even when its name holds
    a directory other than the one listed."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    (root / "r01").mkdir(mode=0o700)

    def swap_then_fail(_fd, _name, path, *_args, **_kwargs):
        if not (tmp_path / "listed").exists():
            os.rename(path, tmp_path / "listed")
            os.mkdir(path, 0o700)
        return [(path, review_scratch.IDENTITY_CHANGED)]

    monkeypatch.setattr(review_scratch, "safe_remove_at", swap_then_fail)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == review_scratch.DELETE_FAILED, err
    assert f"failed={_q(root / 'r01')}" in err, err
    assert "a round made after prune" not in err, err


def _can_remove_line(root):
    return (
        f"review-scratch: warning: a later sweep can remove root {_q(root)} with everything in it once it is idle "
        "past the orphan age, so move what you want to keep to a place outside it"
    )


def _incomplete_line(root):
    return (
        f"review-scratch: warning: prune could not read everything in root {_q(root)}, so its look was incomplete: "
        "a later sweep may remove that root with everything in it once it is idle past the orphan age, so move what "
        "you want to keep to a place outside it first"
    )


def _keeps_line(root):
    return (
        f"review-scratch: warning: root {_q(root)} has no session marker, so a later sweep keeps it until this "
        "session marks it again (begin, end and a prune with --keep above 0 re-create the marker); remove it by hand "
        "once what it holds is no longer needed"
    )


def _unjudged_line(root, reason="group/other-accessible, until a begin of this session makes it private"):
    return (
        f"review-scratch: warning: a later sweep keeps root {_q(root)} without judging it: {reason}; remove it by "
        "hand once what it holds is no longer needed"
    )


def _root_lines(err):
    """The lines that say what a later sweep does to the root."""
    return [line for line in err.splitlines() if re.search("a later sweep (can|may|keeps) ", line)]


_UNREAD_MOUNT = "cannot check its mount: Permission denied"


class _LeftRoot:
    """A root holding round r01, and hooks that put a prune --keep 0 into one final state."""

    def __init__(self, tmp_path, monkeypatch, tag="3f2a9c1e"):
        self.parent = tmp_path / "parent"
        self.parent.mkdir(mode=0o700)
        self.root, self.marker = make_review_root(self.parent, tag)
        self.aside = self.parent / f"{review_scratch.SWEEPING_PREFIX}3f2a9c1e-424242-0badc0de"
        self.outside = tmp_path / "outside"
        self.outside.mkdir()
        (self.root / "r01").mkdir(mode=0o700)
        self.patch = monkeypatch
        self.lasts = lambda _patch: None  # what a later sweep finds as prune found it, though not on disk

    def notes(self, name="notes"):
        (self.root / name).write_text("hand-made")

    def full_dir(self, name):
        (self.root / name).mkdir(mode=0o700)
        (self.root / name / "notes").write_text("hand-made")

    def at(self, function, before=None, after=None):
        """Run before or after around the first call of a review_scratch function."""
        real, ran = getattr(review_scratch, function), []

        def hooked(*args, **kwargs):
            first = not ran
            ran.append(function)
            if first and before is not None:
                before()
            result = real(*args, **kwargs)
            if first and after is not None:
                after()
            return result

        self.patch.setattr(review_scratch, function, hooked)

    def changed_round(self):
        """r01 changes once prune listed it, so prune keeps it."""
        self.at("scan_rounds", after=lambda: self.patch.setattr(
            review_scratch, "_pin_round", lambda *_args: (None, None, None)))

    def no_marker_and_no_write(self):
        self.marker.unlink()
        real_write = os.write

        def failing_write(fd, data):
            if data == b"3f2a9c1e\n":
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            return real_write(fd, data)

        self.patch.setattr(review_scratch.os, "write", failing_write)

    def unlistable(self):
        """Opening the root by its name fails from now on."""
        real_open = os.open

        def failing_open(path, *args, **kwargs):
            if os.path.basename(os.fspath(path)) == self.root.name:
                raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
            return real_open(path, *args, **kwargs)

        self.patch.setattr(review_scratch.os, "open", failing_open)

    def replace(self):
        os.rename(self.root, self.aside)
        self.root.mkdir(mode=0o700)
        self.notes("another root's")


def _raise():
    raise RuntimeError("stopped here")


def _state_notes_only(left):
    left.notes()


def _state_unwritable_marker_notes_only(left):
    left.no_marker_and_no_write()
    left.notes()


def _state_late_round_file(left):
    left.at("rmdir_root", before=lambda: left.notes("r99"))


def _state_late_round_link(left):
    left.at("rmdir_root", before=lambda: (left.root / "r99").symlink_to(left.outside))


def _state_late_cache_directory(left):
    left.at("rmdir_root", before=lambda: left.full_dir(review_scratch.SWEEP_CACHE))


def _state_late_round(left):
    left.at("rmdir_root", before=lambda: left.full_dir("r99"))


def _state_late_round_after_the_marker_went(left):
    left.notes()
    left.at("_name_taken_at", before=lambda: left.full_dir("r99"))


def _state_late_round_among_many(left):
    def fill():
        for index in range(70):
            left.notes(f"n{index:03d}")
        left.full_dir("r99")

    left.at("rmdir_root", before=fill)


def _state_seventy_late_rounds(left):
    def fill():
        for index in range(10, 80):
            left.full_dir(f"r{index}")

    left.at("rmdir_root", before=fill)


def _state_changed_round_and_late_notes(left):
    left.changed_round()
    left.at("leftovers_still_present", before=left.notes)


def _state_failed_round_and_late_notes(left):
    left.patch.setattr(
        review_scratch, "safe_remove_at", lambda _fd, _name, path, *_args, **_kwargs: [(path, "OSError: [Errno 5] EIO")]
    )
    left.at("leftovers_still_present", before=left.notes)


def _state_late_round_and_late_notes(left):
    left.at("prune_root_children", before=lambda: left.full_dir("r99"))
    left.at("leftovers_still_present", before=left.notes)


def _state_unwritable_marker_and_changed_round(left):
    left.no_marker_and_no_write()
    left.notes()
    left.changed_round()


def _state_marker_made_again(left):
    left.notes()
    left.at("_name_taken_at", before=lambda: left.marker.write_text("3f2a9c1e\n"))


def _state_empty(left):
    left.patch.setattr(
        review_scratch, "rmdir_root", lambda root_real, *_args: ([(root_real, "PermissionError: [Errno 13] x")], False)
    )


def _state_unlistable_round(left):
    left.at("rmdir_root", before=lambda: left.full_dir("r99"), after=left.unlistable)


def _state_unlistable_notes(left):
    left.at("rmdir_root", before=left.notes, after=left.unlistable)


def _state_late_entry_that_cannot_be_inspected(left, unreadable="z-note", make=None):
    real = os.scandir

    class Unreadable:
        name = unreadable

        def stat(self, **_kwargs):
            raise OSError(errno.EIO, os.strerror(errno.EIO))

    def scandir(path):
        with real(path) as found:
            entries = sorted(found, key=lambda entry: entry.name)
        return contextlib.nullcontext([Unreadable() if entry.name == unreadable else entry for entry in entries])

    def late():
        left.notes("a-note")
        (make or left.notes)(unreadable)

    left.at("rmdir_root", before=late)
    left.at("look_at_left_root", before=lambda: left.patch.setattr(review_scratch.os, "scandir", scandir))


def _state_late_round_that_cannot_be_inspected(left):
    _state_late_entry_that_cannot_be_inspected(left, "r99", left.full_dir)


def _state_late_marker_that_cannot_be_inspected(left):
    _state_late_entry_that_cannot_be_inspected(
        left, review_scratch.SESSION_MARKER, lambda _name: left.marker.write_text("3f2a9c1e\n")
    )


def _state_unlistable_once_opened(left):
    def denied(*_args, **_kwargs):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))

    left.notes()
    left.at("look_at_left_root", before=lambda: left.patch.setattr(review_scratch.os, "scandir", denied))


def _state_shared(left):
    os.chmod(left.root, 0o750)
    left.notes("r99")


def _state_shared_notes_only(left):
    os.chmod(left.root, 0o750)
    left.notes()


def _mounted(left):
    left.lasts = lambda patch: _mount_apart(patch, left.root)
    left.lasts(left.patch)


def _state_mounted(left):
    _mounted(left)
    real = os.rmdir

    def rmdir(name, *args, **kwargs):
        if name == left.root.name:
            raise OSError(errno.EBUSY, os.strerror(errno.EBUSY), name)
        return real(name, *args, **kwargs)

    left.patch.setattr(review_scratch.os, "rmdir", rmdir)


def _state_mounted_notes_only(left):
    _mounted(left)
    left.notes()


def _state_unread_mount_id_for_good(left):
    def mount_id(_fd):
        raise OSError(errno.EACCES, _UNREAD_MOUNT)

    left.lasts = lambda patch: patch.setattr(review_scratch, "_mount_id", mount_id)
    left.lasts(left.patch)


def _state_unread_mount_id_in_passing(left):
    def mount_id(_fd):
        raise OSError(errno.EMFILE, _UNREAD_MOUNT)

    left.patch.setattr(review_scratch, "_mount_id", mount_id)


def _state_shared_exit_5(left):
    os.chmod(left.root, 0o750)
    left.at("prune_root_children", before=_raise)


def _state_moved_aside(left):
    left.notes()
    left.at("leftovers_still_present", before=lambda: os.rename(left.root, left.aside))


def _state_moved_aside_after_the_removal_failed(left):
    left.at("rmdir_root", before=left.notes, after=lambda: os.rename(left.root, left.aside))


def _state_moved_aside_with_a_late_entry(left):
    def late_then_moved():
        left.notes()
        os.rename(left.root, left.aside)

    left.at("rmdir_root", before=late_then_moved)


def _state_replaced(left):
    left.notes()
    left.at("leftovers_still_present", before=left.replace)


def _state_replaced_before_the_removal(left):
    left.at("rmdir_root", before=left.replace)


def _state_replaced_after_the_removal_failed(left):
    left.at("rmdir_root", before=left.notes, after=left.replace)


def _state_exit_5(left):
    left.notes()
    left.full_dir("r99")
    left.at("prune_root_children", before=_raise)


def _state_exit_5_in_the_first_check(left):
    left.at("check_dir_safety_fd", before=_raise)


def _state_exit_5_after_the_look(left):
    left.notes()
    left.at("format_failures", before=_raise)


def _state_exit_5_once_the_root_is_gone(left):
    real = os.close

    def close(fd):  # of the parent, just after the rmdir
        real(fd)
        if not left.root.exists():
            left.patch.setattr(review_scratch.os, "close", real)
            _raise()

    left.at("rmdir_root", before=lambda: left.patch.setattr(review_scratch.os, "close", close))


def _state_exit_5_after_the_removal_failed(left):
    real = os.rmdir

    def rmdir(name, *args, **kwargs):
        if name == left.root.name:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), name)
        return real(name, *args, **kwargs)

    left.patch.setattr(review_scratch.os, "rmdir", rmdir)
    left.at("look_at_left_root", before=_raise)  # by then prune has closed the root


def _state_exit_5_after_the_marker_went(left):
    left.notes()
    left.at("_drop_recreated_warning", before=_raise)


def _state_exit_5_after_the_marker_went_and_the_look_fails(left):
    _state_exit_5_after_the_marker_went(left)
    left.patch.setattr(review_scratch, "look_at_left_root", lambda *_args: _raise())


def _state_exit_5_once_the_root_is_gone_and_the_look_fails(left):
    _state_exit_5_once_the_root_is_gone(left)
    left.patch.setattr(review_scratch, "look_at_left_root", lambda *_args: _raise())


_LEFT_STATES = [
    # state, exit code, what the root line says, whether a later sweep removes the root, hand-made names, late rounds
    (_state_notes_only, 0, "keeps", False, ["notes"], []),
    (_state_unwritable_marker_notes_only, 0, "keeps", False, ["notes"], []),
    (_state_late_round_file, 4, "keeps", False, [], []),
    (_state_late_round_link, 4, "keeps", False, [], []),
    (_state_late_cache_directory, 4, "keeps", False, [review_scratch.SWEEP_CACHE], []),
    (_state_late_round, 4, "can", True, [], ["r99"]),
    (_state_late_round_after_the_marker_went, 0, "can", True, ["notes"], ["r99"]),
    (_state_late_round_among_many, 4, "can", True, [f"n{index:03d}" for index in range(70)], ["r99"]),
    (_state_seventy_late_rounds, 4, "can", True, [], [f"r{index}" for index in range(10, 80)]),
    (_state_changed_round_and_late_notes, 0, "can", True, ["notes"], []),
    (_state_failed_round_and_late_notes, 4, "can", True, ["notes"], []),
    (_state_late_round_and_late_notes, 0, "can", True, ["notes"], ["r99"]),
    (_state_unwritable_marker_and_changed_round, 0, "can", True, ["notes"], []),
    (_state_marker_made_again, 0, "can", True, ["notes"], []),
    (_state_empty, 4, "can", True, [], []),
    (_state_unlistable_round, 4, "incomplete", True, [], []),
    (_state_unlistable_notes, 4, "incomplete", False, [], []),
    (_state_late_entry_that_cannot_be_inspected, 4, "incomplete", False, ["a-note", "z-note"], []),
    (_state_late_round_that_cannot_be_inspected, 4, "incomplete", True, ["a-note"], []),
    (_state_late_marker_that_cannot_be_inspected, 4, "incomplete", True, ["a-note"], []),
    (_state_unlistable_once_opened, 0, "incomplete", False, ["notes"], []),
    (_state_shared, 0, "unjudged", False, [], []),
    (_state_shared_notes_only, 0, "unjudged", False, ["notes"], []),
    (_state_shared_exit_5, 5, "unjudged", False, None, []),
    (_state_mounted, 4, "mounted", False, [], []),
    (_state_mounted_notes_only, 0, "mounted", False, ["notes"], []),
    (_state_unread_mount_id_for_good, 4, "unread", False, [], []),
    (_state_unread_mount_id_in_passing, 4, "can", True, [], []),
    (_state_moved_aside, 0, None, None, ["notes"], []),
    (_state_moved_aside_after_the_removal_failed, 4, None, None, [], []),
    (_state_moved_aside_with_a_late_entry, 0, None, None, [], []),
    (_state_replaced, 0, None, None, ["notes"], []),
    (_state_replaced_after_the_removal_failed, 4, None, None, [], []),
    (_state_replaced_before_the_removal, 4, None, None, [], []),
    (_state_exit_5, 5, "can", True, None, []),
    (_state_exit_5_in_the_first_check, 5, "can", True, None, []),
    (_state_exit_5_after_the_look, 5, "keeps", False, ["notes"], []),
    (_state_exit_5_once_the_root_is_gone, 5, None, None, None, []),
    (_state_exit_5_after_the_removal_failed, 5, "can", True, None, []),
    (_state_exit_5_after_the_marker_went, 5, "keeps", False, None, []),
    (_state_exit_5_after_the_marker_went_and_the_look_fails, 5, "incomplete", False, None, []),
    (_state_exit_5_once_the_root_is_gone_and_the_look_fails, 5, None, None, None, []),
]


@pytest.mark.parametrize(
    ("state", "code", "says", "swept", "hand_made", "late"), _LEFT_STATES,
    ids=[row[0].__name__.removeprefix("_state_") for row in _LEFT_STATES],
)
def test_what_prune_says_of_a_root_it_leaves_is_what_a_later_sweep_does(
    tmp_path, capsys, monkeypatch, state, code, says, swept, hand_made, late
):
    """prune --keep 0 names the hand-made entries, late round directories and files or links
    with a round's name it sees in a root it leaves (not one put in too late for it to
    list, nor all of them once it stops with exit 5) and prints one line on what a later sweep does to that root, or none
    for a root moved aside, replaced or removed by this prune before an exit 5; a replaced one gets a line that its name
    holds something else now. A real sweep by another session then never removes a
    root prune said it keeps, a root shared with group or others or on another mount included; one prune
    said a sweep can remove, it removes. When prune could not list the root or inspect an
    entry in it, it says that its look was incomplete and that a sweep may remove it. A stop
    with exit 5 ends on its own error, also when the look at the root fails."""
    with monkeypatch.context() as patch:
        left = _LeftRoot(tmp_path, patch)
        state(left)
        rc, _out, err = run(capsys, "prune", "--root", str(left.root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == code, err
    lines = {
        "can": [_can_remove_line(left.root)], "keeps": [_keeps_line(left.root)],
        "incomplete": [_incomplete_line(left.root)], "unjudged": [_unjudged_line(left.root)], None: [],
        "mounted": [_unjudged_line(left.root, review_scratch.MOUNT_ROOT_REASON)],
        "unread": [_unjudged_line(left.root, f"cannot judge: {_q(left.root)}: {_shown(OSError(errno.EACCES, _UNREAD_MOUNT))}")],
    }[says]
    assert _root_lines(err) == lines, err
    kept = "the root it opened at" if "replaced" in state.__name__ else "root"
    head = f"review-scratch: warning: prune kept {kept} {_q(left.root)}: it holds entries that are not rounds or "
    named = [line for line in err.splitlines() if line.startswith(head)]
    if hand_made:
        at_new = "replaced" in state.__name__ and code != 5  # each would name a path in the new directory
        paths = ", ".join(_q(name if at_new else left.root / name) for name in hand_made)
        assert named == [f"{head}review-scratch files: {paths}"], err
    else:
        assert named == [], err
    assert [line for line in err.splitlines() if "a round made after prune" in line] == [
        _late_round_line(left.root / name) for name in late
    ], err
    assert [line for line in err.splitlines() if line.endswith(": not a directory")] == [
        f"review-scratch: warning: skipped {_q(left.root / 'r99')}: not a directory"
    ] * (state in (_state_late_round_file, _state_late_round_link, _state_shared)), err
    if code == 5:
        assert err.splitlines()[-1].endswith('prune stopped on an unexpected error: "RuntimeError: stopped here"'), err
    moved = "moved aside" in state.__name__.replace("_", " ")
    if code != 5:  # an exit 5 prints no summary line
        assert (" root=gone" if moved else " root=left") in err, err
    aside_line = f"review-scratch: warning: root {_q(left.root)} was moved aside or removed during the prune"
    judges = (
        "; if a sweep moved it aside, that sweep can delete at any moment anything put there after prune last listed it"
        if state is _state_moved_aside_with_a_late_entry
        else " with what this prune left in it; if a sweep moved it aside, that sweep can delete it at any moment, kept "
        "rounds included"
    )
    assert [line for line in err.splitlines() if "was moved aside" in line] == [aside_line + judges] * moved, err
    assert "exit_5_once_the_root_is_gone" not in state.__name__ or not left.root.exists(), err
    replaced = (
        f"review-scratch: warning: root {_q(left.root)} was replaced during the prune: another directory or file is "
        "at that name now, so anything this prune left is no longer at that path; if a sweep moved the root aside, "
        "that sweep can delete it at any moment, kept rounds included"
    )
    assert err.splitlines().count(replaced) == ("replaced" in state.__name__), err
    if swept is not None:
        left.lasts(monkeypatch)
        _result, err = _sweep_long_after(capsys, monkeypatch, left.parent)
        kept = [name for name in os.listdir(left.parent) if "3f2a9c1e" in name]
        assert kept == ([] if swept else [left.root.name]), err  # nor left in an aside


@pytest.mark.parametrize("moved", [False, True])
def test_an_exit_5_after_the_root_went_says_a_sweep_moved_it_only_when_one_did(tmp_path, capsys, monkeypatch, moved):
    """A prune --keep 0 stopped after it removed the root itself says nothing of the root; one whose
    root was moved aside first says that it was."""
    left = _LeftRoot(tmp_path, monkeypatch)
    # Raised inside prune's try, so its finally still closes the root.
    left.at("rmdir_root", before=(lambda: os.rename(left.root, left.aside)) if moved else None, after=_raise)
    rc, _out, err = run(capsys, "prune", "--root", str(left.root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == 5 and not left.root.exists() and left.aside.exists() is moved, err
    aside = f"review-scratch: warning: root {_q(left.root)} was moved aside or removed during the prune with what "
    lines = err.splitlines()
    assert [line.startswith(aside) for line in lines[:-2]] == [True] * moved, err
    assert lines[-2:] == [
        "review-scratch: warning: prune stopped before it finished: pruned=r01",
        'review-scratch: error: prune stopped on an unexpected error: "RuntimeError: stopped here"',
    ], err


_ROOT_COMMANDS = {
    "end": ["end", "--label", "r01"],
    "prune-0": ["prune", "--keep", "0"],
    "prune-1": ["prune", "--keep", "1"],
    "begin": ["begin", "--label", "r01", "--keep", "1", "--orphan-hours", "0", "--min-free-gb", "0"],
    "begin-lane": ["begin", "--label", "r01", "--lane", "sec-x", "--min-free-gb", "0"],
}


def _once_the_root_is_checked(monkeypatch, change):
    real = review_scratch.validate_root

    def validate_root(*args):
        checked = real(*args)
        change()
        return checked

    monkeypatch.setattr(review_scratch, "validate_root", validate_root)


def _stats(path):
    """Every entry's identity, mode and times, so any change to the tree shows."""
    entries = [path, *(path / name for name in _tree(path))]
    return {str(entry): (st.st_ino, st.st_mode, st.st_mtime_ns, st.st_ctime_ns) for entry in entries for st in [os.lstat(entry)]}


@pytest.mark.parametrize("there", [True, False], ids=["root-there", "no-root"])
@pytest.mark.parametrize("command", list(_ROOT_COMMANDS))
def test_a_link_put_at_the_roots_name_after_its_check_is_refused_not_followed(tmp_path, capsys, monkeypatch, command, there):
    """The link names another root of this session holding rounds the command would delete or write in."""
    (tmp_path / "elsewhere").mkdir(mode=0o700)
    victim = _whole_rounds(tmp_path / "elsewhere")
    root, moved = tmp_path / victim.name, tmp_path / "moved"
    if there:
        _whole_rounds(tmp_path)

    def put_link():
        if there:
            os.rename(root, moved)
        root.symlink_to(victim, target_is_directory=True)

    before = _stats(victim)
    _once_the_root_is_checked(monkeypatch, put_link)
    rc, out, err = run(capsys, *_ROOT_COMMANDS[command], *_ARGS, str(root))
    assert rc == review_scratch.REFUSED and out == "", (out, err)
    assert _stats(victim) == before and root.is_symlink(), err
    assert not there or _rounds(moved) == ["r01", "r02", "r03"], err


@pytest.mark.parametrize("command", list(_ROOT_COMMANDS))
def test_a_root_under_a_linked_parent_is_worked_on_where_it_was_checked(tmp_path, capsys, monkeypatch, command):
    """The parent link points elsewhere once the root is checked: the command still does
    its work in the root it checked."""
    for name in ("real", "elsewhere"):
        (tmp_path / name).mkdir(mode=0o700)
    root, other = _whole_rounds(tmp_path / "real"), _whole_rounds(tmp_path / "elsewhere")
    link = tmp_path / "link"
    link.symlink_to(root.parent, target_is_directory=True)

    def retarget():
        link.unlink()
        link.symlink_to(other.parent, target_is_directory=True)

    before = _stats(other)
    _once_the_root_is_checked(monkeypatch, retarget)
    rc, out, err = run(capsys, *_ROOT_COMMANDS[command], *_ARGS, str(link / root.name))
    assert rc == review_scratch.OK and _stats(other) == before, err
    left = {"end": ["r02", "r03"], "prune-0": None, "prune-1": ["r03"], "begin": ["r01"], "begin-lane": ["r01", "r03"]}
    assert (_rounds(root) if root.exists() else None) == left[command], err
    if command.startswith("begin"):
        assert json.loads(out)["root"] == str(root.resolve()), out


@pytest.mark.parametrize("state", [_state_notes_only, _state_late_round, _state_shared, _state_exit_5])
@pytest.mark.parametrize("tag", ["my-sess", "3f2a9c1", "3f2a9c1e0"])
def test_prune_says_a_later_sweep_keeps_a_root_whose_name_holds_no_session_tag(
    tmp_path, capsys, monkeypatch, state, tag
):
    """No sweep selects such a root, whatever it holds and whoever can reach it, and a real one keeps it."""
    with monkeypatch.context() as patch:
        left = _LeftRoot(tmp_path, patch, tag)
        state(left)
        rc, _out, err = run(capsys, "prune", "--root", str(left.root), "--session", tag, "--keep", "0")
    codes = {_state_exit_5: review_scratch.INTERNAL_ERROR, _state_late_round: review_scratch.DELETE_FAILED}
    assert rc == codes.get(state, review_scratch.OK), err
    reason = "name is not a session tag"
    assert _root_lines(err) == [_unjudged_line(left.root, reason)], err
    before = _tree(left.root)
    result, err = _sweep_long_after(capsys, monkeypatch, left.parent)
    assert _reasons(result).get(left.root.name) == reason and _tree(left.root) == before != [], err


def test_prune_says_a_later_sweep_keeps_a_root_on_another_device_than_its_parent(tmp_path, monkeypatch):
    """The line gives the sweep's own reason for a root on another device."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    real = os.stat

    def other_device(path, *args, **kwargs):
        st = real(path, *args, **kwargs)
        return _fake_stat(st, st_dev=st.st_dev + 1) if path == str(tmp_path) else st

    monkeypatch.setattr(review_scratch.os, "stat", other_device)
    assert review_scratch.left_root_warning(str(root), None) == _unjudged_line(root, "other device")


@pytest.mark.parametrize("call", ["lstat", "stat"], ids=["root", "parent"])
def test_prune_still_says_what_a_later_sweep_can_do_when_it_cannot_check_the_root(tmp_path, monkeypatch, call):
    """An error reading the root or its parent is not raised: the line is the one for a root a sweep judges."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    refused, real, fired = str(root if call == "lstat" else tmp_path), getattr(os, call), []

    def fails(path, *args, **kwargs):
        if path == refused:
            fired.append(path)
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, call, fails)
    assert review_scratch.left_root_warning(str(root), []) == _can_remove_line(root)
    assert fired == [refused]


_LEFT_MARKERS = {
    "link": "marker: cannot read session marker ",
    "directory": "marker: session marker must be a regular file: ",
    "other-session": "marker mismatch",
}


@pytest.mark.parametrize("marker_is", _LEFT_MARKERS)
def test_what_is_said_of_a_left_root_whose_marker_does_not_name_it_is_what_a_later_sweep_does(
    tmp_path, capsys, monkeypatch, marker_is
):
    """A sweep judges a root by its marker, so the line says that one keeps such a root, and it does."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root, marker = make_review_root(parent, TAG)
    (root / "r01").mkdir(mode=0o700)
    marker.unlink()
    if marker_is == "link":
        marker.symlink_to("elsewhere")
    elif marker_is == "directory":
        marker.mkdir()
    else:
        marker.write_text("0a1b2c3d\n", encoding="utf-8")
    line = review_scratch.left_root_warning(str(root), None)
    result, err = _sweep_long_after(capsys, monkeypatch, parent)
    reason = _reasons(result)[root.name]
    assert line == _unjudged_line(root, reason) and reason.startswith(_LEFT_MARKERS[marker_is]), f"{line}\n{reason}\n{err}"
    assert (root / "r01").is_dir()


@pytest.mark.parametrize("code", [errno.EMFILE, errno.ENOSPC, errno.EDQUOT, errno.EACCES])
def test_a_left_root_whose_marker_cannot_be_read_is_one_a_sweep_keeps_only_for_a_lasting_error(
    tmp_path, monkeypatch, code
):
    root, _marker = make_review_root(tmp_path, TAG)
    real = os.open

    def failing(path, *args, **kwargs):
        if path == review_scratch.SESSION_MARKER:
            raise OSError(code, os.strerror(code), path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", failing)
    line = review_scratch.left_root_warning(str(root), [])
    if code != errno.EACCES:
        assert line == _can_remove_line(root)
    else:
        assert line.startswith(f"review-scratch: warning: a later sweep keeps root {_q(root)} without judging it: marker: "), line
        assert os.strerror(code) in line, line


def test_a_stopped_prune_never_says_it_recreated_a_marker_it_removed(tmp_path, capsys, monkeypatch):
    """A prune --keep 0 that wrote a missing marker, removed it with its other files
    and then stops on an unexpected error does not say the marker was recreated."""
    root, marker = make_review_root(tmp_path, "3f2a9c1e")
    marker.unlink()
    (root / "notes").write_text("hand-made")
    real_children, recreated = review_scratch.prune_root_children, review_scratch.marker_recreated_warning(str(root))

    def children_then_stop(*args, **kwargs):
        assert marker.is_file() and recreated in args[6]
        real_children(*args, **kwargs)
        _raise()

    monkeypatch.setattr(review_scratch, "prune_root_children", children_then_stop)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == review_scratch.INTERNAL_ERROR and "stopped here" in err and not marker.exists(), err
    assert recreated not in err, err


def test_prune_never_says_it_recreated_a_marker_someone_else_removed(tmp_path, capsys, monkeypatch):
    """A marker prune wrote that is gone, removed by someone else, before prune
    reaches it is not said to be recreated either."""
    root, marker = make_review_root(tmp_path, "3f2a9c1e")
    marker.unlink()
    (root / "notes").write_text("hand-made")
    real_children = review_scratch.prune_root_children

    def removed_then_children(*args, **kwargs):
        marker.unlink()
        return real_children(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "prune_root_children", removed_then_children)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == review_scratch.OK and _root_lines(err) == [_keeps_line(root)], err
    assert review_scratch.marker_recreated_warning(str(root)) not in err, err


def test_prune_still_says_it_recreated_a_marker_that_stays_when_it_removes_another_file(tmp_path, capsys, monkeypatch):
    """Only removing the marker drops the recreated line: a prune that wrote a missing
    marker, removes its sweep record file and keeps the root for a late round prints it."""
    with monkeypatch.context() as patch:
        left = _LeftRoot(tmp_path, patch)
        left.marker.unlink()
        left.notes(review_scratch.SWEEP_CACHE)
        left.at("prune_root_children", before=lambda: left.full_dir("r99"))
        rc, _out, err = run(capsys, "prune", "--root", str(left.root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == review_scratch.OK and sorted(os.listdir(left.root)) == [left.marker.name, "r99"], err
    assert err.splitlines().count(review_scratch.marker_recreated_warning(str(left.root))) == 1, err


@pytest.mark.parametrize("again", [("end", "--label", "r01"), ("prune", "--keep", "1")], ids=["end", "prune-keep-1"])
def test_a_root_prune_said_is_kept_is_swept_once_its_session_marks_it_again(tmp_path, capsys, monkeypatch, again):
    """The kept line holds only 'until this session marks it again': an end or a
    prune with --keep above 0 re-creates the marker and a later sweep removes the root."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root, marker = make_review_root(parent, "3f2a9c1e")
    (root / "notes").write_text("hand-made")
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
    assert rc == review_scratch.OK and _root_lines(err) == [_keeps_line(root)], err
    rc, _out, err = run(capsys, again[0], "--root", str(root), "--session", "3f2a9c1e", *again[1:])
    assert rc == review_scratch.OK and marker.is_file() and _root_lines(err) == [], err
    _result, err = _sweep_long_after(capsys, monkeypatch, parent)
    assert [name for name in os.listdir(parent) if "3f2a9c1e" in name] == [], err  # nor left in an aside


def test_a_stopped_prune_with_keep_above_0_says_nothing_of_a_later_sweep(tmp_path, capsys, monkeypatch):
    """The root line belongs to --keep 0: a prune with --keep 1 stopped on an
    unexpected error prints none."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    monkeypatch.setattr(review_scratch, "remove_listed_rounds", lambda *_args, **_kwargs: _raise())
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "1")
    assert rc == review_scratch.INTERNAL_ERROR and _root_lines(err) == [], err


def _mounted_apart_at(monkeypatch, *names):
    """Make each directory named one of names read as another mount (its fdinfo
    mount id differs), from any descriptor of it, an O_PATH one included."""
    real_mount_id = review_scratch._mount_id

    def mount_id(fd):
        if os.path.basename(os.readlink(f"/proc/self/fd/{fd}")) in names:
            return 10 ** 9
        return real_mount_id(fd)

    monkeypatch.setattr(review_scratch, "_mount_id", mount_id)


_LINUX_MOUNT_IDS = pytest.mark.skipif(
    not (hasattr(os, "O_PATH") and os.path.isdir("/proc/self/fdinfo")),
    reason="needs O_PATH and /proc/self/fdinfo mount ids",
)


@_LINUX_MOUNT_IDS
@needs_non_root
@pytest.mark.parametrize(
    ("command", "where", "holds", "mode", "mounted"),
    [
        ("end", "r01/mnt", "tmp", 0, ("mnt",)),
        ("end", "r01", "tmp", 0, ("r01",)),
        ("begin", "r01/tmp", "tmp", 0, ("tmp",)),
        ("begin", "r01/tmp", "tmp", 0, ("r01", "tmp")),
        ("begin", "r01/sec-x/tmp", "tmp", 0, ("tmp",)),
        ("begin", "r01", "tmp", 0o100, ("r01",)),
        ("begin", "r01", "sec-x/tmp", 0o100, ("r01",)),
        ("begin", "r01/sec-x", "tmp", 0o100, ("sec-x",)),
        ("begin", "r01/sec-x", "tmp", 0o100, ("r01", "sec-x")),
        ("begin", "r01/sec-x/tmp", "tmp", 0, ("r01", "sec-x", "tmp")),
    ],
    ids=["child-of-a-round", "the-round", "a-retained-round-tmp", "the-tmp-of-a-mounted-retained-round",
         "a-retained-lane-tmp", "a-retained-round-with-a-tmp", "a-retained-round-with-a-lane", "a-retained-lane",
         "a-lane-of-a-mounted-retained-round", "the-tmp-of-a-mounted-retained-lane"],
)
def test_an_unreadable_mount_keeps_its_mode(tmp_path, capsys, monkeypatch, command, where, holds, mode, mounted):
    """A directory with no read permission mounted apart from the root is found before
    the chmod that would make it readable, compared with the root and not with the
    directory holding it: it is reported as a mount point (in a warning for an entry
    inside a round being removed, else in failed=) and its mode is left as it was."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    target = root / where
    inside = target / holds / "inside.txt"
    inside.parent.mkdir(parents=True)
    os.chmod(root / "r01", 0o700)
    inside.write_text("not this tool's")
    (root / "r01" / (review_scratch.LANE_MARKER_PREFIX + "sec-x")).write_text("")
    extra = ["--label", "r01"] if command == "end" else ["--label", "r02", "--min-free-gb", "0", "--orphan-hours", "0"]
    os.chmod(target, mode)
    _mounted_apart_at(monkeypatch, *mounted)
    try:
        rc, _out, err = run(capsys, command, "--root", str(root), "--session", "3f2a9c1e", *extra)
        assert target.is_dir(), err
        assert stat.S_IMODE(os.lstat(target).st_mode) == mode, err
    finally:
        if target.is_dir():
            os.chmod(target, 0o700)
    assert rc == review_scratch.DELETE_FAILED, err
    if target.name == "mnt":
        assert f"review-scratch: warning: skipped {_q(target)}: mount point" in err.splitlines(), err
    else:
        assert f"{_q(target)}: {_q(review_scratch.MOUNT_POINT)}" in err, err
    assert inside.read_text() == "not this tool's"


@needs_non_root
@pytest.mark.usefixtures("_owner_bits_back")
@pytest.mark.parametrize(("command", "where"), [("end", "r01/mnt"), ("begin", "r01/tmp")])
def test_without_o_path_an_unreadable_directory_on_another_device_keeps_its_mode(
    tmp_path, capsys, monkeypatch, command, where
):
    """Where there is no O_PATH descriptor to read a mount id from, the device number
    alone finds a mode-000 directory mounted apart before the repair chmod."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    target = root / where
    target.mkdir(parents=True)
    os.chmod(root / "r01", 0o700)
    os.chmod(target, 0)
    real_stat, parent_ino = os.stat, os.lstat(target.parent).st_ino

    def on_another_device(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        named = path == target.name and "dir_fd" in kwargs and os.fstat(kwargs["dir_fd"]).st_ino == parent_ino
        return _fake_stat(st, st_dev=st.st_dev + 1) if named else st

    extra = ["--label", "r01"] if command == "end" else ["--label", "r02", "--min-free-gb", "0", "--orphan-hours", "0"]
    with monkeypatch.context() as patch:
        patch.delattr(review_scratch.os, "O_PATH", raising=False)
        patch.setattr(review_scratch.os, "stat", on_another_device)
        rc, _out, err = run(capsys, command, "--root", str(root), "--session", "3f2a9c1e", *extra)
    assert rc == review_scratch.DELETE_FAILED and target.is_dir(), err
    assert stat.S_IMODE(os.lstat(target).st_mode) == 0, err
    said = f"skipped {_q(target)}: mount point\n" if command == "end" else f"failed={_q(target)}: {_q(review_scratch.MOUNT_POINT)}"
    assert said in err, err  # not refused for another reason


@_LINUX_MOUNT_IDS
@needs_non_root
def test_begin_names_a_kept_round_that_is_a_mount_once_in_failed(tmp_path, capsys, monkeypatch):
    """A kept round that is itself a mount, found by the tmp clear, is not cleared
    for lanes too, and failed= names it once."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    round_dir = root / "r01"
    (round_dir / "tmp").mkdir(mode=0o700, parents=True)
    os.chmod(round_dir, 0o100)
    _mounted_apart_at(monkeypatch, "r01")
    cleared = []
    monkeypatch.setattr(review_scratch, "clear_lane_tmps", lambda path, *_args: cleared.append(path))

    def unmeasurable(_path):
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr(shutil, "disk_usage", unmeasurable)
    try:
        rc, _out, err = run(
            capsys, "begin", "--root", str(root), "--session", "3f2a9c1e", "--label", "r02",
            "--min-free-gb", "1", "--orphan-hours", "0",
        )
    finally:
        os.chmod(round_dir, 0o700)
    assert rc == review_scratch.BELOW_THRESHOLD and cleared == [], (cleared, err)
    assert err.count(f"{_q(round_dir)}: {_q(review_scratch.MOUNT_POINT)}") == 1, err


@needs_non_root
def test_prune_without_o_path_keeps_a_mode_000_round_mounted_apart(tmp_path, capsys, monkeypatch):
    """Without O_PATH, prune holds a listed round open through open_dir_at's repair;
    a mode-000 round the check for a mount calls one (a fake here, always true) is found
    before that chmod, kept with the 'cannot hold it open' warning naming the mount point,
    its mode is left as it was, and so is the root (root=left, exit 0)."""
    root, _marker = make_review_root(tmp_path, "3f2a9c1e")
    round_dir = root / "r01"
    round_dir.mkdir(mode=0o700)
    (round_dir / "inside.txt").write_text("not this tool's")
    os.chmod(round_dir, 0)
    asked = []

    def apart_from(ref_fd):
        def apart(st, path_fd):
            asked.append((stat.S_IMODE(st.st_mode), path_fd))
            return True

        return apart

    try:
        with monkeypatch.context() as patch:
            patch.delattr(review_scratch.os, "O_PATH", raising=False)
            patch.setattr(review_scratch, "_apart_from", apart_from)
            rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "3f2a9c1e", "--keep", "0")
        assert round_dir.is_dir(), err
        mode = stat.S_IMODE(os.lstat(round_dir).st_mode)
    finally:
        if round_dir.is_dir():
            os.chmod(round_dir, 0o700)
    assert asked == [(0, None)], err
    assert mode == 0, err
    assert (
        f"review-scratch: warning: prune kept {_q(round_dir)}: cannot hold it open to check it is the round "
        f"listed: {review_scratch.MOUNT_POINT}, so the root is kept"
    ) in err, err
    assert rc == review_scratch.OK and " root=left\n" in err, err
    assert (round_dir / "inside.txt").read_text() == "not this tool's"


@needs_non_root
def test_open_dir_at_judges_a_mount_before_its_repair_chmod(tmp_path):
    """open_dir_at's apart check sees the very entry it would repair, by lstat and
    (on Linux) its O_PATH descriptor, and a True leaves its mode as it was."""
    target = tmp_path / "d"
    target.mkdir(mode=0)
    seen = []

    def apart(st, path_fd):
        seen.append((stat.S_ISDIR(st.st_mode), path_fd is not None))
        return True

    parent_fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(review_scratch._MountApart):
            review_scratch.open_dir_at(parent_fd, "d", apart=apart)
    finally:
        os.close(parent_fd)
        mode = stat.S_IMODE(os.lstat(target).st_mode)
        os.chmod(target, 0o700)
    assert mode == 0
    assert seen == [(True, hasattr(os, "O_PATH") and os.path.isdir(review_scratch.PROC_FD_DIR))]


def _rename_back_rig(tmp_path):
    """A parent whose root is gone and whose idle aside of this session holds r01."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = parent / "pact-review-3f2a9c1e"
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}3f2a9c1e-{os.getpid()}-0badc0de"
    (aside / "r01").mkdir(parents=True, mode=0o700)
    os.chmod(aside, 0o700)
    (aside / review_scratch.SESSION_MARKER).write_text("3f2a9c1e\n", encoding="utf-8")
    warning = (
        f"review-scratch: warning: begin renamed {_q(aside)}, an earlier root of this session that a sweep "
        f"moved aside, back to {_q(root)}"
    )
    argv = ["begin", "--root", str(root), "--session", "3f2a9c1e", "--label", "r02",
            "--min-free-gb", "0", "--orphan-hours", "0"]
    return root, aside, warning, argv


def test_a_begin_stopped_as_it_closes_the_parent_after_the_rename_back_names_it(tmp_path, capsys, clock, monkeypatch):
    root, aside, warning, argv = _rename_back_rig(tmp_path)
    real, stopped = os.close, []

    def close(fd):
        real(fd)
        if root.exists() and not stopped:
            stopped.append(fd)
            raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr(review_scratch.os, "close", close)
    rc, out, err = run(capsys, *argv)
    assert (rc, out) == (review_scratch.INTERNAL_ERROR, "") and stopped and not aside.exists(), err
    assert err.splitlines().count(warning) == 1, err


@pytest.mark.parametrize("call", ["clear_tmp", "clear_lane_tmps"])
@pytest.mark.parametrize("stopped", [False, True], ids=["", "second-try-stopped"])
def test_the_second_try_of_a_tmp_clear_repeats_no_warning_of_the_first(tmp_path, monkeypatch, call, stopped):
    """Each warning of the first try is given once, twice when that try gave it twice; one
    that only the second try gives is kept, also when an error ends that try. The second
    try's failures stand alone, but with the first's when an error ends it, each path once."""
    given, fails = [["a", "a", "b"], ["b", "new", "a"]], []
    only_first = (str(tmp_path / "g"), "try 1")

    def once(_path, failures, warnings, *_args, **_kwargs):
        warnings.extend(given[len(fails)])
        fails.append((str(tmp_path / "f"), f"try {len(fails) + 1}"))
        failures.extend([fails[-1], only_first][: 3 - len(fails)])
        if stopped and len(fails) == 2:
            _raise()

    monkeypatch.setattr(review_scratch, f"_{call}_once", once)
    failures, warnings = [], ["new"]
    with pytest.raises(RuntimeError) if stopped else contextlib.nullcontext():
        getattr(review_scratch, call)(str(tmp_path), failures, warnings, None, "r01", {})
    assert warnings == ["new", "a", "a", "b", "new"] and len(fails) == 2
    assert failures == fails[1:] + [only_first] * stopped


@pytest.mark.parametrize("ends", ["exit-5", "exit-5-removed", "exit-4"])
def test_a_begin_whose_second_try_of_a_clear_stops_names_what_is_left(tmp_path, capsys, monkeypatch, ends):
    """What the first try could not remove is named, once, unless the second removed it before its error."""
    root = _whole_rounds(tmp_path, ("r01",))
    stuck, real, real_once, tries = root / "r01" / "tmp" / "t", os.unlink, review_scratch._clear_tmp_once, []

    def unlink(name, *args, **kwargs):
        return _raise_eperm() if name == "t" else real(name, *args, **kwargs)

    def once(*args, **kwargs):
        tries.append(1)
        if len(tries) == 1:
            return real_once(*args, **kwargs)
        if ends == "exit-5-removed":
            real(stuck)
        return _raise_eperm() if ends == "exit-4" else _raise()

    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(review_scratch, "_clear_tmp_once", once)
    rc, out, err = run(capsys, *_begin_argv(root, "r02", "--keep", "9"))
    assert len(tries) == 2 and err.count(_q(stuck)) == (ends != "exit-5-removed"), err
    if ends == "exit-4":
        assert rc == review_scratch.DELETE_FAILED and f"{_q(stuck)}: " in err, err
    else:
        assert rc == review_scratch.INTERNAL_ERROR and out == "", err
        assert ("pruned=-; failed=" if ends == "exit-5" else "pruned=-\n") in err, err


def test_a_begin_that_retries_a_lane_clear_names_a_bad_lane_marker_once(tmp_path, capsys, monkeypatch):
    root = _whole_rounds(tmp_path, ("r01",))
    assert run(capsys, *_begin_argv(root, "r01", "--lane", "sec-x", "--keep", "9"))[0] == review_scratch.OK
    marker = root / "r01" / (review_scratch.LANE_MARKER_PREFIX + "BAD")
    marker.touch()
    (root / "r01" / "sec-x" / "tmp" / "stuck").touch()
    real, real_once, tries = os.unlink, review_scratch._clear_lane_tmps_once, []

    def unlink(name, *args, **kwargs):
        if name == "stuck":
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
        return real(name, *args, **kwargs)

    def once(round_path, *args, **kwargs):
        tries.append(os.path.basename(round_path))
        return real_once(round_path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(review_scratch, "_clear_lane_tmps_once", once)
    rc, _out, err = run(capsys, *_begin_argv(root, "r02", "--keep", "9"))
    assert rc == review_scratch.DELETE_FAILED and tries == ["r01", "r01"], err
    assert err.count(f"skipped lane marker {_q(marker)}: invalid lane name") == 1, err


def test_a_begin_that_cannot_create_its_round_still_names_its_other_old_aside(tmp_path, capsys, clock, monkeypatch):
    """With two old asides and no root, begin renames one back and then cannot make
    the round (a full disk, exit 3): it still names the other aside, once, as the next begin does."""
    other, root, _aside, warning, argv = _two_asides_rig(tmp_path)
    real = review_scratch.ensure_private_child

    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(review_scratch, "ensure_private_child", full)
    rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.BELOW_THRESHOLD and out == "", err
    lines = err.splitlines()
    named = [line for line in lines if "root moved aside by a sweep: another root of this session is at" in line]
    assert len(named) == 1 and _q(other) in named[0], err
    assert lines.count(warning) == 1, err
    assert [line for line in lines if line.startswith("review-scratch: refused: cannot create scratch directory ")], err
    monkeypatch.setattr(review_scratch, "ensure_private_child", real)
    rc, _out, err = run(capsys, *argv)
    assert rc == review_scratch.OK and err.splitlines().count(named[0]) == 1, err
    assert root.is_dir() and other.is_dir()


def _two_asides_rig(tmp_path):
    """_rename_back_rig with a second, less recently used aside; returns it first."""
    root, aside, warning, argv = _rename_back_rig(tmp_path)
    other = aside.with_name(aside.name[:-1] + "f")
    shutil.copytree(aside, other)
    used = os.lstat(aside / review_scratch.SESSION_MARKER).st_mtime - 100
    os.utime(other / review_scratch.SESSION_MARKER, (used, used))
    return other, root, aside, warning, argv


EARLIER_ROOT = "review-scratch: warning: root moved aside by a sweep: "


@pytest.mark.parametrize("stop", ["cannot-open-the-root", "file-at-the-label", "unexpected-error", "in-a-root-it-made"])
def test_a_begin_that_stops_before_its_sweep_names_its_other_old_aside(tmp_path, capsys, clock, monkeypatch, stop):
    """A begin that renamed an aside back, or made a new root beside the asides, and
    stops before its sweep, names its other asides once as it stops."""
    other, root, aside, _warning, argv = _two_asides_rig(tmp_path)

    def fail(*_args, **_kwargs):
        raise OSError(errno.EIO, os.strerror(errno.EIO)) if stop == "cannot-open-the-root" else RuntimeError("boom")

    expected = review_scratch.INTERNAL_ERROR
    if stop == "cannot-open-the-root":
        monkeypatch.setattr(review_scratch, "ensure_private_root", fail)
        expected = review_scratch.USAGE
    elif stop == "file-at-the-label":
        (aside / "r02").write_text("x")
        expected = review_scratch.REFUSED
    else:
        monkeypatch.setattr(review_scratch, "refresh_session_marker_at", fail)
        if stop == "in-a-root-it-made":
            monkeypatch.setattr(review_scratch, "restore_own_aside", lambda *_args: None)
    rc, out, err = run(capsys, *argv)
    assert rc == expected and out == "", err
    assert root.is_dir() and other.is_dir(), err
    named = [line for line in err.splitlines() if line.startswith(EARLIER_ROOT)]
    assert len(named) == 1 and _q(other) in named[0], err
    assert f" while {_q(root)} holds a different root; " in named[0], err
    assert (_q(aside) in named[0]) is (stop == "in-a-root-it-made"), err


@pytest.mark.parametrize("origin", ["renamed-back", "made"])
@pytest.mark.parametrize("stop", ["exit-2", "exit-3", "exit-3-unmeasured", "exit-5", "back-exit-0", "back-exit-3", "back-exit-3-unmeasured", "back-exit-3-remeasured"])
def test_a_root_moved_during_begins_sweep_is_never_called_another_root(
    tmp_path, capsys, clock, monkeypatch, origin, stop
):
    """The root begin made or renamed back is itself an aside once a sweep moves it: no line
    says to copy what is needed out of it because a different root holds its name. Short free
    space then exits 3 and says the root moved, or 2 when another round makes begin check the
    root before it prunes. Moved back by the time begin prints, it is the root, and the other
    aside is named."""
    other, root, aside, _warning, argv = _two_asides_rig(tmp_path)
    if origin == "made":
        monkeypatch.setattr(review_scratch, "restore_own_aside", lambda *_args: None)
    moved, back = root.with_name(f"{review_scratch.SWEEPING_PREFIX}{TAG}-4242-0badc0d0"), stop.startswith("back")
    measured = []

    def swept(*_args, **_kwargs):
        root.rename(moved)
        return {"swept": [], "skipped": [], "failed": []}

    def free_space(_path):
        if back and moved.exists():
            moved.rename(root)
        measured.append(1)
        if stop.endswith("-unmeasured") or stop.endswith("-remeasured") and len(measured) == 2:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        if stop == "exit-5":
            raise RuntimeError("boom")
        return types.SimpleNamespace(free=0 if stop.endswith(("exit-3", "-remeasured")) else 1 << 60)

    monkeypatch.setattr(review_scratch, "sweep_parent", swept)
    monkeypatch.setattr(shutil, "disk_usage", free_space)
    argv[argv.index("--min-free-gb") + 1] = "1"
    argv[argv.index("--orphan-hours") + 1] = "96"
    rc, _out, err = run(capsys, *argv)
    checked_first = stop == "exit-3" and origin == "renamed-back"
    assert rc == (2 if checked_first else int(stop.removesuffix("-unmeasured").removesuffix("-remeasured")[-1])) and root.exists() is back, err
    named = [line for line in err.splitlines() if "holds a different root" in line]
    assert len(named) == back and all(_q(other) in line and _q(moved) not in line for line in named), err
    assert err.splitlines().count(_moved_during_begin(root, "gone")) == (
        rc == review_scratch.BELOW_THRESHOLD and not back
    ), err


def test_a_root_moved_as_begin_looks_for_other_asides_is_not_called_another_root(tmp_path, capsys, clock, monkeypatch):
    """As it ends, begin checks its root is at its name only after it listed the asides, so a
    root moved just before that is not among them."""
    _other, root, _aside, _warning, argv = _two_asides_rig(tmp_path)
    moved, real = root.with_name(f"{review_scratch.SWEEPING_PREFIX}{TAG}-4242-0badc0d0"), review_scratch.own_aside_warnings

    def moved_first(*args, **kwargs):
        if root.exists():
            root.rename(moved)
        return real(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "own_aside_warnings", moved_first)
    monkeypatch.setattr(review_scratch, "refresh_session_marker_at", lambda *_args: _raise())
    rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.INTERNAL_ERROR and out == "", err
    assert moved.is_dir() and EARLIER_ROOT not in err, err


@pytest.mark.parametrize("replaced", [False, True])
@pytest.mark.parametrize("to_an_aside", [True, False], ids=["to-an-aside", "to-a-plain-name"])
def test_end_on_a_missing_round_whose_root_was_moved_says_so(tmp_path, capsys, monkeypatch, to_an_aside, replaced):
    """end warns that its root left its name while it worked, also when the round is absent
    and when the root's new name is no aside, and names the aside when there is one."""
    root = _whole_rounds(tmp_path)
    name = f"{review_scratch.SWEEPING_PREFIX}{TAG}-4242-0badc0d0" if to_an_aside else "elsewhere"
    aside, real = root.with_name(name), review_scratch.path_state_at

    def moved_first(*args):
        root.rename(aside)
        if replaced:
            root.mkdir(0o700)
        return real(*args)

    monkeypatch.setattr(review_scratch, "path_state_at", moved_first)
    rc, _out, err = run(capsys, "end", *_ARGS, str(root), "--label", "r09")
    assert rc == review_scratch.OK and f"end r09 absent={_q(root / 'r09')}\n" in err, err
    left = "replaced during the end command: " if replaced else "moved aside or removed during the end command "
    assert err.count(f"review-scratch: warning: root {_q(root)} was {left}") == 1 and err.count(f"root {_q(root)} was ") == 1, err
    named = [line for line in err.splitlines() if line.startswith(EARLIER_ROOT)]
    if not to_an_aside:
        assert named == [], err
        return
    [line] = named
    if replaced:
        assert _q(aside) in line and f"{_q(root)} holds a different root" in line and "back to" not in line, err
        return
    assert f"{_q(root)} is at {_q(aside)}; " in line and f"rename the aside back to {_q(root)}" in line, err
    assert "holds a different root" not in err, err


@pytest.mark.parametrize("to", ["aside", "unknown", None])
@pytest.mark.parametrize("command", ["begin", "end"])
def test_a_refused_round_says_when_its_root_has_moved(tmp_path, capsys, monkeypatch, command, to):
    """The refusal names the round under the root's name, so one line before it says where
    the root is now; with the root in place there is no such line."""
    root, _marker = make_review_root(tmp_path, TAG)
    (root / "r01").write_text("x")
    place = tmp_path / (f"{review_scratch.SWEEPING_PREFIX}{TAG}-4242-0badc0d0" if to == "aside" else "elsewhere")
    real = review_scratch.path_state_at

    def then_moved(*args):
        state = real(*args)
        if to is not None and root.exists():
            root.rename(place)
        return state

    monkeypatch.setattr(review_scratch, "path_state_at", then_moved)
    argv = _begin_argv(root, "r01") if command == "begin" else ["end", *_ARGS, str(root), "--label", "r01"]
    rc, _out, err = run(capsys, *argv)
    moved = _moved_since(command, root, place if to == "aside" else None)
    lines = err.splitlines()
    if command == "begin":  # its listing of the rounds names the file as well, once
        lines.remove(review_scratch._not_a_directory_warning(str(root / "r01")))
    what = "target round" if command == "begin" else "round"
    assert rc == review_scratch.REFUSED and lines == [moved] * (to is not None) + [
        f"review-scratch: refused: {what} is not a plain directory inside the root: {_q(root / 'r01')}"
    ], err


@pytest.mark.parametrize("to", ["aside", "replaced", None])
@pytest.mark.parametrize("keep", ["0", "1"])
@pytest.mark.parametrize("bad", ["root", "marker"])
def test_a_refused_prune_says_when_its_root_has_moved(tmp_path, capsys, monkeypatch, bad, keep, to):
    """As for a refused round, for the root prune cannot list and for its session marker."""
    root = _whole_rounds(tmp_path)
    place = root.with_name(f"{review_scratch.SWEEPING_PREFIX}{TAG}-4242-0badc0d0")
    step = "scan_rounds" if bad == "root" else "check_session_at"
    real = getattr(review_scratch, step)

    def moved_first(*args, **kwargs):
        if bad == "marker":
            (root / review_scratch.SESSION_MARKER).unlink()
            (root / review_scratch.SESSION_MARKER).mkdir()
        if to is not None:
            root.rename(place)
        if to == "replaced":
            root.mkdir(mode=0o700)
        if bad == "root":
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return real(*args, **kwargs)

    monkeypatch.setattr(review_scratch, step, moved_first)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", keep)
    moved = _moved_since("prune", root, place)
    *before, refusal = err.splitlines()
    assert rc == review_scratch.REFUSED and before == [moved] * (to is not None), err
    assert refusal.startswith("review-scratch: refused: ") and _q(root)[1:-1] in refusal, err
    assert _rounds(root if to is None else place) == ["r01", "r02", "r03"], err


def test_a_refusal_that_says_the_root_moved_gets_no_second_line_on_it(tmp_path, capsys, monkeypatch):
    root = _whole_rounds(tmp_path)
    (root / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n")
    real = review_scratch.check_session

    def moved_first(*args):
        root.rename(tmp_path / "elsewhere")
        return real(*args)

    monkeypatch.setattr(review_scratch, "check_session", moved_first)
    rc, _out, err = run(capsys, *_begin_argv(root, "r04"))
    assert rc == review_scratch.REFUSED and err.splitlines() == [
        f"review-scratch: refused: {review_scratch.root_moved_refusal(str(root))}"
    ], err


@pytest.mark.parametrize(
    ("window", "made"),
    [
        ("path_state", False), ("ensure_private_root", False), ("refresh_session_marker_at", False),
        ("refresh_session_marker_at", True),
    ],
    ids=["renamed-back-unseen", "renamed-back-unopened", "renamed-back", "made"],
)
@pytest.mark.parametrize("name_after", ["absent", "another-directory"])
def test_a_begin_whose_root_moved_again_names_its_other_aside_only_beside_a_fresh_root(
    tmp_path, capsys, clock, monkeypatch, name_after, window, made
):
    """When the root begin renamed back or made is moved away again, the refusal says so. The re-run
    looks for the asides itself unless another directory has the name, so only then are they named."""
    other, root, _aside, _warning, argv = _two_asides_rig(tmp_path)
    if made:
        monkeypatch.setattr(review_scratch, "restore_own_aside", lambda *_args: None)
    real, moved = getattr(review_scratch, window), tmp_path / "moved"

    def moved_then(*args, **kwargs):
        if root.exists() and not moved.exists():  # begin first looks at the name before its rename back
            os.rename(root, moved)
            if name_after == "another-directory":
                root.mkdir(mode=0o700)
        return real(*args, **kwargs)

    monkeypatch.setattr(review_scratch, window, moved_then)
    rc, _out, err = run(capsys, *argv)
    assert rc == review_scratch.REFUSED and "root moved" in err, err
    named = [line for line in err.splitlines() if line.startswith(EARLIER_ROOT) or _q(other) in line]
    assert len(named) == (name_after == "another-directory"), err
    assert all(_q(other) in line and f" while {_q(root)} holds a different root; " in line for line in named), err


@pytest.mark.parametrize("case", ["replaced", "gone", "gone-beside-another-aside"])
def test_a_begin_whose_renamed_back_root_left_its_name_while_it_waited_makes_no_new_root(
    tmp_path, capsys, clock, monkeypatch, case
):
    """The root begin renamed back is replaced or gone while begin waits for its lock: begin refuses and
    makes nothing, since its rounds are elsewhere, also when an older aside of the session is left to take:
    that one stays where it is, and the begin after this one takes it."""
    if case == "gone":
        root, other, warning, argv = _rename_back_rig(tmp_path)
    else:
        other, root, _aside, warning, argv = _two_asides_rig(tmp_path)
    real, moved = review_scratch._lock_root, tmp_path / "moved"

    def replaced(*args):
        if not moved.exists():
            os.rename(root, moved)
            if case == "replaced":
                root.mkdir(mode=0o700)
        return real(*args)

    monkeypatch.setattr(review_scratch, "_lock_root", replaced)
    rc, out, err = run(capsys, *argv)
    assert (moved / "r01").is_dir(), err
    assert (rc, out) == (review_scratch.REFUSED, "") and warning in err.splitlines(), err
    assert err.splitlines()[-1] == f"review-scratch: refused: {review_scratch.root_moved_refusal(str(root))}", err
    assert list(root.iterdir()) == [] if case == "replaced" else not root.exists(), err
    if case == "gone-beside-another-aside":
        assert (other / "r01").is_dir(), err
        rc, _out, err = run(capsys, *argv)
        assert rc == review_scratch.OK and f"begin renamed {_q(other)}, " in err and (root / "r01").is_dir(), err


def test_an_error_looking_for_earlier_roots_does_not_hide_the_refusal(tmp_path, capsys, clock, monkeypatch):
    """The look for other asides as begin stops fails: the refusal and its exit code
    stand, and one warning says the look failed."""
    _other, _root, aside, _warning, argv = _two_asides_rig(tmp_path)
    (aside / "r02").write_text("x")

    def boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(review_scratch, "own_aside_warnings", boom)
    rc, _out, err = run(capsys, *argv)
    assert rc == review_scratch.REFUSED, err
    lines = err.splitlines()
    assert lines[-1].startswith("review-scratch: refused: target round is not a plain directory"), err
    assert lines.count(
        'review-scratch: warning: could not look for other roots of this session: "RuntimeError: boom"; '
        + review_scratch.COPY_ADVICE
    ) == 1, err


@pytest.mark.parametrize("command", ["begin", "prune"])
def test_a_late_refusal_prints_the_warnings_collected_before_it_once(tmp_path, capsys, monkeypatch, command):
    """An exit-2 refusal after a round was skipped as not a directory (begin) or the marker was
    written again (prune) prints that warning once, before the refusal line."""
    root, marker = make_review_root(tmp_path, "3f2a9c1e")

    def refuse(*_args, **_kwargs):
        raise review_scratch.Refusal("stopped here")

    if command == "begin":
        (root / "r01").symlink_to(tmp_path)
        monkeypatch.setattr(review_scratch, "ensure_private_child", refuse)
        argv = ["--label", "r02", "--min-free-gb", "0", "--orphan-hours", "0"]
        expected = f"review-scratch: warning: skipped {_q(root / 'r01')}: not a directory"
    else:
        marker.unlink()
        monkeypatch.setattr(review_scratch, "root_is_private", refuse)
        argv = ["--keep", "1"]
        expected = review_scratch.marker_recreated_warning(str(root))
    rc, out, err = run(capsys, command, "--root", str(root), "--session", "3f2a9c1e", *argv)
    assert rc == review_scratch.REFUSED and out == "", err
    lines = err.splitlines()
    assert lines.count(expected) == 1, err
    assert [n for n, line in enumerate(lines) if line.startswith("review-scratch: refused: ")][0] > lines.index(expected), err


@pytest.mark.parametrize("stop", ["usage-error", "exit-5-before-its-warnings", "exit-5-after-its-warnings"])
def test_begin_prints_its_rename_back_warning_once_on_every_later_exit(tmp_path, capsys, clock, monkeypatch, stop):
    """A begin that renamed this session's aside back and then stops prints the
    renamed-back warning exactly once: on a usage error, and on exit 5 whether
    the warning had already joined its other warnings or not."""
    root, aside, warning, argv = _rename_back_rig(tmp_path)
    if stop == "usage-error":
        def fail(*_args, **_kwargs):
            raise OSError(errno.EIO, os.strerror(errno.EIO))

        monkeypatch.setattr(review_scratch, "ensure_private_root", fail)
        expected = review_scratch.USAGE
    else:
        def boom(*_args, **_kwargs):
            raise RuntimeError("boom")

        where = "ensure_private_root" if stop == "exit-5-before-its-warnings" else "refresh_session_marker_at"
        monkeypatch.setattr(review_scratch, where, boom)
        expected = review_scratch.INTERNAL_ERROR
    rc, out, err = run(capsys, *argv)
    assert rc == expected, err
    assert out == "", out
    assert root.is_dir() and not aside.exists(), err
    assert err.splitlines().count(warning) == 1, err


def test_a_recreated_marker_whose_time_update_fails_is_still_reported_recreated(tmp_path, monkeypatch):
    """A marker rewritten in full whose time update then fails stands: both the
    'cannot refresh' warning and the 'recreated' warning are given."""
    root = tmp_path / "pact-review-3f2a9c1e"
    root.mkdir(mode=0o700)
    real_utime = os.utime

    def failing_utime(path, *args, **kwargs):
        if isinstance(path, int):
            raise OSError(errno.EPERM, os.strerror(errno.EPERM))
        return real_utime(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "utime", failing_utime)
    warnings = []
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        review_scratch.refresh_session_marker_at(root_fd, str(root), "3f2a9c1e", warnings)
    finally:
        os.close(root_fd)
    assert (root / review_scratch.SESSION_MARKER).read_text() == "3f2a9c1e\n"
    assert any(item.startswith("review-scratch: warning: cannot refresh session marker") for item in warnings)
    assert review_scratch.marker_recreated_warning(str(root)) in warnings


def test_a_marker_whose_write_raises_is_not_reported_recreated(tmp_path, monkeypatch):
    """A new marker whose write raises is removed again: only the 'cannot refresh'
    warning is given, since the root still has no marker."""
    root = tmp_path / "pact-review-3f2a9c1e"
    root.mkdir(mode=0o700)

    def failing_write(_fd, _data):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    warnings = []
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with monkeypatch.context() as patched:
            patched.setattr(review_scratch.os, "write", failing_write)
            review_scratch.refresh_session_marker_at(root_fd, str(root), "3f2a9c1e", warnings)
    finally:
        os.close(root_fd)
    assert not (root / review_scratch.SESSION_MARKER).exists()
    assert len(warnings) == 1, warnings
    assert warnings[0].startswith("review-scratch: warning: cannot refresh session marker"), warnings


@pytest.mark.parametrize("after", ["/", '"', "'", ""])
def test_rebase_path_rebases_a_bare_path_before_a_separator_or_quote(after):
    """_rebase_path renames a bare mention of the old path followed by a slash, a
    double quote, a single quote (as an OSError quotes a file name) or the end,
    and never a longer sibling name."""
    text = f"/a/older and x /a/old{after}"
    assert review_scratch._rebase_path(text, "/a/old", "/b/new") == f"/a/older and x /b/new{after}"


def test_a_parsed_command_carries_no_repeat_flag_bookkeeping():
    """The repeat-flag check keeps its record of flags seen out of the namespace
    the commands read."""
    args = review_scratch.build_parser().parse_args(
        ["prune", "--root", "/tmp/pact-review-3f2a9c1e", "--session", "3f2a9c1e", "--keep", "0"]
    )
    assert "_given_flags" not in vars(args)


# A round some command started to delete is marked with its sticky bit, which no kill takes off.

TAG = "3f2a9c1e"
BEGUN = review_scratch.BEGIN_RECORD
WHOLE = [BEGUN, "clone", "clone/a", "clone/a/f", "clone/g", "report", "tmp", "tmp/t"]


def _tree(path):
    return sorted(os.path.relpath(os.path.join(at, name), path) for at, dirs, files in os.walk(path) for name in dirs + files)


def _marked(path):
    return bool(os.lstat(path).st_mode & stat.S_ISVTX)


def _whole_rounds(tmp_path, labels=("r01", "r02", "r03")):
    root, _marker = make_review_root(tmp_path, TAG)
    for number, label in enumerate(labels, 1):
        path = root / label
        path.mkdir(mode=0o700)
        for name in ("clone/a/f", "clone/g", "report", "tmp/t"):
            (path / name).parent.mkdir(parents=True, exist_ok=True)
            (path / name).write_text(label)
        _date(path, begun=1_000 * number, changed=1_000 * number)
    return root


def test_a_round_begin_keeps_that_another_command_removes_is_not_in_its_pruned(tmp_path, capsys, monkeypatch):
    root, real = _whole_rounds(tmp_path), review_scratch.measure_free

    def removed_meanwhile(*args):
        shutil.rmtree(root / "r02", ignore_errors=True)
        return real(*args)

    monkeypatch.setattr(review_scratch, "measure_free", removed_meanwhile)
    argv = ["--label", "r04", "--keep", "4", "--orphan-hours", "0", "--min-free-gb", "0"]
    rc, out, err = run(capsys, "begin", *_ARGS, str(root), *argv)
    assert rc == 0 and _rounds(root) == ["r01", "r03", "r04"] and json.loads(out)["pruned"] == [], (out, err)


def _date(path, begun=None, changed=None):
    if begun is not None:
        (path / BEGUN).touch(mode=0o600)
        os.utime(path / BEGUN, (begun, begun))
    if changed is not None:
        os.utime(path, (changed, changed))


def _each_step(limit):
    """0, 1, ... for a loop that breaks once its command ran to its end; running out fails."""
    yield from range(limit)
    pytest.fail(f"the command had not reached its end at step {limit}")


def _killed_at(step, work, calls=("unlink", "rmdir", "fchmod")):
    """Run work() in a forked child that dies, with no cleanup, at its step-th point,
    a point being just before or just after one of the os calls named. True when it
    died there, False when work ended first."""
    def child():
        left = [step]

        def point():
            if left[0] == 0:
                os._exit(9)
            left[0] -= 1

        def around(real):
            def call(*args, **kwargs):
                point()
                result = real(*args, **kwargs)
                point()
                return result
            return call

        for name in calls:
            setattr(os, name, around(getattr(os, name)))
        sys.stdout = sys.stderr = open(os.devnull, "w")
        try:
            work()
        except BaseException:
            os._exit(1)
        os._exit(0)

    process = multiprocessing.get_context("fork").Process(target=child, daemon=True)
    process.start()
    process.join(60)
    assert process.exitcode in (0, 9), process.exitcode
    return process.exitcode == 9


_ARGS = ("--session", TAG, "--root")


@pytest.mark.parametrize("killed", ["prune", "prune-then-begin", "begin", "end-oldest", "end-newest", "sweep"])
def test_a_round_a_killed_command_started_to_delete_never_displaces_a_whole_one(tmp_path, capsys, killed):
    """Whatever the instant a prune, begin or end dies, or the helper a sweep deletes an aside
    with (its rename and re-check are not run here), only that sweep can lose the root, no round
    the command was not to delete is touched, and the next prune --keep 1
    keeps the newest round nothing was removed from, whole, and removes every round
    a delete was started in. After its own killed run or a killed prune, begin keeps
    r03 beside its own round; r03 is whole each time there, so this does not show begin
    passing over a newer round a delete was started in."""
    # begin also clears the tmp of a round it keeps, which makes that round no less whole.
    begins = killed in ("begin", "prune-then-begin")
    whole_tree = [name for name in WHOLE if not begins or name != "tmp/t"]
    untouched = {"end-oldest": {"r02", "r03"}, "end-newest": {"r01", "r02"}, "sweep": set()}.get(killed, {"r03"})
    died = 0
    for step in _each_step(400):
        base = tmp_path / f"s{step}"
        base.mkdir()
        root = _whole_rounds(base)

        def work():
            if killed.startswith("prune"):
                review_scratch.main(["prune", *_ARGS, str(root), "--keep", "1"])
            elif killed == "begin":
                review_scratch.main(["begin", *_ARGS, str(root), "--label", "r04", "--keep", "2",
                                     "--orphan-hours", "0", "--min-free-gb", "0"])
            elif killed == "sweep":
                parent_fd = os.open(root.parent, os.O_RDONLY)
                fd = os.open(root, os.O_RDONLY)
                review_scratch.remove_pinned_tree(parent_fd, root.name, fd, str(root), [], touch=lambda: None)
            else:
                label = "r01" if killed == "end-oldest" else "r03"
                review_scratch.main(["end", *_ARGS, str(root), "--label", label])

        if not _killed_at(step, work):
            break
        died += 1
        if killed == "sweep" and not root.exists():
            continue
        found = {
            name: [entry for entry in _tree(root / name) if entry in whole_tree]
            for name in ("r01", "r02", "r03") if (root / name).exists()
        }
        for name, tree in found.items():
            # Only an emptied round's own rmdir needs no mark, and a mark alone removes nothing.
            assert tree == whole_tree or _marked(root / name), (step, name, tree)
        whole = [name for name in found if found[name] == whole_tree and not _marked(root / name)]
        assert untouched <= set(whole), (step, found)
        if begins:
            rc, _out, err = run(capsys, "begin", *_ARGS, str(root), "--label", "r04", "--keep", "2",
                                "--orphan-hours", "0", "--min-free-gb", "0")
            expected = ["r03", "r04"]
        else:
            rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "1")
            expected = whole[-1:]
        assert rc == review_scratch.OK, (step, err)
        assert sorted(p.name for p in root.iterdir() if p.name.startswith("r")) == expected, (step, err)
        assert not whole or [entry for entry in _tree(root / whole[-1]) if entry in whole_tree] == whole_tree, (step, err)
    assert died > 15, died


@pytest.mark.usefixtures("_owner_bits_back")
def test_a_killed_second_delete_never_takes_the_mark_off(tmp_path):
    """A round an earlier delete marked and emptied in part still carries the mark
    whatever the instant the prune finishing it dies, also just after that prune gave
    its owner the permissions the round lacks."""
    step = 0
    for step in _each_step(400):
        base = tmp_path / f"s{step}"
        base.mkdir()
        root = _whole_rounds(base)
        shutil.rmtree(root / "r03" / "clone")
        os.chmod(root / "r03", 0o1500)
        if not _killed_at(step, lambda: review_scratch.main(["prune", *_ARGS, str(root), "--keep", "1"])):
            break
        assert not (root / "r03").exists() or _marked(root / "r03"), step
        assert _tree(root / "r02") == WHOLE and not _marked(root / "r02"), step
    assert step > 20, step


def test_a_prune_run_while_another_deletes_an_older_round_keeps_the_newest(tmp_path, capsys, monkeypatch, no_root_lock):
    """A second prune --keep 1, a real process, that lists the root when the first has
    removed one entry of an older round keeps the newest whole round, as the first does.
    The begin records decide that here, not the mark on the older round."""
    _skip_where_an_open_directory_must_stay()
    root = _whole_rounds(tmp_path)
    real, ran = os.unlink, []

    def unlink(name, *args, **kwargs):
        real(name, *args, **kwargs)
        if name == "report" and not ran:
            ran.append(subprocess.run(
                [CHILD_PYTHON, "-B", review_scratch.__file__, "prune", *_ARGS, str(root), "--keep", "1"],
                capture_output=True, text=True, timeout=60,
            ))

    monkeypatch.setattr(os, "unlink", unlink)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "1")
    assert rc == review_scratch.OK and ran[0].returncode == review_scratch.OK, (err, ran[0].stderr)
    assert _tree(root / "r03") == WHOLE and not (root / "r01").exists() and not (root / "r02").exists(), err


@pytest.mark.parametrize("stuck", ["g", "every-file"])
def test_a_round_one_prune_could_not_fully_delete_is_not_kept_by_the_next(tmp_path, capsys, monkeypatch, stuck):
    """What an exit-4 prune leaves of a round is removed by the next prune, or fails
    again, and never takes the kept slot; it stays marked, also when not even its first
    removal worked."""
    root = _whole_rounds(tmp_path)
    real = os.unlink

    def unlink(name, *args, **kwargs):
        if stuck in (name, "every-file"):
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM), name)
        return real(name, *args, **kwargs)

    for fixed in (False, False, True):
        with monkeypatch.context() as mp:
            if not fixed:
                mp.setattr(os, "unlink", unlink)
            rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "1")
        assert rc == (review_scratch.OK if fixed else review_scratch.DELETE_FAILED), err
        assert " kept=r03 " in err and _tree(root / "r03") == WHOLE, err
        assert ("failed=" in err) is not fixed and (root / "r01").exists() is not fixed, err
        assert fixed or _marked(root / "r01"), err


def test_a_lane_begin_that_finds_its_round_partly_swept_says_it_recreated_it(tmp_path, capsys, monkeypatch):
    """Whatever the instant another session's sweep dies in a live round, the lane begin
    that brings the root back hands the lane out either whole, or empty but for a new
    tmp with the warning that has the round's reviewers told to rebuild."""
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")  # the begins here sweep nothing themselves
    lost = kept = 0
    for step in _each_step(400):
        parent = tmp_path / f"s{step}"
        parent.mkdir(mode=0o700)
        root = parent / f"pact-review-{TAG}"
        for lane in ((), ("--lane", "sec-x")):
            rc, _out, err = run(capsys, "begin", *_ARGS, str(root), "--label", "r01", "--min-free-gb", "0", *lane)
            assert rc == review_scratch.OK, err
        (root / "r01" / "sec-x" / "notes").write_text("live")
        whole = _tree(root / "r01")
        with monkeypatch.context() as mp:
            mp.setattr(review_scratch, "_now", lambda: NOW)  # a year on, so the root is idle
            died = _killed_at(step, lambda: review_scratch.main(
                ["sweep", "--session", OWN, "--parent", str(parent), "--orphan-hours", "96"]
            ))
            if not died:
                assert not root.exists()
                break
            mp.setattr(review_scratch, "_now", lambda: NOW + 2 * HOUR)  # the dead sweep's aside reads as idle
            rc, _out, err = run(
                capsys, "begin", *_ARGS, str(root), "--label", "r01", "--min-free-gb", "0", "--lane", "sec-x"
            )
        assert rc == review_scratch.OK, (step, err)
        intact = _tree(root / "r01") == whole
        assert intact is ("begin recreated it empty" not in err), (step, err)
        assert intact or _tree(root / "r01" / "sec-x") == ["tmp"], (step, err)
        assert not _marked(root / "r01"), step
        lost, kept = lost + (not intact), kept + intact
    assert lost > 5 and kept, (lost, kept)


@pytest.mark.parametrize("private", [True, False], ids=["private-root", "shared-root"])
@pytest.mark.parametrize("keep", ["0", "1"])
@pytest.mark.parametrize("kind", ["file", "directory"])
def test_a_round_name_gone_after_the_listing_keeps_nothing(tmp_path, capsys, monkeypatch, private, keep, kind):
    """A round-named file that vanishes between prune's listing and its type check, and
    a round that vanishes before its stat, are not in skipped= and do not keep the root."""
    root = _whole_rounds(tmp_path, labels=("r01",))
    if kind == "file":
        (root / "r99").write_text("x")
    else:
        (root / "r99").mkdir(mode=0o700)
    if not private:
        os.chmod(root, 0o755)
    real, real_scandir = review_scratch.scan_rounds, os.scandir

    def then_gone(*args, **kwargs):
        listed = real(*args, **kwargs)
        (root / "r99").unlink()
        return listed

    def gone_in_the_listing(fd):
        entries = real_scandir(fd)
        if not (root / "r99").exists():
            return entries
        listed = list(entries)
        (root / "r99").rmdir()
        return contextlib.nullcontext(listed)

    if kind == "file":
        monkeypatch.setattr(review_scratch, "scan_rounds", then_gone)
    else:
        monkeypatch.setattr(os, "scandir", gone_in_the_listing)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", keep)
    assert rc == review_scratch.OK and " skipped=-" in err and "r99" not in err, err
    assert root.exists() is (keep == "1"), err


@pytest.mark.parametrize("command", ["prune-1", "prune-0", "begin", "begin-r01"])
@pytest.mark.parametrize("act", ["link", "link-and-back", "write", "gone", "newest-renamed-onto-it"])
def test_a_name_changed_while_the_rounds_are_listed_takes_no_kept_slot(tmp_path, capsys, monkeypatch, command, act):
    """r01's name is taken by a link to a round begun later, or by the newest round, once its
    type was read: that entry neither ranks as r01 nor takes the newest round's slot. One
    changed is kept with a warning, one gone is passed over in silence, and prune --keep 0
    then removes the root. begin says nothing of a change to the round it is for."""
    root = _whole_rounds(tmp_path)
    old, saved, later = root / "r01", tmp_path / "saved", tmp_path / "later"
    later.mkdir()
    (later / BEGUN).touch()  # dated now, after every round
    real, done = review_scratch._round_rank, []

    def rank(fd, name, st):
        if name != "r01" or done:
            return real(fd, name, st)
        done.append(name)
        _past_a_ctime_tick()  # else the change can leave the ctime as it was listed
        if act == "write":
            (old / "new").touch()
        else:
            old.rename(saved)
        if act.startswith("link"):
            old.symlink_to(later)
        elif act == "newest-renamed-onto-it":
            (root / "r03").rename(old)
        found = real(fd, name, st)
        if act == "link-and-back":
            old.unlink()
            saved.rename(old)
        return found

    monkeypatch.setattr(review_scratch, "_round_rank", rank)
    keep_0, begins = command == "prune-0", command.startswith("begin")
    if begins:
        argv = _begin_argv(root, "r01" if command == "begin-r01" else "r04", "--keep", "2")
    else:
        argv = ["prune", *_ARGS, str(root), "--keep", command[-1]]
    rc, _out, err = run(capsys, *argv)
    if command == "begin-r01" and act == "link":
        assert done and rc == review_scratch.REFUSED and _rounds(root) == ["r01", "r02", "r03"], err
        assert err.splitlines()[-1] == (
            f"review-scratch: refused: target round is not a plain directory inside the root: {_q(old)}"
        ), err
        return
    assert done and rc == review_scratch.OK, err
    changed = act in ("link-and-back", "write", "newest-renamed-onto-it")
    line = f"review-scratch: warning: {'begin' if begins else 'prune'} kept {_q(old)}: it changed after "
    line += f"{'begin' if begins else 'prune'} listed the root{', so the root is kept' if keep_0 else ''}"
    assert err.splitlines().count(line) == (changed and command != "begin-r01"), err
    assert err.count("it changed after") == (changed and command != "begin-r01"), err
    not_a_round = f"review-scratch: warning: skipped {_q(old)}: not a directory"
    assert err.splitlines().count(not_a_round) == (act == "link" and not keep_0), err
    if act == "gone" and command != "begin-r01":
        assert _q(old) not in err, err
    newest = ["r01"] if act == "newest-renamed-onto-it" else ["r03"]
    if keep_0:
        assert root.exists() is changed and (not changed or _rounds(root) == ["r01"]), err
        assert (" root=left" if changed else " root=removed") in err and " kept=- " in err, err
    else:
        # The newest round's files are whole, wherever its name went.
        assert (root / newest[0] / "report").read_text() == "r03", err
        kept = "r02" if act == "newest-renamed-onto-it" else "r03"
        assert (root / kept).is_dir(), err
        if command == "prune-1":
            assert f" kept={kept} " in err and f" skipped={'-' if act == 'gone' else 'r01'}\n" in err, err
        else:
            assert " kept=2 " in err, err
    if act.startswith("link"):
        assert (later / BEGUN).is_file(), err


def _aside_of(root):
    aside = root.parent / f"{review_scratch.SWEEPING_PREFIX}{TAG}-424242-00000001"
    os.rename(root, aside)
    return aside


def _delete_aside(aside, touch=lambda: None):
    parent_fd = os.open(aside.parent, os.O_RDONLY)
    try:
        return review_scratch.remove_pinned_tree(
            parent_fd, aside.name, os.open(aside, os.O_RDONLY), str(aside), [], touch=touch
        )
    finally:
        os.close(parent_fd)


@pytest.mark.parametrize("back_out", ["renamed-back", "renamed-back-later", "renamed-back-at-the-mark", "mount-at-the-round", "mount-in-the-round", "first-removal-fails"])
def test_a_sweep_that_backs_out_leaves_a_whole_round_unmarked(tmp_path, monkeypatch, back_out):
    """A sweep's delete that stops before it removed anything from a round leaves it
    unmarked, since its root can be live again: a begin renames the aside back as the
    delete enters the round (its first, or one after a round it deleted) or just before
    the call that marks it, the round or
    its only entry is a mount point, or the first removal in it fails. Only the last
    two instants, the mark's own and the failed removal's, ever set the mark."""
    root = _whole_rounds(tmp_path, labels=("r01", "r02") if back_out == "renamed-back-later" else ("r01",))
    if back_out == "mount-in-the-round":
        shutil.rmtree(root / "r01" / "tmp")
        (root / "r01" / "report").unlink()
        (root / "r01" / BEGUN).unlink()
    before = _tree(root / "r01")
    aside = _aside_of(root)
    round_dir = [aside / "r01"]
    touches = []

    def touch():
        if back_out == "renamed-back" and not touches:
            touches.append(None)
            os.rename(aside, root)
            round_dir[0] = root / "r01"

    real_apart, real_unlink, real_scandir = review_scratch._other_mount, os.unlink, os.scandir
    real_fchmod, marks = os.fchmod, []

    def fchmod(fd, mode):
        if mode & stat.S_ISVTX:
            marks.append(os.fstat(fd).st_ino)
        if mode & stat.S_ISVTX and back_out == "renamed-back-at-the-mark":
            os.rename(aside, root)
            round_dir[0] = root / "r01"
        real_fchmod(fd, mode)

    def scandir(fd):
        # As the second round is listed, before its first removal and after its entry checks.
        left = [name for name in ("r01", "r02") if (aside / name).exists()]
        if len(left) == 1 and os.fstat(fd).st_ino == os.lstat(aside / left[0]).st_ino:
            os.rename(aside, root)
            round_dir[0] = root / left[0]
        return real_scandir(fd)
    mounted = {"mount-at-the-round": "r01", "mount-in-the-round": "clone"}.get(back_out)

    def other_mount(fd, *args):
        if mounted is not None and os.path.basename(os.readlink(f"/proc/self/fd/{fd}")) == mounted:
            return True
        return real_apart(fd, *args)

    def unlink(name, *args, **kwargs):
        if back_out == "first-removal-fails":
            raise OSError(errno.EIO, os.strerror(errno.EIO), name)
        return real_unlink(name, *args, **kwargs)

    if mounted is not None and not os.path.isdir("/proc/self/fd"):
        pytest.skip("needs /proc")
    with monkeypatch.context() as mp:
        mp.setattr(review_scratch, "_other_mount", other_mount)
        mp.setattr(os, "unlink", unlink)
        if back_out == "renamed-back-later":
            mp.setattr(os, "scandir", scandir)
        mp.setattr(os, "fchmod", fchmod)
        failures = _delete_aside(aside, touch)
    assert failures, "the delete was meant to back out"
    assert _tree(round_dir[0]) == before and not _marked(round_dir[0]), failures
    set_at = ("renamed-back-at-the-mark", "first-removal-fails")
    assert (os.lstat(round_dir[0]).st_ino in marks) == (back_out in set_at), marks


def test_a_sweep_leaves_the_mark_when_another_delete_took_the_first_entry(tmp_path, monkeypatch):
    """The round lost an entry, so a sweep that then stops does not take its mark off,
    though it removed nothing itself."""
    aside, real, taken = _aside_of(_whole_rounds(tmp_path, labels=("r01",))), os.unlink, []

    def unlink(name, *args, **kwargs):
        if taken:
            raise OSError(errno.EIO, os.strerror(errno.EIO), name)
        taken.append(name)
        real(name, *args, **kwargs)
        real(name, *args, **kwargs)  # this delete's own try finds it gone

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", unlink)
        failures = _delete_aside(aside)
    assert failures and _tree(aside / "r01") != WHOLE and _marked(aside / "r01"), failures


def _marked_round_line(path):
    return (
        f"review-scratch: warning: sweep removed nothing from round {_q(path)} but left it marked as being deleted, "
        "because an entry of it vanished first or the mark could not be taken off: the round may be whole, and its "
        "session's next begin or prune removes it, so first copy what is still needed out of it to a place outside any review root"
    )


@pytest.mark.parametrize("case", [
    "vanished", "vanished-in-a-subdirectory", "vanished-in-two-rounds", "vanished-and-root-taken",
    "vanished-and-taken-back", "nothing-vanished", "vanished-then-removed-one", "vanished-in-a-marked-round",
    "vanished-and-round-gone", "mark-stuck-after-a-failed-removal", "mark-stuck-after-a-check",
])
def test_a_sweep_names_a_round_it_left_marked_though_it_removed_nothing(tmp_path, capsys, monkeypatch, case):
    """The first entry of a round goes just before the sweep's own first removal, and every other removal
    in it fails. The live session or another delete may have removed it, so the mark stays and one line says
    where the round now is. So it does when nothing vanished but the mark cannot be taken off, after a failed
    removal or after the check that finds the root taken back as the mark is set. No line for a round nothing vanished from (its mark comes off), one the sweep
    removed something from, one marked before, or one gone in the end."""
    root = _whole_rounds(tmp_path, labels=("r01", "r02") if case in ("vanished-in-two-rounds", "vanished-and-round-gone") else ("r01",))
    if case == "vanished-in-a-subdirectory":
        shutil.rmtree(root / "r01" / "tmp")
        (root / "r01" / "report").unlink()
        (root / "r01" / BEGUN).unlink()
    if case == "vanished-in-a-marked-round":
        os.chmod(root / "r01", 0o1700)
    real_unlink, real_rmdir, real_fchmod, calls = os.unlink, os.rmdir, os.fchmod, {}
    stuck = case.startswith("mark-stuck")

    def fchmod(fd, mode):
        found = inside(fd)
        if found is not None and stuck and not mode & stat.S_ISVTX and os.fstat(fd).st_mode & stat.S_ISVTX:
            calls["stuck"] = True
            raise OSError(errno.EROFS, os.strerror(errno.EROFS))
        real_fchmod(fd, mode)
        if found is not None and case == "mark-stuck-after-a-check" and mode & stat.S_ISVTX:
            os.rename(found[0], root)

    def inside(dir_fd):
        """The round dir_fd is in or at, as (aside or root, label), else None."""
        at = Path(os.readlink(f"/proc/self/fd/{dir_fd}")) if dir_fd is not None else tmp_path
        for path in (at, *at.parents):
            if path.name in ("r01", "r02"):
                return path.parent, path.name
        return None

    def unlink(name, *args, dir_fd=None, **kwargs):
        found = inside(dir_fd)
        if found is None:
            return real_unlink(name, *args, dir_fd=dir_fd, **kwargs)
        base, label = found
        calls[label] = calls.get(label, 0) + 1
        if case == "vanished-and-round-gone" and label == "r02":
            raise OSError(errno.EIO, os.strerror(errno.EIO), name)  # so that the sweep fails
        if calls[label] == 1 and case != "nothing-vanished" and not stuck:
            if case == "vanished-and-root-taken":
                root.mkdir(mode=0o700)
            real_unlink(name, dir_fd=dir_fd)
            return real_unlink(name, dir_fd=dir_fd)
        if calls[label] == 2 and case == "vanished-then-removed-one":
            return real_unlink(name, dir_fd=dir_fd)
        if calls[label] == 2 and case == "vanished-and-taken-back":
            os.rename(base, root)
        if calls[label] == 2 and case == "vanished-and-round-gone":
            with monkeypatch.context() as mp:
                mp.setattr(os, "unlink", real_unlink)
                mp.setattr(os, "rmdir", real_rmdir)
                shutil.rmtree(base / label)
        raise OSError(errno.EIO, os.strerror(errno.EIO), name)

    def rmdir(name, *args, dir_fd=None, **kwargs):
        if inside(dir_fd) is not None or name in ("r01", "r02"):
            raise OSError(errno.EIO, os.strerror(errno.EIO), name)
        return real_rmdir(name, *args, dir_fd=dir_fd, **kwargs)

    if not os.path.isdir("/proc/self/fd"):
        pytest.skip("needs /proc")
    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", unlink)
        mp.setattr(os, "rmdir", rmdir)
        mp.setattr(os, "fchmod", fchmod)
        mp.setattr(review_scratch, "_now", lambda: time.time() + 200 * HOUR)
        _rc, _out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(tmp_path), "--orphan-hours", "24")
    assert calls and ("stuck" in calls) == stuck, err
    assert ("sweep gave up on" in err) == (case in ("vanished-and-taken-back", "mark-stuck-after-a-check")), err
    asides = [path for path in tmp_path.iterdir() if path.name.startswith(review_scratch.SWEEPING_PREFIX)]
    assert len(asides) == (case == "vanished-and-root-taken"), err
    at = asides[0] if asides else root
    warned = {"vanished-in-two-rounds": ["r01", "r02"]}.get(case, ["r01"])
    if case in ("nothing-vanished", "vanished-then-removed-one", "vanished-in-a-marked-round", "vanished-and-round-gone"):
        warned = []
    lines = [line for line in err.splitlines() if "sweep removed nothing from round" in line]
    assert lines == [_marked_round_line(at / label) for label in warned], err
    if case == "vanished-and-round-gone":
        assert not (at / "r01").exists() and (at / "r02").exists(), err
        return
    assert _marked(at / "r01") == (case != "nothing-vanished"), err
    if not asides:
        rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "99")
        assert rc == review_scratch.OK and (root / "r01").exists() == (case == "nothing-vanished"), err


@pytest.mark.parametrize("stops", ["removal", "check"])
def test_a_mark_that_cannot_be_taken_off_never_replaces_the_first_error(tmp_path, monkeypatch, stops):
    root = _whole_rounds(tmp_path, labels=("r01",))
    real_fchmod, failures, left_marked, fd = os.fchmod, [], {}, os.open(root, os.O_RDONLY)

    def fchmod(at, mode):
        if not mode & stat.S_ISVTX and os.fstat(at).st_mode & stat.S_ISVTX:
            raise OSError(errno.EROFS, os.strerror(errno.EROFS))
        real_fchmod(at, mode)

    def guard():
        if stops == "check" and _marked(root / "r01"):
            raise review_scratch._AsideMoved("aside")

    def fail(name, **_kwargs):
        raise OSError(errno.EIO, os.strerror(errno.EIO), name)

    monkeypatch.setattr(os, "fchmod", fchmod)
    monkeypatch.setattr(os, "unlink", fail)
    monkeypatch.setattr(os, "rmdir", fail)
    try:
        with pytest.raises(review_scratch._AsideMoved) if stops == "check" else contextlib.nullcontext():
            review_scratch.clear_dir_fd(
                fd, str(root), failures, [], keep=review_scratch.SESSION_MARKER, guard=guard, rounds="children",
                left_marked=left_marked,
            )
    finally:
        os.close(fd)
    assert _marked(root / "r01") and list(left_marked) == ["r01"]
    assert {item.errno for item in failures} == (set() if stops == "check" else {errno.EIO}), failures


@pytest.mark.parametrize("closing", ["root", "parent"])
def test_a_failed_close_keeps_the_reason_a_left_root_stays(tmp_path, monkeypatch, closing):
    root, marker = make_review_root(tmp_path, TAG)
    if closing == "root":
        marker.write_text("0a1b2c3d\n", encoding="utf-8")
    else:
        monkeypatch.setattr(review_scratch, "_other_mount", lambda *_args: True)
    expected = review_scratch.left_root_warning(str(root), None)
    assert "without judging it" in expected
    failing, real, failed = os.stat(root if closing == "root" else tmp_path), os.close, []

    def close(fd):
        same = os.path.samestat(os.fstat(fd), failing)
        real(fd)
        if same:
            failed.append(fd)
            raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr(os, "close", close)
    assert review_scratch.left_root_warning(str(root), None) == expected and failed


@pytest.mark.parametrize("first", ["file", "empty-directory"])
def test_a_sweep_marks_a_round_put_in_late_before_its_first_removal(tmp_path, monkeypatch, first):
    """A round made in the aside once the sweep has listed it is deleted by a second pass,
    which marks it too, whatever kind of entry goes first."""
    aside = _aside_of(_whole_rounds(tmp_path, labels=("r01",)))
    late, marks = aside / "r02", []

    def around(real):
        def call(name, *args, **kwargs):
            real(name, *args, **kwargs)
            if late.exists():
                marks.append(_marked(late))
            elif name == "r01":
                late.mkdir(mode=0o700)
                (late / "a").touch() if first == "file" else (late / "a").mkdir()
        return call

    with monkeypatch.context() as mp:
        for name in ("unlink", "rmdir"):
            mp.setattr(os, name, around(getattr(os, name)))
        failures = _delete_aside(aside)
    assert failures == [] and not aside.exists() and marks == [True], (failures, marks)


def _refuse_the_mark(monkeypatch):
    real = os.fchmod

    def fchmod(fd, mode):
        if mode & stat.S_ISVTX and os.fstat(fd).st_ino == refused[0]:
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
        return real(fd, mode)

    refused = []
    monkeypatch.setattr(os, "fchmod", fchmod)
    return refused


@pytest.mark.parametrize("holds", ["whole", "empty-tmp"])
@pytest.mark.parametrize("command", ["prune", "end", "sweep"])
def test_a_round_that_cannot_be_marked_loses_nothing_and_is_reported(tmp_path, capsys, monkeypatch, command, holds):
    """When the mark cannot be set, nothing in that round is removed and it is
    reported as failed; the other rounds still go. A round that holds only an empty
    tmp is first marked after its tmp was entered, not while the round is listed."""
    root, tree = _whole_rounds(tmp_path), WHOLE
    if holds == "empty-tmp":
        shutil.rmtree(root / "r01")
        (root / "r01" / "tmp").mkdir(mode=0o700, parents=True)
        _date(root / "r01", changed=1_000)
        tree = ["tmp"]
    refused = _refuse_the_mark(monkeypatch)
    refused.append(os.lstat(root / "r01").st_ino)
    if command == "sweep":
        aside = _aside_of(root)
        failures = _delete_aside(aside)
        assert [item[0] for item in failures] == [str(aside / "r01")] and "Operation not permitted" in failures[0][1]
        assert sorted(os.listdir(aside)) == [review_scratch.SESSION_MARKER, "r01"]
        assert _tree(aside / "r01") == tree
        return
    argv = ["--keep", "1"] if command == "prune" else ["--label", "r01"]
    rc, _out, err = run(capsys, command, *_ARGS, str(root), *argv)
    assert rc == review_scratch.DELETE_FAILED and f"failed={_q(root / 'r01')}: \"PermissionError: " in err, err
    assert _tree(root / "r01") == tree
    assert (root / "r02").exists() is (command == "end")


@pytest.mark.parametrize("command, begun", [
    ("end", False), ("prune", False), ("begin", False), ("prune", True), ("begin", True),
], ids=["end-unmarkable", "prune-unmarkable", "begin-unmarkable", "prune-begun-again", "begin-begun-again"])
def test_a_round_another_command_empties_as_its_delete_gives_up_is_kept(
    tmp_path, capsys, monkeypatch, no_root_lock, command, begun
):
    """A delete that removes nothing from a round, since neither try could mark it or since
    a begin recorded itself in it just after the mark, leaves the round there though
    another command has emptied it by then."""
    root = _whole_rounds(tmp_path)
    r01, inode = root / "r01", os.lstat(root / "r01").st_ino
    real, marks = os.fchmod, []

    def empty():
        for path in r01.iterdir():
            shutil.rmtree(path) if path.is_dir() else path.unlink()

    def fchmod(fd, mode):
        if os.fstat(fd).st_ino != inode:
            return real(fd, mode)
        marks.append(bool(mode & stat.S_ISVTX))
        if not begun:
            if len(marks) == 2:
                empty()
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        if not marks[-1]:
            empty()
        real(fd, mode)
        if marks[-1]:
            os.utime(r01 / BEGUN, (time.time(), time.time()))

    with monkeypatch.context() as mp:
        mp.setattr(os, "fchmod", fchmod)
        rc, _out, err = run(capsys, *_COMMANDS[command](root))
    assert marks == ([True, False] if begun else [True, True]) and r01.is_dir() and _tree(r01) == [], (marks, err)
    if begun:
        assert rc == review_scratch.OK and f"{command} kept {_q(r01)}: it changed after" in err, err
    else:
        assert rc == review_scratch.DELETE_FAILED and f"failed={_q(r01)}: " in err, err


@pytest.mark.parametrize("mode", [0o1700, 0o1500], ids=["owner-bits-set", "owner-write-missing"])
def test_a_delete_that_enters_a_marked_round_keeps_its_mark(tmp_path, mode):
    """A sweep that enters a round an earlier delete marked, and stops there, leaves
    the mark, also when it gives the round the owner write bit it lacks."""
    root = _whole_rounds(tmp_path, labels=("r01",))
    os.chmod(root / "r01", mode)
    aside = _aside_of(root)
    _delete_aside(aside, touch=lambda: aside.exists() and os.rename(aside, root))
    assert stat.S_IMODE(os.lstat(root / "r01").st_mode) == 0o1700 and _tree(root / "r01") == WHOLE


@needs_non_root
@pytest.mark.parametrize("repair", ["o-path", "no-follow-chmod", "plain-chmod"])
def test_no_repair_chmod_clears_a_rounds_mark(tmp_path, monkeypatch, repair):
    """The repair of an unreadable round, begin's owner-only chmod of a child, and the
    mode a kept round gets back all leave a deletion mark set."""
    if repair != "o-path":
        monkeypatch.delattr(os, "O_PATH", raising=False)
        real_chmod = os.chmod

        def chmod(path, mode, *, dir_fd=None, follow_symlinks=True):
            assert follow_symlinks is (repair == "plain-chmod")
            real_chmod(path, mode, dir_fd=dir_fd)

        monkeypatch.setattr(os, "chmod", chmod)
        if repair == "no-follow-chmod":
            monkeypatch.setattr(os, "supports_follow_symlinks", os.supports_follow_symlinks | {chmod})
    root = _whole_rounds(tmp_path, labels=("r01",))
    root_fd = os.open(root, os.O_RDONLY)
    try:
        def begins(fd, name):
            return review_scratch.ensure_private_child(fd, name, "shown")[0]

        # 0o1750 needs no repair to open, so begin's own chmod is what changes it.
        for opened, mode in ((review_scratch.open_dir_at, 0o1000), (begins, 0o1000), (begins, 0o1750)):
            os.chmod(root / "r01", mode, follow_symlinks=repair != "no-follow-chmod")
            fd = opened(root_fd, "r01")
            assert stat.S_IMODE(os.fstat(fd).st_mode) == 0o1700
            review_scratch._restore_mode(fd, 0o500)
            assert stat.S_IMODE(os.fstat(fd).st_mode) == 0o1500
            os.close(fd)
    finally:
        os.close(root_fd)
        os.chmod(root / "r01", 0o700, follow_symlinks=repair != "no-follow-chmod")  # so pytest can remove it


def _begin(capsys, root, *argv):
    return run(capsys, "begin", *_ARGS, str(root), "--label", "r01", "--orphan-hours", "0", "--min-free-gb", "0", *argv)


def test_begin_removes_what_is_left_of_its_round_and_makes_it_afresh(tmp_path, capsys):
    """begin on a label whose delete was cut short removes the remains, whatever they
    hold at the names it uses, names them in pruned= and makes an empty round."""
    root = _whole_rounds(tmp_path)
    shutil.rmtree(root / "r01" / "tmp")
    (root / "r01" / "tmp").write_text("a file")
    os.chmod(root / "r01", 0o1700)
    rc, out, err = _begin(capsys, root, "--keep", "3")
    assert rc == review_scratch.OK, err
    assert json.loads(out)["pruned"] == [str(root / "r01")] and " kept=3 pruned=1 " in err, err
    assert _tree(root / "r01") == [BEGUN, "tmp"] and not _marked(root / "r01")


@pytest.mark.parametrize("argv, named", [
    (["prune", "--keep", "99"], "prune"), (["prune", "--keep", "0"], None),
    (["begin", "--label", "r04", "--keep", "99"], "begin"), (["begin", "--label", "r03", "--keep", "99"], "begin"),
    (["begin", "--label", "r03", "--keep", "99", "--lane", "sec-x"], None),
    (["begin", "--label", "r02", "--keep", "99", "--lane", "sec-x"], "begin"),
], ids=["prune", "prune-keep-0", "begin", "begin-that-round", "lane-begin-that-round", "lane-begin-another-round"])
def test_a_round_removed_because_something_set_its_sticky_bit_is_named(tmp_path, capsys, argv, named):
    """The newest round, whole, with mode 1777, goes whatever --keep says, and one line says why,
    unless --keep 0 removes every round or the --lane begin's own warning says it."""
    root = _whole_rounds(tmp_path)
    os.chmod(root / "r03", 0o1777)
    more = ["--orphan-hours", "0"] if argv[0] == "begin" and "--lane" not in argv else []
    more += ["--min-free-gb", "0"] if argv[0] == "begin" else []
    root.chmod(0o700)
    rc, _out, err = run(capsys, argv[0], *_ARGS, str(root), *argv[1:], *more)
    assert rc == review_scratch.OK and not (root / "r03" / "report").exists(), err
    line = (
        f"review-scratch: warning: {named} removed {_q(root / 'r03')}: it was marked as being deleted (its sticky bit was "
        "set), so --keep did not count it"
    )
    assert [text for text in err.splitlines() if " removed " in text and "sticky" in text] == [line] * bool(named), err
    assert err.count("round r03 was marked as being deleted, so begin removed") == ("--lane" in argv and "r03" in argv), err


def test_begin_refuses_a_partly_deleted_round_it_cannot_remove(tmp_path, capsys, monkeypatch):
    """Remains begin cannot remove are never handed out as a usable round."""
    root = _whole_rounds(tmp_path)
    os.chmod(root / "r01", 0o1700)
    real = os.unlink

    def unlink(name, *args, **kwargs):
        if name == "report":
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM), name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(os, "rmdir", lambda *_args, **_kwargs: _raise_eperm())
    rc, out, err = _begin(capsys, root, "--keep", "3")
    assert rc == review_scratch.REFUSED and out == "", err
    assert f"refused: round {_q(root / 'r01')} is partly deleted and could not be removed, so it is not used again" in err
    assert "; pruned=-; failed=" in err and _marked(root / "r01"), err
    assert _tree(root / "r02") == _tree(root / "r03") == WHOLE


@pytest.mark.parametrize("place", ["here", "gone", "replaced"])
def test_begin_refusing_a_partly_deleted_round_says_when_its_root_moved(tmp_path, capsys, monkeypatch, place):
    """A root moved aside or replaced while begin tries to remove the remains gets one
    warning beside the refusal; one that stayed gets none."""
    root = _whole_rounds(tmp_path)
    os.chmod(root / "r01", 0o1700)
    moved = []

    def unlink(_name, *_args, **_kwargs):
        if place != "here" and not moved:
            moved.append(os.rename(root, tmp_path / "aside"))
            if place == "replaced":
                root.mkdir(mode=0o700)
        _raise_eperm()

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", unlink)
        rc, out, err = _begin(capsys, root, "--keep", "3")
    assert rc == review_scratch.REFUSED and out == "" and "is partly deleted and could not be removed" in err, err
    before, refusal = err.split("review-scratch: refused: ")
    assert before.splitlines().count(_moved_since("begin", root)) == (place != "here"), err
    assert "root moved" not in refusal and " during the begin command" not in err, err


def test_end_reports_a_failed_removal_when_its_root_cannot_be_read_after_it(tmp_path, capsys, monkeypatch):
    """The root is read before the delete, so an fstat of it that fails after a failed
    delete leaves the leftover named (exit 4), not an exit 5 that names nothing."""
    root = _whole_rounds(tmp_path)
    root_ino = root.stat().st_ino
    real_fstat, real_remove, after = os.fstat, review_scratch.safe_remove_at, []

    def fstat(fd):
        st = real_fstat(fd)
        if after and st.st_ino == root_ino:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return st

    def remove(*args, **kwargs):
        failures = real_remove(*args, **kwargs)
        after.append(True)
        return failures

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", lambda *_args, **_kwargs: _raise_eperm())
        mp.setattr(os, "fstat", fstat)
        mp.setattr(review_scratch, "safe_remove_at", remove)
        rc, _out, err = run(capsys, "end", *_ARGS, str(root), "--label", "r01")
    assert after and rc == review_scratch.DELETE_FAILED, err
    assert f" left={_q(root / 'r01')}; failed=" in err and f"failed={_q(root / 'r01' / 'report')}: " in err, err


def test_begin_names_a_partly_deleted_round_when_its_root_cannot_be_read_after_the_removal(tmp_path, capsys, monkeypatch):
    """begin too reads the root before the removal: the refusal (exit 2) names the round it
    could not remove, not an exit 5 for the fstat that fails after it."""
    root = _whole_rounds(tmp_path)
    os.chmod(root / "r01", 0o1700)
    root_ino = root.stat().st_ino
    real_fstat, real_remove, after = os.fstat, review_scratch.remove_listed_rounds, []

    def fstat(fd):
        st = real_fstat(fd)
        if after and st.st_ino == root_ino:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return st

    def remove(*args, **kwargs):
        result = real_remove(*args, **kwargs)
        after.append(True)
        return result

    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", lambda *_args, **_kwargs: _raise_eperm())
        mp.setattr(os, "fstat", fstat)
        mp.setattr(review_scratch, "remove_listed_rounds", remove)
        rc, _out, err = _begin(capsys, root, "--keep", "3")
    assert after and rc == review_scratch.REFUSED, err
    assert f"round {_q(root / 'r01')} is partly deleted and could not be removed" in err, err


_THREE_REMOVALS = pytest.mark.parametrize("argv", [
    ("prune", "--keep", "0"), ("prune", "--keep", "1"),
    ("begin", "--label", "r04", "--keep", "1", "--orphan-hours", "0", "--min-free-gb", "0"),
], ids=["prune-0", "prune-1", "begin"])


@_THREE_REMOVALS
def test_a_round_its_own_delete_started_is_a_failure_when_its_state_cannot_be_read(tmp_path, capsys, monkeypatch, argv):
    """A first try that removed part of a round, and whose closing fstat fails, leaves
    the retry a round that changed since it was listed. It carries this delete's mark,
    so it is named in failed= (exit 4), never as a round kept whole."""
    root = _whole_rounds(tmp_path)
    r01 = root / "r01"
    ino, real_fstat, real_unlink, real_clear, real_close = r01.stat().st_ino, os.fstat, os.unlink, review_scratch.clear_dir_fd, os.close
    blind, failed = [], []

    def unlink(name, *args, dir_fd=None, **kwargs):
        if name == "report" and dir_fd is not None and real_fstat(dir_fd).st_ino == ino:
            _raise_eperm()
        return real_unlink(name, *args, dir_fd=dir_fd, **kwargs)

    def clear_dir_fd(fd, *args, **kwargs):
        first = not failed and real_fstat(fd).st_ino == ino
        try:
            return real_clear(fd, *args, **kwargs)
        finally:
            if first:
                blind.append(fd)

    def fstat(fd):
        if fd in blind:
            failed.append(fd)
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return real_fstat(fd)

    def close(fd):
        blind[:] = [item for item in blind if item != fd]
        real_close(fd)

    _past_a_ctime_tick()  # so the delete's ctime differs from the listing's
    with monkeypatch.context() as mp:
        mp.setattr(os, "unlink", unlink)
        mp.setattr(os, "fstat", fstat)
        mp.setattr(os, "close", close)
        mp.setattr(review_scratch, "clear_dir_fd", clear_dir_fd)
        rc, _out, err = run(capsys, argv[0], *_ARGS, str(root), *argv[1:])
    assert failed and _marked(r01) and _tree(r01) != WHOLE, (failed, err)
    assert rc == review_scratch.DELETE_FAILED and f"failed={_q(r01)}: " in err, err
    assert f"{argv[0]} kept {_q(r01)}" not in err, err


@_THREE_REMOVALS
def test_a_round_begun_again_after_a_try_that_removed_nothing_is_kept(tmp_path, capsys, monkeypatch, argv):
    """A first try that could not set its mark removed nothing: a round begun again
    before the retry is whole, so it is kept with the changed-round warning, not failed."""
    root = _whole_rounds(tmp_path)
    r01 = root / "r01"
    ino, real_fchmod, real_remove = r01.stat().st_ino, os.fchmod, review_scratch._remove_tree_at
    refused = []

    def fchmod(fd, mode):
        if mode & stat.S_ISVTX and os.fstat(fd).st_ino == ino:
            refused.append(fd)
            _raise_eperm()
        return real_fchmod(fd, mode)

    def remove_tree_at(parent_fd, name, *args, **kwargs):
        try:
            return real_remove(parent_fd, name, *args, **kwargs)
        finally:
            if name == "r01" and len(refused) == 1:
                (r01 / "LIVE-WORK").write_text("x", encoding="utf-8")
                os.utime(r01 / BEGUN, (time.time(), time.time()))

    _past_a_ctime_tick()  # so the write's ctime differs from the listing's
    with monkeypatch.context() as mp:
        mp.setattr(os, "fchmod", fchmod)
        mp.setattr(review_scratch, "_remove_tree_at", remove_tree_at)
        rc, _out, err = run(capsys, argv[0], *_ARGS, str(root), *argv[1:])
    assert len(refused) == 1 and (r01 / "LIVE-WORK").is_file() and not _marked(r01), err
    assert rc == review_scratch.OK and "failed=" not in err, err
    assert f"{argv[0]} kept {_q(r01)}: it changed after {argv[0]} listed the root" in err, err


def _raise_eperm():
    raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))


def test_begin_refused_for_another_reason_leaves_a_partly_deleted_round_as_it_is(tmp_path, capsys, monkeypatch):
    """begin checks that its root has not moved before it removes the round's remains,
    so a refusal there leaves them as they are."""
    root = _whole_rounds(tmp_path)
    os.chmod(root / "r01", 0o1700)

    def moved(*_args, **_kwargs):
        raise review_scratch.Refusal("root moved")

    monkeypatch.setattr(review_scratch, "ensure_root_at_path", moved)
    rc, _out, err = _begin(capsys, root)
    assert rc == review_scratch.REFUSED and _tree(root / "r01") == WHOLE and _marked(root / "r01"), err


@pytest.mark.parametrize("mode", [0o700, 0o750], ids=["private", "group-readable"])
def test_begin_refuses_a_round_another_command_starts_to_delete_after_its_check(tmp_path, capsys, monkeypatch, mode):
    """A delete of the target started after begin judged it is seen on the opened round,
    also when begin takes a group permission off that round as it opens it."""
    root = _whole_rounds(tmp_path)
    os.chmod(root / "r01", mode)
    real = review_scratch.ensure_private_child

    def racing(parent_fd, name, display_path):
        if name == "r01":
            os.chmod(root / "r01", stat.S_ISVTX | mode)
        return real(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", racing)
    rc, out, err = _begin(capsys, root, "--keep", "3")
    assert rc == review_scratch.REFUSED and out == "" and "another command started to delete this round" in err, err
    assert _marked(root / "r01")


@pytest.mark.parametrize("command", ["prune", "begin"])
def test_entries_vanishing_under_a_finished_delete_are_no_errors(tmp_path, capsys, monkeypatch, command):
    """Another command still deleting a marked round can take each entry first."""
    root = _whole_rounds(tmp_path)
    os.chmod(root / "r02", 0o1700)

    def taken_first(real):
        def call(name, *args, **kwargs):
            real(name, *args, **kwargs)
            return real(name, *args, **kwargs)  # already gone: FileNotFoundError
        return call

    for name in ("unlink", "rmdir"):
        monkeypatch.setattr(os, name, taken_first(getattr(os, name)))
    argv = ["--keep", "2"] if command == "prune" else ["--label", "r04", "--keep", "3", "--orphan-hours", "0", "--min-free-gb", "0"]
    rc, _out, err = run(capsys, command, *_ARGS, str(root), *argv)
    assert rc == review_scratch.OK and "failed=" not in err, err
    assert not (root / "r02").exists() and (root / "r01").exists() and (root / "r03").exists()


@pytest.mark.parametrize("command", ["prune", "prune-two", "begin"])
@pytest.mark.parametrize("other", ["started", "finished", "reviewer"])
def test_another_delete_of_a_round_just_before_this_ones_first_open_is_no_error(
    tmp_path, capsys, monkeypatch, command, other
):
    """A round another command starts to delete between this command's check and its
    first open is kept with a warning, and one it finished counts as pruned, both
    exit 0; a reviewer's change in that window still fails as before. So too when this
    command has opened another round it removes before it ('two')."""
    if other == "finished":
        _skip_where_an_open_directory_must_stay()
    command, _, two = command.partition("-")
    root = _whole_rounds(tmp_path)
    real = review_scratch._holds_listed

    def then_other(root_fd, label, *args):
        held = real(root_fd, label, *args)
        if label == "r01":
            _past_a_ctime_tick()  # so its ctime differs from the listing's
            if other == "started":
                os.chmod(root / label, 0o1700)
            elif other == "finished":
                shutil.rmtree(root / label)
            else:
                (root / label / "new").write_text("x")
        return held

    monkeypatch.setattr(review_scratch, "_holds_listed", then_other)
    argv = ["--keep", "1" if two else "2"] if command == "prune" else [
        "--label", "r04", "--keep", "3", "--orphan-hours", "0", "--min-free-gb", "0"
    ]
    rc, out, err = run(capsys, command, *_ARGS, str(root), *argv)
    if other == "reviewer":
        assert rc == review_scratch.DELETE_FAILED and f"failed={_q(root / 'r01')}: " in err, err
        assert (root / "r01" / "new").exists() and not _marked(root / "r01")
        return
    assert rc == review_scratch.OK and "failed=" not in err, err
    assert (f"{command} kept {_q(root / 'r01')}: it changed after" in err) is (other == "started"), err
    assert (root / "r01").exists() is (other == "started")
    if command == "begin":
        pruned = {os.path.basename(path) for path in json.loads(out)["pruned"]}
    else:
        pruned = set(re.findall(r"r\d\d", err.partition(" pruned=")[2].partition(" ")[0]))
    assert pruned == ({"r01"} if other == "finished" else set()) | ({"r02"} if two else set()), (out, err)


@pytest.mark.parametrize(
    ("ending", "label", "stuck", "finished_at", "code", "pruned"),
    [
        ("created", "r04", ["r01"], "write_begin_record", 0, ["r01"]),
        ("target", "r01", ["r01"], "release_pins", 0, ["r01"]),
        ("target-stays", "r01", ["r02"], "release_pins", 2, ["r02"]),
        ("unmeasured", "r04", ["r01"], "clear_tmp", 3, ["r01"]),
        ("low", "r04", ["r01", "r03"], "release_pins", 3, ["r01", "r02", "r03"]),
        ("creation-fails", "r04", ["r01"], "write_begin_record", 1, ["r01"]),
        ("stops", "r04", ["r01"], "release_pins", 5, ["r01"]),
    ],
)
def test_begin_counts_a_round_another_delete_finished_after_its_own_try_failed_as_pruned(
    tmp_path, capsys, monkeypatch, ending, label, stuck, finished_at, code, pruned
):
    """begin's removal of a round fails while another command deletes it; that delete
    finishes before begin reports, so on every exit the round is in pruned= and not in
    failed=, and a target round removed so is made again."""
    root = _whole_rounds(tmp_path)
    for name in {"target": ["r01"], "target-stays": ["r01", "r02"]}.get(ending, []):
        os.chmod(root / name, 0o1700)  # a delete of it was started
    failing = [*stuck, *(["r01"] if ending == "target-stays" else [])]
    tried, real_rmdir, real_step = [], os.rmdir, getattr(review_scratch, finished_at)

    def rmdir(name, **kwargs):
        if name in failing:
            tried.append(name)
            _raise_eperm()
        return real_rmdir(name, **kwargs)

    def step(*args, **kwargs):
        for name in [name for name in stuck if name in tried and name not in done]:
            done.append(name)
            real_rmdir(root / name)  # the other delete ends
        if ending == "creation-fails":
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        if ending == "stops":
            raise RuntimeError("boom")
        return real_step(*args, **kwargs)

    done = []
    monkeypatch.setattr(os, "rmdir", rmdir)
    monkeypatch.setattr(review_scratch, finished_at, step)
    if ending in ("unmeasured", "low"):
        monkeypatch.setattr(
            review_scratch, "measure_free", lambda _path: 0 if ending == "low" else _raise_eperm()
        )
    rc, out, err = run(
        capsys, "begin", *_ARGS, str(root), "--label", label, "--keep", "3", "--orphan-hours", "0",
        "--min-free-gb", "15" if code == 3 else "0",
    )
    assert rc == code and done == stuck, err
    if code == 0:
        assert json.loads(out)["pruned"] == [str(root / name) for name in pruned], out
        assert (root / label / "tmp").is_dir() and not _marked(root / label), err
    else:
        line = next(line for line in err.splitlines() if "pruned=" in line)
        assert re.findall(r"pruned=([^;) ]*)", line) == [",".join(sorted(pruned))], err
    assert _rounds(root) == sorted({"r01", "r02", "r03"} - set(pruned) | ({label} if code == 0 else set())), err
    failed = [_q(root / "r01")] if ending == "target-stays" else []
    assert re.findall(r'failed=("[^"]*")', err) == failed, err


@pytest.mark.parametrize("command", ["prune", "begin"])
def test_a_round_past_the_pin_cap_that_is_gone_counts_as_pruned(tmp_path, capsys, monkeypatch, command):
    """It is not one to hold open and check in a later run."""
    root = _whole_rounds(tmp_path)
    real = review_scratch._pin_round

    def then_gone(root_fd, label, listed):
        for name in {"r01", "r02"} - {label}:
            shutil.rmtree(root / name)
        return real(root_fd, label, listed)

    monkeypatch.setattr(review_scratch, "_pin_cap", lambda: 1)
    monkeypatch.setattr(review_scratch, "_pin_round", then_gone)
    argv = ["--keep", "1"] if command == "prune" else ["--label", "r04", "--keep", "2", "--orphan-hours", "0", "--min-free-gb", "0"]
    rc, out, err = run(capsys, command, *_ARGS, str(root), *argv)
    assert rc == review_scratch.OK and "held open already" not in err, err
    if command == "begin":
        assert sorted(json.loads(out)["pruned"]) == [str(root / "r01"), str(root / "r02")], out
    else:
        assert sorted(err.partition(" pruned=")[2].partition(" ")[0].split(",")) == ["r01", "r02"], err


_LOOK_STEPS = ["stat-parent", "list-parent", "stat-aside", "open-aside", "read-marker", "date-marker", "open-parent", "rename",
               "check-name", "plain-rename"]  # the last two only without a native no-replace rename


_LOOKS = ("active_aside_refusal", "restore_own_aside")


def _fault_the_look(monkeypatch, root, aside, step, code, looks=_LOOKS):
    """Fail one call begin makes while it looks for its own asides or renames one back."""
    looking, fired = [], []
    parent, marker = str(root.parent), review_scratch.SESSION_MARKER
    at = {
        "stat-parent": ("stat", parent), "list-parent": ("scandir", parent), "stat-aside": ("lstat", str(aside)),
        "open-aside": ("open", str(aside)), "read-marker": ("open", marker), "date-marker": ("stat", marker),
        "open-parent": ("open", parent), "rename": ("_rename_noreplace_at", aside.name),
        "check-name": ("stat", root.name), "plain-rename": ("rename", aside.name),
    }[step]
    if step in _LOOK_STEPS[-2:]:
        monkeypatch.setattr(review_scratch, "_native_noreplace", lambda: None)
    owner = review_scratch if step == "rename" else os
    real = getattr(owner, at[0])

    def failing(path, *args, **kwargs):
        if looking and path == at[1] and not (step == "date-marker" and "_own_asides" != sys._getframe(1).f_code.co_name):
            fired.append(step)
            raise OSError(code, os.strerror(code), path)
        return real(path, *args, **kwargs)

    def within(real_look):
        def look(*args, **kwargs):
            looking.append(1)
            try:
                return real_look(*args, **kwargs)
            finally:
                looking.pop()
        return look

    monkeypatch.setattr(owner, at[0], failing)
    for name in looks:
        monkeypatch.setattr(review_scratch, name, within(getattr(review_scratch, name)))
    return fired


@pytest.mark.parametrize(
    ("step", "code", "looks"),
    [(step, errno.ENOMEM, _LOOKS) for step in _LOOK_STEPS]
    + [("rename", code, _LOOKS) for code in (errno.EMFILE, errno.ENFILE, errno.EINTR, errno.EAGAIN)]
    + [("list-parent", errno.ENOMEM, (look,)) for look in _LOOKS],  # each look refuses by itself
)
def test_a_begin_a_passing_error_stops_looking_for_its_earlier_root_makes_no_new_one(
    tmp_path, capsys, clock, monkeypatch, step, code, looks
):
    """A new root would leave the earlier rounds aside; the re-run renames them back."""
    other, root, aside, warning, argv = _two_asides_rig(tmp_path)
    with monkeypatch.context() as mp:
        fired = _fault_the_look(mp, root, aside, step, code, looks)
        rc, out, err = run(capsys, *argv)
    assert fired and rc == review_scratch.REFUSED and out == "", err
    start = "review-scratch: refused: cannot look for, or rename back, an earlier root of this session that a sweep moved aside: "
    [line] = err.splitlines()
    assert line.startswith(start) and os.strerror(code) in line and line.endswith("; re-run begin"), err
    assert not root.exists() and (aside / "r01").is_dir() and (other / "r01").is_dir(), err
    rc, _out, err = run(capsys, *argv)
    assert rc == review_scratch.OK and warning in err.splitlines() and _rounds(root) == ["r01", "r02"], err


@pytest.mark.parametrize("step", _LOOK_STEPS)
def test_a_lasting_error_looking_for_an_earlier_root_stops_no_begin_and_loses_no_round(
    tmp_path, capsys, clock, monkeypatch, step
):
    """Begin goes on, with a new root or the aside it can still rename back, and names each
    earlier root it leaves aside."""
    other, root, aside, _warning, argv = _two_asides_rig(tmp_path)
    fired = _fault_the_look(monkeypatch, root, aside, step, errno.EIO)
    rc, _out, err = run(capsys, *argv)
    assert fired and rc == review_scratch.OK and (root / "r02").is_dir(), err
    left = [path for path in (aside, other) if path.exists()]
    assert len([path for path in (root, *left) if (path / "r01").is_dir()]) == 2, err
    [named] = [line for line in err.splitlines() if "holds a different root" in line]
    assert left and all(_q(path) in named for path in left), err


_BEFORE_THE_ROOT_IS_OPEN = ["open", "stat", "lstat", "fstat", "scandir", "listdir", "readlink", "access", "read", "mkdir", "rename", "chmod", "fchmod", "close"]


@pytest.mark.parametrize("native", [True, False], ids=["native-rename", "no-native-rename"])
@pytest.mark.parametrize("code", [errno.ENOMEM, errno.EIO], ids=["passing", "lasting"])
def test_no_error_before_begin_has_its_root_open_loses_a_round(tmp_path, capsys, clock, monkeypatch, code, native):
    """Fail in turn each file call begin makes up to its lock on the root. No error loses a round, and
    after a passing one no new root stands beside the aside begin would have renamed back."""
    if not native:
        monkeypatch.setattr(review_scratch, "_native_noreplace", lambda: None)
    at, wrong = 0, []
    while True:
        at += 1
        place = tmp_path / str(at)
        place.mkdir()
        other, root, aside, _warning, argv = _two_asides_rig(place)
        calls, failed = [], []

        def wrap(name, real):
            def call(*args, **kwargs):
                if "locked" not in calls:
                    calls.append(name)
                    if len(calls) == at:
                        failed.append(f"{name}{args[:1]} in {sys._getframe(1).f_code.co_name}")
                        if name == "close":
                            real(*args, **kwargs)
                        raise OSError(code, os.strerror(code))
                return real(*args, **kwargs)
            return call

        def lock(*args, _real=review_scratch._lock_root, **kwargs):
            calls.append("locked")
            return _real(*args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(review_scratch, "_lock_root", lock)
            for name in _BEFORE_THE_ROOT_IS_OPEN:
                mp.setattr(os, name, wrap(name, getattr(os, name)))
            mp.setattr(review_scratch, "_rename_noreplace_at", wrap("native", review_scratch._rename_noreplace_at))
            rc, _out, err = run(capsys, *argv)
        if not failed:
            break
        whole = [path for path in (root, aside, other) if (path / "r01").is_dir()]
        if len(whole) != 2 or code == errno.ENOMEM and root.exists() and root not in whole:
            wrong.append((failed[0], rc, [path.name for path in whole], err.splitlines()))
    assert at > 20 and wrong == []


_MOVED_ENDINGS = {  # command, the function that ends it with an error, exit code
    "begin-exit-0": (["begin", "--label", "r04", "--keep", "4"], None, 0),
    "begin-exit-4": (["begin", "--label", "r04", "--keep", "3"], None, 4),
    "begin-stops-early": (["begin", "--label", "r04", "--keep", "4"], "scan_rounds", 5),
    "begin-stops-late": (["begin", "--label", "r04", "--keep", "4"], "measure_free", 5),
    "end-stops": (["end", "--label", "r01"], "safe_remove_at", 5),
    "prune-stops": (["prune", "--keep", "1"], "scan_rounds", 5),
    "prune-keep-0-stops": (["prune", "--keep", "0"], "scan_rounds", 5),
}


@pytest.mark.parametrize(("ending", "back"), [
    pytest.param(ending, back, id=f"{ending}-{'back-by-the-report' if back else 'moved'}")
    for ending, (_argv, stops, _code) in _MOVED_ENDINGS.items()
    for back in ((False, True) if stops else (False,))  # a begin that goes on would not see such a move at all
])
def test_each_exit_says_once_where_a_root_moved_aside_now_is(tmp_path, capsys, monkeypatch, ending, back):
    """A begin that exits 0, 4 or 5, and an end or prune that stops, name the aside their root is at
    by then, once and beside no other line on that move; one back at its name gets no line. A
    prune --keep 0 that stops says instead what became of the root."""
    root = _whole_rounds(tmp_path)
    aside = root.with_name(f"{review_scratch.SWEEPING_PREFIX}{TAG}-{os.getpid()}-0badc0de")
    argv, stops, code = _MOVED_ENDINGS[ending]
    if stops is not None:
        def stop(*_args, **_kwargs):
            os.rename(root, aside)
            _raise()

        monkeypatch.setattr(review_scratch, stops, stop)
    if code == 4:
        real_rmdir = os.rmdir
        monkeypatch.setattr(os, "rmdir", lambda name, **kwargs: _raise_eperm() if name == "r01" else real_rmdir(name, **kwargs))

    def moves(name):
        real = getattr(review_scratch, name)

        def look(*args, **kwargs):
            if stops is None and root.exists():
                os.rename(root, aside)
            if back and aside.exists():
                os.rename(aside, root)
            return real(*args, **kwargs)

        monkeypatch.setattr(review_scratch, name, look)

    moves("root_moved_line")
    moves("_root_at_name")
    extra = ["--orphan-hours", "0", "--min-free-gb", "0"] if argv[0] == "begin" else []
    rc, _out, err = run(capsys, argv[0], *_ARGS, str(root), *argv[1:], *extra)
    assert rc == code, err
    lines = [line for line in err.splitlines() if "root moved" in line or "was moved aside" in line]
    if back:
        assert lines == [], err
    elif ending == "prune-keep-0-stops":
        assert len(lines) == 1 and lines[0].startswith(
            f"review-scratch: warning: root {_q(root)} was moved aside or removed during the prune"
        ), err
    else:
        assert lines == [_moved_since(argv[0], root, aside)], err


@pytest.mark.parametrize("ending", ["begin", "begin-stops", "end", "prune", "prune-keep-0-fails"])
def test_a_root_moved_aside_and_back_during_the_look_is_never_named_as_another(tmp_path, capsys, clock, monkeypatch, ending):
    """The look for this session's other asides leaves out the root the command holds, and names the other."""
    other, root, aside, _warning, argv = _two_asides_rig(tmp_path)
    if not ending.startswith("begin"):
        os.rename(aside, root)
        argv = [ending.partition("-")[0], "--root", str(root), "--session", TAG]
        argv += {"end": ["--label", "r05"], "prune": ["--keep", "1"]}.get(ending, ["--keep", "0"])
    flips, real, real_rmdir = [], review_scratch._own_asides, os.rmdir

    def during(*args, **kwargs):
        if not root.exists():
            return real(*args, **kwargs)
        flips.append(1)
        os.rename(root, aside)
        try:
            return real(*args, **kwargs)
        finally:
            os.rename(aside, root)

    monkeypatch.setattr(review_scratch, "_own_asides", during)
    if ending == "begin-stops":
        monkeypatch.setattr(review_scratch, "scan_rounds", lambda *_args, **_kwargs: _raise())
    if ending == "prune-keep-0-fails":
        monkeypatch.setattr(os, "rmdir", lambda name, **kwargs: _raise_eperm() if name == "r01" else real_rmdir(name, **kwargs))
    rc, _out, err = run(capsys, *argv)
    assert flips and rc == {"begin-stops": 5, "prune-keep-0-fails": 4}.get(ending, 0), err
    [named] = [line for line in err.splitlines() if "root moved aside by a sweep" in line]
    assert _q(other) in named and _q(aside) not in named, err


@pytest.mark.parametrize("fresh", [True, False], ids=["fresh-root", "no-root"])
@pytest.mark.parametrize("ending", ["begin", "begin-stops", "prune", "prune-keep-0-fails"])
def test_a_root_left_aside_is_named(tmp_path, capsys, clock, monkeypatch, ending, fresh):
    """The root the command holds is left out of its other asides only while at its name: moved
    aside, with a fresh root there or none, begin's line on the move names it, and prune's warning of asides does.
    That warning names it too when begin ends with a fresh root there."""
    other, root, aside, _warning, argv = _two_asides_rig(tmp_path)
    if ending.startswith("prune"):
        os.rename(aside, root)
        argv = ["prune", "--root", str(root), "--session", TAG, "--keep", "0" if ending == "prune-keep-0-fails" else "1"]
    step = {"begin": "root_moved_line", "begin-stops": "scan_rounds"}.get(ending, "leftovers_still_present")
    real, real_rmdir = getattr(review_scratch, step), os.rmdir

    def replaced(*args, **kwargs):
        if not aside.exists():
            os.rename(root, aside)
            if fresh:
                root.mkdir(mode=0o700)
        return _raise() if ending == "begin-stops" else real(*args, **kwargs)

    monkeypatch.setattr(review_scratch, step, replaced)
    if ending == "prune-keep-0-fails":
        monkeypatch.setattr(os, "rmdir", lambda name, **kwargs: _raise_eperm() if name == "r01" else real_rmdir(name, **kwargs))
    rc, _out, err = run(capsys, *argv)
    assert aside.is_dir() and rc == {"begin-stops": 5, "prune-keep-0-fails": 4}.get(ending, 0), err
    *also, named = [line for line in err.splitlines() if _q(aside) in line and "begin renamed" not in line]
    assert len(also) == (ending.startswith("begin") and fresh), err
    assert all(line.startswith(EARLIER_ROOT) and _q(other) in line and "holds a different root" in line for line in also), err
    if ending.startswith("begin"):
        assert named == _moved_since("begin", root, aside, advised=fresh), err
    else:
        assert named.startswith(EARLIER_ROOT) and _q(other) in named and ("holds a different root" in named) is fresh, err


@pytest.mark.parametrize(("was", "step"), [
    ("renamed-back", "sweep_parent"), ("there", "sweep_parent"), ("there", "write_begin_record"),
])
def test_a_begin_refused_since_a_fresh_root_took_the_name_names_every_aside(tmp_path, capsys, clock, monkeypatch, was, step):
    """The re-run finds the fresh root and says nothing of the asides, so this refusal names the
    root begin renamed back, or found there, and the session's other one, once."""
    other, root, aside, _warning, argv = _two_asides_rig(tmp_path)
    if was == "there":
        os.rename(aside, root)
    monkeypatch.setattr(review_scratch, "sweep_parent", lambda *_args, **_kwargs: {"swept": [], "skipped": [], "failed": []})
    real = getattr(review_scratch, step)

    def replaced(*args, **kwargs):
        done = real(*args, **kwargs)
        os.rename(root, aside)
        root.mkdir(mode=0o700)
        return done

    monkeypatch.setattr(review_scratch, step, replaced)
    argv[argv.index("--orphan-hours") + 1] = "96"
    rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.REFUSED and out == "", err
    how = "before begin could create the round" if step == "sweep_parent" else "while begin was creating the round"
    assert f": root moved {how}" in err and "root moved since" not in err, err
    [named] = [line for line in err.splitlines() if _q(other) in line]
    assert named.startswith(EARLIER_ROOT) and _q(aside) in named and f" while {_q(root)} holds a different root; " in named, err


def test_a_begin_refused_in_a_root_that_was_there_names_its_other_aside(tmp_path, capsys, clock):
    """An earlier begin may have been killed before it named them."""
    other, root, aside, _warning, argv = _two_asides_rig(tmp_path)
    os.rename(aside, root)
    (root / "r02").write_text("x")
    rc, _out, err = run(capsys, *argv)
    assert rc == review_scratch.REFUSED and "refused: target round is not a plain directory" in err, err
    assert other.is_dir() and len([line for line in err.splitlines() if line.startswith(EARLIER_ROOT) and _q(other) in line]) == 1, err


@pytest.mark.parametrize("fresh", [False, True], ids=["back-by-then", "fresh-root"])
@pytest.mark.parametrize("made", [False, True], ids=["renamed-back", "made"])
def test_a_begin_refused_after_it_looked_for_its_other_asides_names_each_once(
    tmp_path, capsys, clock, monkeypatch, made, fresh
):
    """Its sweep is over when the root moves, for a moment or for good, and begin refuses."""
    other, root, aside, _warning, argv = _two_asides_rig(tmp_path)
    if made:
        monkeypatch.setattr(review_scratch, "restore_own_aside", lambda *_args: None)
    moved = root.with_name(f"{review_scratch.SWEEPING_PREFIX}{TAG}-4242-0badc0d0")
    real_free, real_moved, measured = review_scratch.measure_free, review_scratch._root_moved, []

    def free(*args):
        if fresh and not measured:
            os.rename(root, moved)
            root.mkdir(mode=0o700)
        measured.append(1)
        return real_free(*args)

    monkeypatch.setattr(review_scratch, "measure_free", free)
    monkeypatch.setattr(review_scratch, "_root_moved", lambda *args: bool(measured) or real_moved(*args))
    rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.REFUSED and out == "" and "root moved " in err, err
    named = [line for line in err.splitlines() if line.startswith(EARLIER_ROOT)]
    for path, there in [(other, True), (aside, made), (moved, fresh)]:
        assert sum(_q(path) in line for line in named) == there, err


@pytest.mark.parametrize("left", [False, True], ids=["emptied", "file-left"])
def test_prune_keep_0_says_to_rename_its_root_back_only_when_something_is_left_in_it(
    tmp_path, capsys, clock, monkeypatch, left
):
    """The root is moved aside once its rounds are gone; the session's other aside is named either way."""
    other, root, aside, _warning, _argv = _two_asides_rig(tmp_path)
    os.rename(aside, root)
    if left:
        (root / "notes").write_text("keep")
    real = review_scratch.leftovers_still_present

    def moved_first(*args, **kwargs):
        if root.exists():
            os.rename(root, aside)
        return real(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "leftovers_still_present", moved_first)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "0")
    assert rc == review_scratch.OK and aside.is_dir() and not (aside / "r01").exists(), err
    [named] = [line for line in err.splitlines() if line.startswith(EARLIER_ROOT)]
    assert _q(other) in named and (_q(aside) in named) is left and "rename" in named, err


def _failing_look(monkeypatch, tmp_path, command, call, at, code=errno.EIO):
    """command's arguments and its other aside; call then fails at path at (root, parent or other)
    while the command looks for this session's other asides."""
    other, root, aside, _warning, argv = _two_asides_rig(tmp_path)
    if command != "begin":
        os.rename(aside, root)
        argv = [command, "--root", str(root), "--session", TAG] + (["--keep", "1"] if command == "prune" else ["--label", "r05"])
    path, looking = str({"root": root, "parent": root.parent, "other": other}[at]), []

    def fails(real):
        def look(target, *args, **kwargs):
            if looking and target == path:
                raise OSError(code, os.strerror(code), target)
            return real(target, *args, **kwargs)
        return look

    def during(real):
        def warnings(*args, **kwargs):
            looking.append(1)
            try:
                return real(*args, **kwargs)
            finally:
                looking.pop()
        return warnings

    for owner, name in [(review_scratch, "own_aside_warnings"), (review_scratch._Progress, "_other_asides")]:
        monkeypatch.setattr(owner, name, during(getattr(owner, name)))
    for name in call.split("+"):
        monkeypatch.setattr(os, name, fails(getattr(os, name)))
    return argv, other


@pytest.mark.parametrize("command", ["begin", "end", "prune"])
def test_a_root_whose_name_cannot_be_looked_up_is_not_called_absent(tmp_path, capsys, clock, monkeypatch, command):
    """An error at that look is no sign that the name is free, so no line says to rename an aside back to it."""
    argv, other = _failing_look(monkeypatch, tmp_path, command, "lstat+stat", "root")
    rc, _out, err = run(capsys, *argv)
    [named] = [line for line in err.splitlines() if line.startswith(EARLIER_ROOT)]
    assert rc == review_scratch.OK and _q(other) in named and "holds a different root" in named, err


@pytest.mark.parametrize("call, at", [("stat", "parent"), ("scandir", "parent"), ("lstat", "other")])
@pytest.mark.parametrize("command", ["begin", "end", "prune"])
@pytest.mark.parametrize("code", [errno.EIO, errno.EMFILE, errno.ENOENT])
def test_a_command_that_cannot_look_for_its_other_asides_says_so(tmp_path, capsys, clock, monkeypatch, command, call, at, code):
    """One line with the error, and the exit code stays; an aside or parent gone by then is no error."""
    argv, _other = _failing_look(monkeypatch, tmp_path, command, call, at, code)
    rc, _out, err = run(capsys, *argv)
    said = [line for line in err.splitlines() if "could not look for other roots of this session: " in line]
    assert rc == review_scratch.OK and len(said) == (code != errno.ENOENT), err
    assert all(line.startswith("review-scratch: warning: ") and os.strerror(code) in line for line in said), err
    assert all(line.endswith("; run no sweep before that copy, even if another line says to") for line in said), err
    assert EARLIER_ROOT not in err, err


@pytest.mark.parametrize("command, absent, found", [
    *((command, False, "aside") for command in ("begin", "end", "prune")),
    *((command, True, found) for command in ("end", "prune") for found in ("none", "aside", "bad-marker")),
])
def test_each_failed_look_is_said_beside_the_aside_found_after_it(
    tmp_path, capsys, clock, monkeypatch, command, absent, found
):
    """Two asides that fail with different errors get a line each, with the root there or absent,
    and hide no aside listed after them."""
    argv, other = _failing_look(monkeypatch, tmp_path, command, "lstat", "other")
    second, last = (other.with_name(other.name[:-8] + end * 8) for end in "ef")
    second.mkdir(mode=0o700)
    if found != "none":
        last.mkdir(mode=0o700)
    if found == "bad-marker":
        (last / review_scratch.SESSION_MARKER).write_text("not a tag\n")
        os.chmod(last / review_scratch.SESSION_MARKER, 0o600)
    if absent:
        shutil.rmtree(other.with_name(f"pact-review-{TAG}"))
    failing = os.lstat

    def lstat(target, *args, **kwargs):
        if target == str(second):
            try:
                failing(str(other))
            except OSError:
                raise OSError(errno.EMFILE, os.strerror(errno.EMFILE), target) from None
        return failing(target, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    rc, _out, err = run(capsys, *argv)
    said = [line for line in err.splitlines() if "could not look for other roots of this session: " in line]
    assert rc == review_scratch.OK and len(said) == 2, err
    assert os.strerror(errno.EIO) in said[0] and os.strerror(errno.EMFILE) in said[1], err
    assert err.count("run no sweep before that copy, even if another line says to") == 1, err
    named = [line for line in err.splitlines() if line.startswith(EARLIER_ROOT)]
    assert len(named) == (found != "none") and all(_q(last) in line for line in named), err
    assert ("begin will not rename back" in err) is (found == "bad-marker"), err


def test_a_begin_that_exits_4_names_its_other_aside(tmp_path, capsys, clock, monkeypatch):
    """A round its prune cannot delete makes begin exit 4; the session's other aside is still named, once."""
    other, root, aside, _warning, argv = _two_asides_rig(tmp_path)
    (aside / "r01" / "tmp").mkdir()
    (aside / "r01" / "tmp" / "t").write_text("x")
    real = os.unlink
    monkeypatch.setattr(
        os, "unlink", lambda name, *args, **kwargs: _raise_eperm() if name == "t" else real(name, *args, **kwargs)
    )
    rc, out, err = run(capsys, *argv, "--keep", "1")
    [named] = [line for line in err.splitlines() if line.startswith(EARLIER_ROOT)]
    assert rc == review_scratch.DELETE_FAILED and _q(other) in named, err
    assert json.loads(out)["pruned"] == [] and f"failed={_q(root / 'r01' / 'tmp' / 't')}" in err, (out, err)


@pytest.mark.parametrize("asides", [2, 3])
def test_a_begin_run_again_after_a_kill_loses_no_round_and_names_the_other_asides(tmp_path, capsys, monkeypatch, asides):
    """All asides are idle past the orphan age. A begin killed after it renamed one back has named no other,
    and the next begin finds the root there: its sweep must leave them, and it names them as it ends."""
    later = time.time() + 100 * 3600
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    for step in _each_step(1000):
        place = tmp_path / str(step)
        place.mkdir()
        other, root, _aside, _warning, argv = _two_asides_rig(place)
        if asides == 3:
            shutil.copytree(other, other.with_name(other.name[:-1] + "d"))
        argv[-1] = "24"  # the orphan age: without it no sweep runs
        killed = _killed_at(step, lambda: review_scratch.main(argv), ("open", "mkdir", "rename", "unlink", "rmdir", "utime"))
        rc, _out, err = run(capsys, *argv)
        whole = [path for path in root.parent.iterdir() if (path / "r01").is_dir()]
        assert rc == review_scratch.OK and len(whole) == asides and root in whole, (step, whole, err)
        [named] = [line for line in err.splitlines() if line.startswith(EARLIER_ROOT)]
        assert all(_q(path) in named for path in whole if path != root), (step, err)
        if not killed:
            assert step > 20
            break


def test_a_begin_run_again_after_a_kill_names_an_own_aside_no_sweep_can_judge(tmp_path, capsys, monkeypatch):
    """Killed after its sweep recorded the aside, a begin has printed nothing; begin's own look leaves out an
    aside with a group permission, so the next begin's sweep has to name it, record or not."""
    later = time.time() + 100 * 3600
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    recorded = 0
    for step in _each_step(1000):
        place = tmp_path / str(step)
        place.mkdir()
        other, root, _aside, _warning, argv = _two_asides_rig(place)
        os.chmod(other, 0o770)
        argv[-1] = "24"  # the orphan age: without it no sweep runs
        killed = _killed_at(step, lambda: review_scratch.main(argv), ("open", "mkdir", "rename", "unlink", "rmdir", "utime"))
        recorded += killed and (root / review_scratch.SWEEP_CACHE).exists()
        rc, _out, err = run(capsys, *argv)
        named = [line for line in err.splitlines() if line.startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(other)} ")]
        assert rc == review_scratch.OK and len(named) == 1 and (other / "r01").is_dir(), (step, err)
        if not killed:
            assert recorded
            break


# What prune says when a sweep takes the root at the last step, stops on an error, or keeps rounds.

def _take_root(root, place):
    os.rename(root, root.parent / "moved")
    if place == "replaced":
        root.mkdir(mode=0o700)


def test_a_root_moved_aside_just_before_its_rmdir_reads_as_gone(tmp_path, capsys, monkeypatch):
    """A root gone at the rmdir itself is reported as one gone at the check before it."""
    root = _whole_rounds(tmp_path)
    real = os.rmdir

    def rmdir(name, *args, **kwargs):
        if name == root.name:
            _take_root(root, "gone")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(os, "rmdir", rmdir)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "0")
    assert rc == review_scratch.OK and " root=gone\n" in err and "failed=" not in err, err
    assert "that sweep can delete at any moment anything put there after prune last listed it" in err, err


@pytest.mark.parametrize("place", ["gone", "replaced"])
@pytest.mark.parametrize("ending", ["keep-1", "exit-5"])
def test_prune_says_its_root_moved_when_it_keeps_rounds_or_stops(tmp_path, capsys, monkeypatch, place, ending):
    """A prune --keep above 0, and a --keep 0 that stops on an unexpected error, say
    that the root was moved aside or replaced while they ran."""
    root = _whole_rounds(tmp_path)

    def taken(*_args, **_kwargs):
        _take_root(root, place)
        if ending == "exit-5":
            raise RuntimeError("boom")
        return []

    monkeypatch.setattr(review_scratch, "leftovers_still_present", taken)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "1" if ending == "keep-1" else "0")
    assert rc == (review_scratch.OK if ending == "keep-1" else review_scratch.INTERNAL_ERROR), err
    said = "was moved aside or removed during the prune with what" if place == "gone" else "was replaced during the prune: "
    assert err.count(f"review-scratch: warning: root {_q(root)} {said}") == 1, err
    assert "a later sweep" not in err, err


@pytest.mark.parametrize("made", [True, False], ids=["made-by-this-begin", "found-as-residue"])
@pytest.mark.parametrize("then", ["gone", "file", "directory"])
def test_begin_lane_says_nothing_of_a_lane_moved_away_with_its_content(lane_root, capsys, monkeypatch, made, then):
    """begin says it removed, or left, the lane only when that very directory was at
    the name: one moved away, with or without another entry in its place, is neither."""
    lane = lane_root / "r01" / "sec-x"
    if not made:
        lane.mkdir(mode=0o700)
    real = review_scratch.write_lane_marker

    def written_then_moved(*args, **kwargs):
        created = real(*args, **kwargs)
        (lane / "work").write_text("x")
        os.rename(lane, lane_root.parent / "moved")
        if then == "file":
            lane.write_text("other")
        elif then == "directory":
            lane.mkdir()
            (lane / "other").write_text("x")
        return created

    monkeypatch.setattr(review_scratch, "write_lane_marker", written_then_moved)
    rc, _out, err = _lane_begin(capsys, lane_root, "sec-x")
    assert rc == review_scratch.REFUSED and (lane_root.parent / "moved" / "work").exists(), err
    assert "the lane it made" not in err and "left the lane" not in err, err


# How new a round is, for --keep, is its last begin, which begin records as its last step.

_ROUND = ["--orphan-hours", "0", "--min-free-gb", "0"]


def _begin_argv(root, label, *argv):
    lane = "--lane" in argv
    return ["begin", *_ARGS, str(root), "--label", label, *(_ROUND[2:] if lane else _ROUND), *argv]


def _rounds(root):
    return sorted(path.name for path in root.iterdir() if path.name.startswith("r"))


def _prunes_to(capsys, root, *left):
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", str(len(left)))
    assert rc == review_scratch.OK and _rounds(root) == sorted(left), err


@pytest.mark.parametrize("keeper", ["prune", "begin"])
def test_begin_dates_and_not_numbers_or_directory_times_rank_rounds(tmp_path, capsys, keeper):
    """The three orders each name another newest round: r01 by begin, r02 by its
    directory's time (a file written late), r03 by number."""
    root = _whole_rounds(tmp_path)
    for label, begun, changed in (("r01", 3_000, 1_000), ("r02", 2_000, 3_000), ("r03", 1_000, 2_000)):
        _date(root / label, begun, changed)
    if keeper == "prune":
        _prunes_to(capsys, root, "r01")
    else:
        rc, _out, err = run(capsys, *_begin_argv(root, "r04", "--keep", "2"))
        assert rc == review_scratch.OK and _rounds(root) == ["r01", "r04"], err


def test_a_file_written_late_into_an_older_round_leaves_the_newest_kept(tmp_path, capsys):
    root = _whole_rounds(tmp_path, labels=())
    for label in ("r01", "r02"):
        assert run(capsys, *_begin_argv(root, label))[0] == review_scratch.OK
    (root / "r01" / "late").write_text("x")
    _date(root / "r01", changed=NOW)
    _prunes_to(capsys, root, "r02")


def test_rounds_without_a_begin_record_rank_behind_and_by_number(tmp_path, capsys):
    """Rounds of an older version: any recorded one is newer, then the higher number is,
    whatever the directory times, since a killed delete's remains have a fresh one."""
    root = _whole_rounds(tmp_path, labels=("r1", "r2", "r9", "r10"))
    for number, label in enumerate(("r10", "r9", "r2")):
        (root / label / BEGUN).unlink()
        _date(root / label, changed=5_000 + number)
    _prunes_to(capsys, root, "r1", "r9", "r10")
    _prunes_to(capsys, root, "r1", "r10")
    _prunes_to(capsys, root, "r1")


def test_equal_begin_dates_go_to_the_higher_number(tmp_path, capsys):
    root = _whole_rounds(tmp_path, labels=("r9", "r10", "r8"))
    for label in ("r8", "r9", "r10"):
        _date(root / label, begun=7_000)
    _prunes_to(capsys, root, "r10")


def _no_plain_file(path, kind):
    if kind == "directory":
        path.mkdir()
    elif kind == "full-directory":
        path.mkdir()
        (path / "x").write_text("x")
    elif kind == "link":
        path.symlink_to(path.parent / "report")
    else:
        os.mkfifo(path)


@pytest.mark.parametrize("kind", ["directory", "full-directory", "link", "fifo"])
def test_a_begin_record_that_is_no_plain_file_is_no_record(tmp_path, capsys, kind):
    """It ranks its round as one without a record, and begin on that round refuses
    before it removes anything."""
    root = _whole_rounds(tmp_path)
    (root / "r03" / BEGUN).unlink()
    _no_plain_file(root / "r03" / BEGUN, kind)
    before = _tree(root)
    rc, out, err = run(capsys, *_begin_argv(root, "r03", "--keep", "1"))
    assert rc == review_scratch.REFUSED and out == "" and _tree(root) == before, err
    assert f"begin record must be a regular file: {_q(root / 'r03' / BEGUN)}" in err, err
    _prunes_to(capsys, root, "r02")


@needs_non_root
def test_a_begin_record_that_cannot_be_read_never_makes_the_newest_round_the_oldest(tmp_path, capsys):
    root = _whole_rounds(tmp_path)
    os.chmod(root / "r03", 0)
    try:
        _prunes_to(capsys, root, "r03")
    finally:
        os.chmod(root / "r03", 0o700)


@pytest.mark.parametrize("ahead", ["r01", "r03"])
def test_a_round_dated_ahead_never_beats_a_later_begin(tmp_path, capsys, ahead):
    """After the clock was set back, each begin still makes its round the newest."""
    root = _whole_rounds(tmp_path)
    future = int(time.time()) + 90_000
    _date(root / ahead, begun=future, changed=future)
    assert run(capsys, *_begin_argv(root, "r04", "--keep", "9"))[0] == review_scratch.OK
    assert os.lstat(root / "r04" / BEGUN).st_mtime_ns >= (future + 1) * 10**9
    assert run(capsys, *_begin_argv(root, "r02", "--lane", "sec-x", "--keep", "9"))[0] == review_scratch.OK
    _prunes_to(capsys, root, "r02", "r04")
    _prunes_to(capsys, root, "r02")


_BEGIN_CALLS = ("mkdir", "open", "utime", "replace")


def test_a_begin_adding_a_lane_makes_an_older_round_the_newest_only_at_its_end(tmp_path, capsys):
    """Whatever the instant a lane begin on an older live round dies, the round keeps
    its old rank or, with its lane complete, has the new one, both rounds stay whole
    (but for r03's tmp/t: a begin that ends clears the tmp of the other rounds it keeps),
    and the same begin run again finishes and makes the round the newest."""
    ranks = []
    for step in _each_step(200):
        base = tmp_path / f"s{step}"
        base.mkdir()
        root = _whole_rounds(base)
        argv = _begin_argv(root, "r02", "--lane", "sec-x", "--keep", "9")
        died = _killed_at(step, lambda: review_scratch.main(argv), _BEGIN_CALLS)
        for label in ("r02", "r03"):
            whole = set(WHOLE) - ({"tmp/t"} if label == "r03" else set())
            assert whole <= set(_tree(root / label)) and not _marked(root / label), (step, label)
        newest = max(("r02", "r03"), key=lambda label: os.lstat(root / label / BEGUN).st_mtime_ns)
        ranks.append(newest)
        lane = {"sec-x", "sec-x/tmp", review_scratch.LANE_MARKER_PREFIX + "sec-x"}
        assert newest == "r03" or lane <= set(_tree(root / "r02")), step
        if step % 2:
            rc, _out, err = run(capsys, *argv)
            assert rc == review_scratch.OK, (step, err)
            newest = "r02"
        if step % 2 or not died:
            assert "tmp/t" not in _tree(root / "r03"), step
        _prunes_to(capsys, root, newest)
        if not died:
            break
    assert ranks == sorted(ranks, reverse=True) and ranks[0] == "r03" and ranks[-1] == "r02" and len(ranks) > 10, ranks


def test_a_begin_refused_after_its_last_step_leaves_an_older_round_the_newest(tmp_path, capsys, monkeypatch):
    """A lane begin whose lane tmp goes just after it wrote the round's record is refused, but the
    round was there before it: it keeps that record, and the next prune --keep 1 keeps the round."""
    _skip_where_an_open_directory_must_stay()
    root, real_replace = _whole_rounds(tmp_path), os.replace

    def replace(src, dst, **kwargs):
        real_replace(src, dst, **kwargs)
        if dst == BEGUN:
            (root / "r02" / "sec-x" / "tmp").rmdir()

    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", replace)
        rc, out, err = run(capsys, *_begin_argv(root, "r02", "--lane", "sec-x", "--keep", "9"))
    assert (rc, out) == (review_scratch.REFUSED, ""), err
    _prunes_to(capsys, root, "r02")
    assert (root / "r02" / "report").is_file()


def test_a_killed_begin_of_a_new_round_never_displaces_a_whole_one(tmp_path, capsys):
    """What a begin killed before its last step leaves holds nothing, ranks last and
    blocks no later begin; a temporary record left behind is never taken for one."""
    left = set()
    for step in _each_step(200):
        base = tmp_path / f"s{step}"
        base.mkdir()
        root = _whole_rounds(base)
        argv = _begin_argv(root, "r04", "--keep", "9")
        died = _killed_at(step, lambda: review_scratch.main(argv), _BEGIN_CALLS)
        found = os.listdir(root / "r04") if (root / "r04").exists() else []
        assert BEGUN not in found or "tmp" in found, (step, found)  # the record is the last step
        left.update("temporary" if name.startswith(BEGUN + "-") else name for name in found)
        if step % 2:
            rc, _out, err = run(capsys, *argv)
            assert rc == review_scratch.OK, (step, err)
        newest = "r04" if step % 2 or BEGUN in found else "r03"
        _prunes_to(capsys, root, newest)
        if newest == "r03":  # begin itself clears the tmp of a round it keeps
            assert [name for name in _tree(root / "r03") if name != "tmp/t"] == [name for name in WHOLE if name != "tmp/t"], step
            assert (root / "r03" / "report").read_text() == "r03", step
        if not died:
            break
    assert left == {"tmp", "temporary", BEGUN}, left


def test_two_begins_adding_lanes_to_one_round_at_once_both_hand_theirs_out(tmp_path, capsys, monkeypatch, no_root_lock):
    """Without a root lock two begins can write their records at once: each makes its own
    under its own temporary name, so one, a real process, that runs whole between the
    other's write and its rename spoils neither."""
    root = _whole_rounds(tmp_path)
    real, other = os.replace, []

    def replace(src, dst, **kwargs):
        if dst == BEGUN and not other:
            other.append(subprocess.run(
                [CHILD_PYTHON, "-B", review_scratch.__file__, *_begin_argv(root, "r01", "--lane", "b", "--keep", "9")],
                capture_output=True, text=True, timeout=60,
            ))
        return real(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    rc, out, err = run(capsys, *_begin_argv(root, "r01", "--lane", "a", "--keep", "9"))
    assert (rc, other[0].returncode) == (review_scratch.OK, review_scratch.OK), (err, other[0].stderr)
    for lane, printed in (("a", out), ("b", other[0].stdout)):
        assert Path(json.loads(printed)["lane_tmp"]).is_dir() and (root / "r01" / (review_scratch.LANE_MARKER_PREFIX + lane)).exists()
    assert [name for name in os.listdir(root / "r01") if name.startswith(BEGUN)] == [BEGUN]
    _prunes_to(capsys, root, "r01")


def _fail_the_record(monkeypatch, how):
    real_open, real_replace = os.open, os.replace

    def open_(path, *args, **kwargs):
        if how != "rename" and str(path).startswith(BEGUN):
            raise OSError(getattr(errno, how), os.strerror(getattr(errno, how)))
        return real_open(path, *args, **kwargs)

    def replace(src, dst, **kwargs):
        if how == "rename" and dst == BEGUN:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return real_replace(src, dst, **kwargs)

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(os, "replace", replace)


@pytest.mark.parametrize("how", ["ENOSPC", "EACCES", "rename"])
@pytest.mark.parametrize("case", ["new-round", "new-round-lane", "lane-in-an-older-round", "lane-found-as-residue", "lane-of-an-earlier-begin"])
def test_a_begin_that_cannot_record_itself_fails_and_leaves_nothing_of_its_own(tmp_path, capsys, monkeypatch, case, how):
    """begin never hands out a round the next prune would rank last: it exits 1 (3 on a full disk), names
    what it pruned, removes what it made, its lane marker too, and leaves an older
    round its earlier record and the lane and marker an earlier begin made."""
    root = _whole_rounds(tmp_path)
    label = "r04" if case.startswith("new") else "r02"
    if case in ("lane-found-as-residue", "lane-of-an-earlier-begin"):
        (root / "r02" / "sec-x").mkdir(mode=0o700)
    if case == "lane-of-an-earlier-begin":
        (root / "r02" / "sec-x" / "tmp").mkdir(mode=0o700)
        (root / "r02" / (review_scratch.LANE_MARKER_PREFIX + "sec-x")).touch(mode=0o600)
    before = _tree(root / "r02"), os.lstat(root / "r02" / BEGUN).st_mtime_ns
    argv = _begin_argv(root, label, "--keep", "3", *([] if case == "new-round" else ["--lane", "sec-x"]))
    with monkeypatch.context() as mp:
        _fail_the_record(mp, how)
        rc, out, err = run(capsys, *argv)
    assert rc == (review_scratch.BELOW_THRESHOLD if how == "ENOSPC" else review_scratch.USAGE) and out == "", err
    assert f"cannot write begin record {_q(root / label / BEGUN)}: [Errno " in err and "; failed=" not in err, err
    assert RESIDUE_WARNING not in err, err  # it says begin registered the lane, whose marker is gone again
    pruned = "r01" if label == "r04" else "-"
    assert f"; pruned={pruned}" in err and _rounds(root) == (["r02", "r03"] if label == "r04" else ["r01", "r02", "r03"]), err
    # begin clears the tmp of a round it keeps, never of the round it adds a lane to.
    cleared = {"tmp/t"} if label == "r04" else set()
    assert (sorted(set(before[0]) - cleared), before[1]) == (_tree(root / "r02"), os.lstat(root / "r02" / BEGUN).st_mtime_ns), err
    rc, _out, err = run(capsys, *argv)
    assert rc == review_scratch.OK, err
    _prunes_to(capsys, root, label)


def test_a_begin_refused_after_its_record_does_not_say_it_registered_the_lane(tmp_path, capsys, monkeypatch):
    """A delete of the round that starts once begin has recorded itself makes begin refuse
    (exit 2) and take its lane marker back, and with it the line that says begin registered
    the lane it found, as for a record it cannot write."""
    root = _whole_rounds(tmp_path)
    (root / "r02" / "sec-x").mkdir(mode=0o700)
    real = os.replace

    def then_marked(src, dst, **kwargs):
        real(src, dst, **kwargs)
        os.chmod(root / "r02", 0o1700)

    monkeypatch.setattr(os, "replace", then_marked)
    rc, out, err = run(capsys, *_begin_argv(root, "r02", "--lane", "sec-x", "--keep", "9"))
    assert rc == review_scratch.REFUSED and out == "", err
    assert not (root / "r02" / (review_scratch.LANE_MARKER_PREFIX + "sec-x")).exists()
    assert RESIDUE_WARNING not in err, err


def test_a_failed_begin_that_cannot_remove_its_lane_marker_still_says_it_registered_the_lane(tmp_path, capsys, monkeypatch):
    """The marker stays, so the lane is registered: a later begin clears its tmp."""
    root = _whole_rounds(tmp_path)
    lane, marker, real = root / "r02" / "sec-x", review_scratch.LANE_MARKER_PREFIX + "sec-x", os.unlink
    lane.mkdir(mode=0o700)

    def stuck(path, *args, **kwargs):
        if path == marker:
            raise OSError(errno.EIO, os.strerror(errno.EIO), path)
        return real(path, *args, **kwargs)

    def unrecorded(*_args, **_kwargs):
        raise review_scratch.UsageError("cannot write begin record")

    monkeypatch.setattr(review_scratch, "write_begin_record", unrecorded)
    monkeypatch.setattr(os, "unlink", stuck)
    rc, _out, err = run(capsys, *_begin_argv(root, "r02", "--keep", "3", "--lane", "sec-x"))
    assert rc == review_scratch.USAGE and (root / "r02" / marker).exists(), err
    assert f"review-scratch: warning: lane {_q(lane)} {RESIDUE_WARNING}" in err, err


@pytest.mark.parametrize("stays", [True, False])
@pytest.mark.parametrize("label", ["r02", "r09"])
def test_a_failed_begin_names_a_lane_marker_it_could_not_remove_once(tmp_path, capsys, monkeypatch, label, stays):
    """In a round that was there and in one it made, whose own line stays beside it; a
    marker gone by then, although its removal failed, has no line, and a new round goes."""
    root = _whole_rounds(tmp_path)
    marker, real = root / label / (review_scratch.LANE_MARKER_PREFIX + "sec-x"), os.unlink

    def stuck(path, *args, **kwargs):
        if path != marker.name:
            return real(path, *args, **kwargs)
        if not stays:
            real(path, *args, **kwargs)
        raise OSError(errno.EIO, os.strerror(errno.EIO), path)

    def unrecorded(*_args, **_kwargs):
        raise review_scratch.UsageError("cannot write begin record")

    monkeypatch.setattr(review_scratch, "write_begin_record", unrecorded)
    monkeypatch.setattr(os, "unlink", stuck)
    rc, _out, err = run(capsys, *_begin_argv(root, label, "--keep", "9", "--lane", "sec-x"))
    assert rc == review_scratch.USAGE and marker.exists() is stays, err
    assert err.count(f"failed={_q(marker)}: ") == err.count(str(marker)) == stays, err
    assert err.count(f"failed={_q(root / label)}: ") == (stays and label == "r09") and (root / "r02").is_dir(), err
    assert (root / "r09").exists() is (stays and label == "r09"), err


@pytest.mark.parametrize("label, then", [("r09", "stays"), ("r09", "gone"), ("r09", "made-again"), ("r02", "stays")])
def test_a_failed_begin_names_a_begin_record_it_could_not_remove_from_a_round_it_made(tmp_path, capsys, monkeypatch, label, then):
    """Beside the round's own line. Not one gone by then, nor another begin's in a round
    made again, nor the one it rewrote in a round that was there, which stays by design."""
    root = _whole_rounds(tmp_path)
    record, real, ours = root / label / BEGUN, os.unlink, review_scratch.write_begin_record

    def stuck(path, *args, **kwargs):
        if path != BEGUN:
            return real(path, *args, **kwargs)
        if then == "gone":
            real(path, *args, **kwargs)
        if then == "made-again":
            (root / label).rename(tmp_path / "taken")
            (root / label).mkdir(mode=0o700)
            record.touch(mode=0o600)
        raise OSError(errno.EIO, os.strerror(errno.EIO), path)

    def then_refused(*args, **kwargs):
        ours(*args, **kwargs)
        monkeypatch.setattr(review_scratch, "_still_at", lambda parent, name, st: name != "tmp" and still_at(parent, name, st))
        return os.lstat(record)

    still_at = review_scratch._still_at
    monkeypatch.setattr(review_scratch, "write_begin_record", then_refused)
    monkeypatch.setattr(os, "unlink", stuck)
    rc, _out, err = run(capsys, *_begin_argv(root, label, "--keep", "9"))
    assert rc == review_scratch.REFUSED and record.exists() is (then != "gone"), err
    named = label == "r09" and then == "stays"
    assert err.count(f"failed={_q(record)}: ") == err.count(str(record)) == named, err
    assert err.count(f"failed={_q(root / label)}: ") == named, err


def test_a_failed_begin_does_not_name_the_lane_marker_of_a_round_made_again_since(tmp_path, capsys, monkeypatch):
    """The marker now at that path is another begin's."""
    root = _whole_rounds(tmp_path)
    marker, real = root / "r02" / (review_scratch.LANE_MARKER_PREFIX + "sec-x"), os.unlink

    def stuck(path, *args, **kwargs):
        if path == marker.name:
            raise OSError(errno.EIO, os.strerror(errno.EIO), path)
        return real(path, *args, **kwargs)

    def made_again(*_args, **_kwargs):
        (root / "r02").rename(tmp_path / "taken")
        (root / "r02").mkdir(mode=0o700)
        marker.touch(mode=0o600)
        raise review_scratch.UsageError("cannot write begin record")

    monkeypatch.setattr(review_scratch, "write_begin_record", made_again)
    monkeypatch.setattr(os, "unlink", stuck)
    rc, _out, err = run(capsys, *_begin_argv(root, "r02", "--keep", "9", "--lane", "sec-x"))
    assert rc == review_scratch.USAGE and marker.exists() and (tmp_path / "taken" / marker.name).exists(), err
    assert "failed=" not in err, err


def test_a_failed_begin_whose_lane_marker_is_already_gone_does_not_say_it_registered_the_lane(tmp_path, capsys, monkeypatch):
    """A marker someone else removed first is gone all the same, so the lane is not registered."""
    root = _whole_rounds(tmp_path)
    marker = root / "r02" / (review_scratch.LANE_MARKER_PREFIX + "sec-x")
    (root / "r02" / "sec-x").mkdir(mode=0o700)

    def unrecorded(*_args, **_kwargs):
        marker.unlink()
        raise review_scratch.UsageError("cannot write begin record")

    monkeypatch.setattr(review_scratch, "write_begin_record", unrecorded)
    rc, _out, err = run(capsys, *_begin_argv(root, "r02", "--keep", "3", "--lane", "sec-x"))
    assert rc == review_scratch.USAGE and not marker.exists() and RESIDUE_WARNING not in err, err


def test_a_prune_beside_a_begin_never_leaves_it_handing_out_a_round_that_is_gone(tmp_path, capsys, monkeypatch, no_root_lock):
    """A prune --keep 1, a real process, run just before or after each directory, open,
    date or rename a begin makes once its new round exists: begin either fails, printing
    no JSON, with r03, the newest round until then, the only one left and whole but for
    its tmp/t, or its round and lane are whole, unmarked and the newest."""
    _skip_where_an_open_directory_must_stay()
    outcomes, step = set(), 0
    for step in _each_step(200):
        base = tmp_path / f"s{step}"
        base.mkdir()
        root = _whole_rounds(base)
        left, ran = [step], []

        def point():
            if left[0] == 0:
                ran.append(subprocess.run(
                    [CHILD_PYTHON, "-B", review_scratch.__file__, "prune", *_ARGS, str(root), "--keep", "1"],
                    capture_output=True, text=True, timeout=60,
                ))
            left[0] -= 1

        def around(real):
            def call(*args, **kwargs):
                if not (root / "r04").exists():
                    return real(*args, **kwargs)
                point()
                result = real(*args, **kwargs)
                point()
                return result
            return call

        with monkeypatch.context() as mp:
            for name in _BEGIN_CALLS:
                mp.setattr(os, name, around(getattr(os, name)))
            rc, out, err = run(capsys, *_begin_argv(root, "r04", "--lane", "sec-x", "--keep", "9"))
        if not ran:
            break
        assert ran[0].returncode == review_scratch.OK, (step, ran[0].stderr)
        outcomes.add(rc)
        if rc == review_scratch.OK:
            assert _tree(root / "r04") == sorted(
                [review_scratch.LANE_MARKER_PREFIX + "sec-x", BEGUN, "sec-x", "sec-x/tmp", "tmp"]
            ), step
            assert not _marked(root / "r04") and json.loads(out)["lane"] == str(root / "r04" / "sec-x"), (step, err)
            _prunes_to(capsys, root, "r04")
        else:
            assert rc in (review_scratch.USAGE, review_scratch.REFUSED) and out == "", (step, err)
            assert _rounds(root) == ["r03"] and set(WHOLE) - {"tmp/t"} <= set(_tree(root / "r03")), (step, err)
    assert step > 15 and outcomes >= {review_scratch.OK, review_scratch.USAGE}, (step, outcomes)


@pytest.mark.parametrize("when", ["before-the-record", "after-the-record"])
@pytest.mark.parametrize("what", [
    "marked", "removed", "moved", "made-again", "tmp-gone", "lane-gone", "lane-moved", "lane-tmp-gone", "recorded-by-another",
])
def test_a_begin_whose_round_a_delete_takes_around_its_record_refuses(tmp_path, capsys, monkeypatch, when, what):
    """Its last look comes after the record: a round marked, gone or made again by
    another begin, or one whose tmp, lane or lane's tmp is gone, is never handed out;
    another begin's round at the name, and the record another begin wrote in this one,
    are left alone."""
    if what not in ("marked", "moved", "lane-moved"):
        _skip_where_an_open_directory_must_stay()
    root = _whole_rounds(tmp_path)
    real = os.replace

    def taken():
        path = root / "r04"
        if what == "marked":
            os.chmod(path, 0o1700)
        elif what == "lane-gone":
            shutil.rmtree(path / "sec-x")
        elif what == "lane-moved":
            os.rename(path / "sec-x", path / "elsewhere")
        elif what == "tmp-gone":
            (path / "tmp").rmdir()
        elif what in ("lane-tmp-gone", "recorded-by-another"):
            (path / "sec-x" / "tmp").rmdir()
            if what == "recorded-by-another":
                (path / "theirs").touch()
                os.rename(path / "theirs", path / BEGUN)
        elif what == "moved":
            os.rename(path, root / "elsewhere")
        else:
            shutil.rmtree(path)
            if what == "made-again":
                (path / "tmp").mkdir(parents=True, mode=0o700)

    def replace(src, dst, **kwargs):
        if when == "before-the-record":
            taken()
        real(src, dst, **kwargs)
        if when == "after-the-record":
            taken()

    monkeypatch.setattr(os, "replace", replace)
    rc, out, err = run(capsys, *_begin_argv(root, "r04", "--lane", "sec-x", "--keep", "9"))
    gone_first = when == "before-the-record" and what in ("removed", "made-again")
    assert out == "" and ("cannot write begin record" if gone_first else "re-run begin") in err, err
    assert rc == (review_scratch.USAGE if gone_first else review_scratch.REFUSED), err
    left = {"made-again": ["tmp"], "lane-moved": ["elsewhere", "elsewhere/tmp"]}.get(what)
    if what == "recorded-by-another" and when == "after-the-record":  # before it, this begin's own replaced theirs
        left = [BEGUN]
    assert (_tree(root / "r04") if (root / "r04").exists() else None) == left, err


@pytest.mark.parametrize("command, keep", [("prune", "2"), ("prune", "0"), ("begin", "3")])
@pytest.mark.parametrize("when", ["listed", "held", "before-the-delete", "just-before-the-mark", "at-the-mark"])
def test_a_round_begun_again_before_its_first_removal_is_kept(
    tmp_path, capsys, monkeypatch, command, keep, when, no_root_lock
):
    """A real begin that adds a lane to an older round after prune or begin listed it,
    up to the instant the round is marked, keeps the round whole and unmarked; when it
    came before that instant the mark is never set, so no kill can leave it. The warning
    of a prune --keep 0 says that the root is kept too."""
    root = _whole_rounds(tmp_path)
    ran, inode = [], os.lstat(root / "r01").st_ino
    marks, real_fchmod = [], os.fchmod

    def fchmod(fd, mode):
        if os.fstat(fd).st_ino == inode:
            marks.append(bool(mode & stat.S_ISVTX))
        real_fchmod(fd, mode)

    monkeypatch.setattr(os, "fchmod", fchmod)

    def begin_again():
        if not ran:
            ran.append(subprocess.run(
                [CHILD_PYTHON, "-B", review_scratch.__file__, *_begin_argv(root, "r01", "--lane", "sec-x", "--keep", "9")],
                capture_output=True, text=True, timeout=60,
            ))

    def then(name, real, before=False, only=lambda *args: True):
        def call(*args, **kwargs):
            if before and only(*args):
                begin_again()
            result = real(*args, **kwargs)
            if not before and only(*args):
                begin_again()
            return result
        return call

    if when == "listed":
        monkeypatch.setattr(review_scratch, "scan_rounds", then("scan", review_scratch.scan_rounds))
    elif when == "held":
        monkeypatch.setattr(review_scratch, "_holds_listed", then("holds", review_scratch._holds_listed))
    elif when == "before-the-delete":
        monkeypatch.setattr(review_scratch, "safe_remove_at", then("remove", review_scratch.safe_remove_at, True, lambda _fd, name, *_: name == "r01"))
    elif when == "just-before-the-mark":
        # The delete's first listing of the round it opened; its first removal follows.
        monkeypatch.setattr(os, "scandir", then("scandir", os.scandir, only=lambda fd: isinstance(fd, int) and os.fstat(fd).st_ino == inode))
    else:
        monkeypatch.setattr(os, "fchmod", then("fchmod", os.fchmod, True, lambda fd, mode: mode & stat.S_ISVTX and os.fstat(fd).st_ino == inode))
    argv = ["prune", *_ARGS, str(root)] if command == "prune" else _begin_argv(root, "r04")
    rc, _out, err = run(capsys, *argv, "--keep", keep)
    assert ran[0].returncode == review_scratch.OK, ran[0].stderr
    tail = ", so the root is kept" if keep == "0" else ""
    assert rc == review_scratch.OK, err
    assert f"{command} kept {_q(root / 'r01')}: it changed after {command} listed the root{tail}\n" in err, err
    assert set(WHOLE) <= set(_tree(root / "r01")) and (root / "r01" / "sec-x" / "tmp").is_dir(), err
    assert not _marked(root / "r01") and marks == ([True, False] if when == "at-the-mark" else []), marks


def _begin_again_at(monkeypatch, root, when):
    """At that point of prune's removal of r03, run a real begin that adds a lane to it,
    once; its result is put in the list returned."""
    round_ino, ran = os.lstat(root / "r03").st_ino, []

    def begin_again():
        if not ran:
            _past_a_ctime_tick()  # so the new record's ctime differs from the listed one's
            ran.append(subprocess.run(
                [CHILD_PYTHON, "-B", review_scratch.__file__, *_begin_argv(root, "r03", "--lane", "sec-x", "--keep", "9")],
                capture_output=True, text=True, timeout=60,
            ))

    def around(real, fits, before=True):
        def call(*args, **kwargs):
            if before and fits(*args):
                begin_again()
            result = real(*args, **kwargs)
            if not before and fits(*args):
                begin_again()
            return result
        return call

    named = lambda _fd, name, *_: name == "r03"  # noqa: E731
    if when in ("before-the-check", "after-the-check"):
        monkeypatch.setattr(review_scratch, "_holds_listed", around(review_scratch._holds_listed, named, when.startswith("before")))
    elif when == "before-the-delete":
        monkeypatch.setattr(review_scratch, "safe_remove_at", around(review_scratch.safe_remove_at, named))
    else:
        monkeypatch.setattr(os, "scandir", around(os.scandir, lambda fd: isinstance(fd, int) and os.fstat(fd).st_ino == round_ino, False))
    return ran


def _assert_r03_kept_by_its_begin(root, ran, rc, err):
    assert ran[0].returncode == review_scratch.OK, ran[0].stderr
    assert rc == review_scratch.OK and _rounds(root) == ["r03"], err
    assert f"prune kept {_q(root / 'r03')}: it changed after prune listed the root, so the root is kept\n" in err, err
    assert {*WHOLE, "sec-x/tmp"} <= set(_tree(root / "r03")) and not _marked(root / "r03"), err


@pytest.mark.parametrize("same", [None, "st_ino", "st_ctime_ns"])
@pytest.mark.parametrize("when", ["before-the-check", "after-the-check", "before-the-delete", "just-before-the-mark"])
def test_a_round_begun_again_with_the_same_date_is_kept_without_the_root_lock(
    tmp_path, capsys, monkeypatch, when, same, no_root_lock
):
    """Another round dated ahead gives a begin on r03 the date r03 had when prune
    --keep 0 listed it. The record begin put in place, also one with the inode of the
    listed one (as a second begin's can have) or with its ctime (made within one clock
    tick), still keeps the round, whole, and the root."""
    root = _whole_rounds(tmp_path)
    ahead = int(time.time()) + 90_000
    _date(root / "r02", begun=ahead)
    _date(root / "r03", begun=ahead + 1)
    dated, real_stat = os.lstat(root / "r03" / BEGUN).st_mtime_ns, os.stat

    def one_value(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if isinstance(path, int) or os.path.basename(path) != BEGUN:
            return st
        return _fake_stat(st, **{"st_mtime_ns": st.st_mtime_ns, "st_ctime_ns": st.st_ctime_ns, same: 1})

    if same:
        monkeypatch.setattr(review_scratch.os, "stat", one_value)
    ran = _begin_again_at(monkeypatch, root, when)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "0")
    _assert_r03_kept_by_its_begin(root, ran, rc, err)
    assert os.lstat(root / "r03" / BEGUN).st_mtime_ns == dated  # else the date alone would keep it


@pytest.mark.usefixtures("_owner_bits_back")
@pytest.mark.parametrize(("record", "when"), [
    ("absent", "before-the-delete"), ("absent", "just-before-the-mark"),
    pytest.param("unreadable", "just-before-the-mark", marks=needs_non_root),
])
def test_a_round_begun_again_is_kept_when_prune_read_no_record_to_compare(
    tmp_path, capsys, monkeypatch, record, when, no_root_lock
):
    """With no begin record on r03 when prune --keep 0 listed it, or one prune cannot read
    before it repairs the round's mode, the new record's date alone keeps the round."""
    root = _whole_rounds(tmp_path)
    ran = _begin_again_at(monkeypatch, root, when)
    if record == "absent":
        (root / "r03" / BEGUN).unlink()
    else:
        os.chmod(root / "r03", 0)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "0")
    _assert_r03_kept_by_its_begin(root, ran, rc, err)


@pytest.mark.parametrize(("when", "stuck"), [
    (None, False), ("before-the-delete", False), ("just-before-the-mark", False), ("before-the-delete", True),
])
def test_the_retry_of_a_failed_round_keeps_one_begun_again(tmp_path, capsys, monkeypatch, when, stuck, no_root_lock):
    """prune --keep 0 could not open r03 at first and tries it once more after the other
    children: a real begin on it by then keeps it, whole, and its first failure is not
    reported, unless it still cannot be opened; untouched, it is removed."""
    root = _whole_rounds(tmp_path)
    real_reopen, real_children = review_scratch._reopen_dir_at, review_scratch.prune_root_children
    main, failed, ran = [True], [], []

    def reopen(parent_fd, name, *args, **kwargs):
        if (main or stuck) and name == "r03":
            failed.append(name)
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        return real_reopen(parent_fd, name, *args, **kwargs)

    def children(*args, **kwargs):
        main.clear()
        if when:
            ran.append(_begin_again_at(monkeypatch, root, when))
        return real_children(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "_reopen_dir_at", reopen)
    monkeypatch.setattr(review_scratch, "prune_root_children", children)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "0")
    assert failed == ["r03"] * (4 if stuck else 2), err
    if stuck:
        assert rc == review_scratch.DELETE_FAILED and f"failed={_q(root / 'r03')}: \"OSError: [Errno {errno.EMFILE}]" in err, err
        assert ran[0][0].returncode == review_scratch.OK and "it changed after" not in err, err
        assert {*WHOLE, "sec-x/tmp"} <= set(_tree(root / "r03")) and not _marked(root / "r03"), err
    elif when:
        _assert_r03_kept_by_its_begin(root, ran[0], rc, err)
        assert "failed=" not in err, err
    else:
        assert rc == review_scratch.OK and " skipped=- root=removed\n" in err and not root.exists(), err


@pytest.mark.parametrize("unreadable", [False, True], ids=["", "r03-unreadable"])
def test_the_retry_keeps_the_failures_of_a_round_begun_again_once_partly_deleted(
    tmp_path, capsys, monkeypatch, unreadable, no_root_lock
):
    """A begin that passed its mark check before prune --keep 0 deleted part of r03 writes
    its record just before the retry opens the round: exit 4, with the entry that could not
    go and the round in failed=, and r03 is called partly deleted, or, when it cannot be read
    after the retry, neither that nor begun again. r02, which prune never opened, is begun
    again in the same run: it is kept whole with no failure."""
    root = _whole_rounds(tmp_path)
    real_unlink, real_reopen, real_stat = os.unlink, review_scratch._reopen_dir_at, os.stat
    real_children = review_scratch.prune_root_children
    retrying, begun, blind = [], [], []

    def unlink(name, *args, **kwargs):
        if name == "g" and os.fstat(kwargs["dir_fd"]).st_ino == stuck:
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
        return real_unlink(name, *args, **kwargs)

    def reopen(parent_fd, name, *args, **kwargs):
        if name == "r02" and not retrying:
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        if name in ("r02", "r03") and retrying and name not in begun:
            begun.append(name)
            round_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY, dir_fd=parent_fd)
            _past_a_ctime_tick()
            review_scratch.write_begin_record(str(root), parent_fd, round_fd, name)
            os.close(round_fd)
        return real_reopen(parent_fd, name, *args, **kwargs)

    def children(*args, **kwargs):
        retrying.append(True)
        return real_children(*args, **kwargs)

    def changed_state(root_fd, name, begun_again):
        blind[:] = [name] if unreadable else []
        try:
            return real_state(root_fd, name, begun_again)
        finally:
            blind.clear()

    def stat_(path, *args, **kwargs):
        if blind == ["r03"] == [path]:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return real_stat(path, *args, **kwargs)

    stuck, real_state = os.lstat(root / "r03" / "clone").st_ino, review_scratch._changed_round_state
    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(review_scratch.os, "stat", stat_)
    monkeypatch.setattr(review_scratch, "_reopen_dir_at", reopen)
    monkeypatch.setattr(review_scratch, "prune_root_children", children)
    monkeypatch.setattr(review_scratch, "_changed_round_state", changed_state)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "0")
    assert rc == review_scratch.DELETE_FAILED and sorted(begun) == ["r02", "r03"], err
    summary = next(line for line in err.splitlines() if line.startswith("review-scratch: prune keep="))
    assert re.findall(r'failed=("[^"]*")', summary) == [_q(root / "r03" / "clone" / "g"), _q(root / "r03")], err
    kept = f"prune kept {_q(root / 'r02')}: it changed after prune listed the root, so the root is kept\n"
    assert kept in err and err.count("it changed after prune listed") == 1, err
    assert (f"round {_q(root / 'r03')} is partly deleted and changed after prune failed" in err) is not unreadable, err
    assert set(WHOLE) <= set(_tree(root / "r02")) and not _marked(root / "r02"), err
    assert _tree(root / "r03") == [BEGUN, "clone", "clone/g"] and _marked(root / "r03"), err


@pytest.mark.parametrize("change", ["between-two-tries", "before-the-later-pass", "made-again-between-two-tries"])
def test_a_round_left_half_deleted_that_changed_is_called_partly_deleted_once(tmp_path, capsys, monkeypatch, change):
    """r03 keeps an entry prune --keep 0 could not remove and gets a new one between the main
    pass's two tries, or before the later pass: failed= names it, and one line calls it partly
    deleted. A whole round made in its place by then is not called that."""
    root = _whole_rounds(tmp_path)
    real_unlink, real_reopen, real_children = os.unlink, review_scratch._reopen_dir_at, review_scratch.prune_root_children
    stuck, opened, again = os.lstat(root / "r03" / "clone").st_ino, [], change.startswith("made-again")

    def unlink(name, *args, **kwargs):
        if name == "g" and "dir_fd" in kwargs and os.fstat(kwargs["dir_fd"]).st_ino == stuck:
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
        return real_unlink(name, *args, **kwargs)

    def put_in():
        _past_a_ctime_tick()
        if again:
            os.rename(root / "r03", tmp_path / "gone")
            (root / "r03").mkdir(mode=0o700)
        (root / "r03" / "late").touch()

    def reopen(parent_fd, name, *args, **kwargs):
        if name == "r03":
            opened.append(name)
            if len(opened) == 2 and change != "before-the-later-pass":
                put_in()
        return real_reopen(parent_fd, name, *args, **kwargs)

    def children(*args, **kwargs):
        if change == "before-the-later-pass":
            put_in()
        return real_children(*args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(review_scratch, "_reopen_dir_at", reopen)
    monkeypatch.setattr(review_scratch, "prune_root_children", children)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "0")
    assert rc == review_scratch.DELETE_FAILED and f"failed={_q(root / 'r03')}" in err, err
    line = (
        f"review-scratch: warning: round {_q(root / 'r03')} is partly deleted and changed after prune failed to remove "
        "it; the next prune or begin removes what is left of it, with anything put in it since"
    )
    assert err.splitlines().count(line) == err.count("is partly deleted") == (0 if again else 1), err
    assert (root / "r03" / "late").is_file() and _marked(root / "r03") is not again, err


@pytest.mark.parametrize("command", ["prune", "begin"])
@pytest.mark.parametrize("finished", [True, False], ids=["the-other-prune-finished", "the-other-prune-stopped"])
def test_a_round_two_prunes_delete_is_called_partly_deleted_only_while_it_is_left(
    tmp_path, capsys, monkeypatch, no_root_lock, finished, command
):
    """Between the two tries of a prune --keep 0, or a begin --keep 1, on r03, another prune removes
    the entry it failed on. When that prune then removes r03 too, r03 is pruned, prune's root goes and
    no line calls r03 partly deleted; when it stops there, the line stays."""
    root = _whole_rounds(tmp_path)
    real_unlink, real_reopen = os.unlink, review_scratch._reopen_dir_at
    real_left, opened = review_scratch.leftovers_still_present, []
    clone = root / "r03" / "clone"
    stuck = os.lstat(clone).st_ino

    def unlink(name, *args, **kwargs):
        if name == "g" and "dir_fd" in kwargs and os.fstat(kwargs["dir_fd"]).st_ino == stuck:
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
        return real_unlink(name, *args, **kwargs)

    def reopen(parent_fd, name, *args, **kwargs):
        if name == "r03":
            opened.append(name)
            if len(opened) == 2:
                _past_a_ctime_tick()
                real_unlink(clone / "g")
                clone.rmdir()
        return real_reopen(parent_fd, name, *args, **kwargs)

    def left(*args):
        if finished and (root / "r03").exists():
            other = subprocess.run(
                [CHILD_PYTHON, "-B", review_scratch.__file__, "prune", *_ARGS, str(root), "--keep", "9"],
                capture_output=True, text=True, timeout=60,
            )
            assert other.returncode == 0 and "pruned=r03 " in other.stderr, other.stderr
        return real_left(*args)

    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(review_scratch, "_reopen_dir_at", reopen)
    monkeypatch.setattr(review_scratch, "leftovers_still_present", left)
    argv = ["prune", *_ARGS, str(root), "--keep", "0"] if command == "prune" else _begin_argv(root, "r04", "--keep", "1")
    rc, out, err = run(capsys, *argv)
    assert len(opened) == 2 and rc == (0 if finished else review_scratch.DELETE_FAILED), err
    pruned = err.partition(" pruned=")[2].split()[0].split(",") if command == "prune" else json.loads(out)["pruned"]
    assert ("r03" in map(os.path.basename, pruned)) is finished, err
    assert err.count(f"round {_q(root / 'r03')} is partly deleted and changed after {command} failed") == (not finished), err
    removed = finished and command == "prune"
    assert root.exists() is not removed and (" root=removed" in err) is removed, err


@pytest.mark.parametrize("outcome", ["made-again", "not-removed"])
def test_a_round_made_again_on_its_old_inode_after_the_later_pass_is_named_as_late(
    tmp_path, capsys, monkeypatch, outcome
):
    """prune --keep 0 could not open r03 at first; its later pass removes it, and the round
    made at that name by the last look has the listed inode with a later change time. A round
    the later pass could not remove changed too, and is only named as failed."""
    root = _whole_rounds(tmp_path)
    real_reopen, real_children = review_scratch._reopen_dir_at, review_scratch.prune_root_children
    again, main = outcome == "made-again", [True]

    def reopen(parent_fd, name, *args, **kwargs):
        if main and name == "r03":
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        return real_reopen(parent_fd, name, *args, **kwargs)

    def children(*args, **kwargs):
        main.clear()
        _past_a_ctime_tick()  # so a round the pass changes differs from the listing
        result = real_children(*args, **kwargs)
        assert (root / "r03").exists() is not again
        if again:
            _past_a_ctime_tick()
            (root / "r03").mkdir(mode=0o700)
            listed, made = kwargs["listed"], os.lstat(root / "r03")
            assert made.st_ctime_ns != listed["r03"][2]
            listed["r03"] = (made.st_dev, made.st_ino, *listed["r03"][2:])  # the filesystem reused the inode
        else:
            assert os.lstat(root / "r03").st_ctime_ns != kwargs["listed"]["r03"][2]
        return result

    monkeypatch.setattr(review_scratch, "_reopen_dir_at", reopen)
    monkeypatch.setattr(review_scratch, "prune_root_children", children)
    if not again:
        real_rmdir = os.rmdir

        def rmdir(name, *args, **kwargs):
            if name == "r03":
                raise OSError(errno.EBUSY, os.strerror(errno.EBUSY))
            return real_rmdir(name, *args, **kwargs)

        monkeypatch.setattr(os, "rmdir", rmdir)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "0")
    assert err.splitlines().count(_late_round_line(root / "r03")) == err.count("a round made after") == again, err
    assert (f"failed={_q(root / 'r03')}" in err) is not again and (root / "r03").is_dir(), err
    assert rc == review_scratch.DELETE_FAILED, err


@needs_non_root
@pytest.mark.parametrize("mode", [0o700, 0o500, 0], ids=oct)
def test_an_untouched_round_is_removed_also_after_its_mode_is_repaired(tmp_path, capsys, no_root_lock, mode):
    """The repair changes the round's own times, and with mode 0 it is what lets prune
    read the begin record at all: neither is a new begin."""
    root = _whole_rounds(tmp_path)
    for label in ("r01", "r03"):
        os.chmod(root / label, mode)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "0")
    assert rc == review_scratch.OK and " root=removed" in err and not root.exists(), err


def test_a_changed_round_prune_kept_that_is_gone_by_its_report_is_not_called_pruned(tmp_path, capsys, monkeypatch):
    root = _whole_rounds(tmp_path)
    real_scan, real_leftovers = review_scratch.scan_rounds, review_scratch.leftovers_still_present

    def scan(*args, **kwargs):
        listed = real_scan(*args, **kwargs)
        _past_a_ctime_tick()  # so the write's ctime differs from the listing's
        (root / "r01" / "late").touch()
        return listed

    def leftovers(*args):
        shutil.rmtree(root / "r01")  # another process removes it
        return real_leftovers(*args)

    monkeypatch.setattr(review_scratch, "scan_rounds", scan)
    monkeypatch.setattr(review_scratch, "leftovers_still_present", leftovers)
    rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "1")
    assert rc == review_scratch.OK and "review-scratch: prune keep=1 kept=r03 pruned=r02 skipped=r01\n" in err, err


# begin, prune and end take one lock on the root for the whole command.

def _until(check, seconds=20):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "never happened"
        time.sleep(0.005)


class _Held:
    """prune --keep 1 in a forked child that stops just before, and again just after, its
    first call of the os function named whose arguments fit, until let go."""

    def __init__(self, root, flags, name, fits=lambda *args: True):
        self.flags = flags
        flags.mkdir()

        def child():
            real, seen = getattr(os, name), []

            def hold(point):
                (flags / f"{point}.at").touch()
                _until((flags / point).exists, 60)  # never for good, should pytest be killed

            def call(*args, **kwargs):
                first = not seen and fits(*args)
                if first:
                    seen.append(args)
                    hold("before")
                real(*args, **kwargs)
                if first:
                    hold("after")

            setattr(os, name, call)
            sys.stdout = sys.stderr = open(os.devnull, "w")
            os._exit(review_scratch.main(["prune", *_ARGS, str(root), "--keep", "1"]))

        self.process = multiprocessing.get_context("fork").Process(target=child, daemon=True)
        self.process.start()

    def reached(self, name):
        _until((self.flags / f"{name}.at").exists)

    def let_go(self, name):
        (self.flags / name).touch()


class _Started:
    """A command in a forked child, which shows when it first waits for the root."""

    def __init__(self, base, *argv):
        self.waits, self.out, self.err = (base.with_suffix(kind) for kind in (".waits", ".out", ".err"))

        def child():
            real = time.sleep

            def sleep(seconds):
                self.waits.touch()
                real(seconds)

            time.sleep = sleep
            with open(self.out, "w") as sys.stdout, open(self.err, "w") as sys.stderr:
                rc = review_scratch.main(list(argv))
            os._exit(rc)

        self.process = multiprocessing.get_context("fork").Process(target=child, daemon=True)
        self.process.start()

    def ended_or_waits(self):
        """Return once it can go no further by itself: without the lock it runs to its end."""
        _until(lambda: self.waits.exists() or self.process.exitcode is not None)

    def result(self):
        self.process.join(60)
        return self.process.exitcode, self.out.read_text(), self.err.read_text()


@pytest.mark.parametrize("case", ["a-second-prune", "killed-after-the-mark", "a-second-begin"])
def test_no_third_command_or_kill_loses_a_round_begun_beside_a_prune(tmp_path, capsys, case):
    """Real processes: prune X stops just before it marks r02, a begin of a
    lane in r02 runs, and another prune or begin runs or X is killed. Each lane a begin
    handed out is still there at the end, in an unmarked round every later prune keeps."""
    root = _whole_rounds(tmp_path, labels=("r02", "r03"))
    first = _Held(root, tmp_path / "x", "fchmod", lambda _fd, mode: mode & stat.S_ISVTX)
    lane = lambda name: _Started(tmp_path / name, *_begin_argv(root, "r02", "--lane", name, "--keep", "9"))  # noqa: E731
    prune = ["prune", *_ARGS, str(root), "--keep", "1"]
    first.reached("before")
    other = None
    begins = [lane("z")]
    begins[0].ended_or_waits()
    first.let_go("before")
    first.reached("after")
    if case == "killed-after-the-mark":
        first.process.terminate()
    else:
        other = lane("y") if case == "a-second-begin" else _Started(tmp_path / "p", *prune)
        other.ended_or_waits()
        if case == "a-second-begin":
            begins.append(other)
    first.let_go("after")
    first.process.join(60)
    lane_tmps = []
    for begin in begins:
        rc, out, err = begin.result()
        assert rc == review_scratch.OK, err
        lane_tmps.append(Path(json.loads(out)["lane_tmp"]))
    if other is not None:
        assert first.process.exitcode == review_scratch.OK
        assert other.result()[0] == review_scratch.OK, other.result()
    else:
        assert first.process.exitcode == -signal.SIGTERM
    assert run(capsys, *prune)[0] == review_scratch.OK
    assert all(path.is_dir() for path in lane_tmps) and not _marked(root / "r02"), _tree(root)


_COMMANDS = {
    "begin": lambda root: _begin_argv(root, "r04", "--keep", "2"),
    "begin-lane": lambda root: _begin_argv(root, "r02", "--lane", "sec-x", "--keep", "2"),
    "prune": lambda root: ["prune", *_ARGS, str(root), "--keep", "1"],
    "prune-0": lambda root: ["prune", *_ARGS, str(root), "--keep", "0"],
    "end": lambda root: ["end", *_ARGS, str(root), "--label", "r01"],
}


def _lock(path):
    fd = os.open(path, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def _snapshot(root):
    return sorted(
        (str(path), st.st_ino, st.st_mode, st.st_mtime_ns, st.st_ctime_ns)
        for path in [root, *root.rglob("*")] for st in [os.lstat(path)]
    )


@pytest.mark.parametrize("command", _COMMANDS)
@pytest.mark.parametrize("replaced", [False, True], ids=["one-root", "replaced-after-80-s"])
def test_a_command_waits_for_the_root_then_refuses_and_changes_nothing(tmp_path, capsys, monkeypatch, command, replaced):
    """One limit covers the whole wait, also when the root is replaced late in it and
    another command holds the new one too."""
    root = _whole_rounds(tmp_path)
    argv = _COMMANDS[command](root)
    before = _snapshot(root)
    held = [_lock(root)]
    slept = []
    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])

    def sleep(seconds):
        assert sum(slept) < 300, "it waits without a limit"
        slept.append(seconds)
        now[0] += seconds
        if replaced and len(held) == 1 and sum(slept) > 80:
            os.rename(root, root.parent / "old")
            shutil.copytree(root.parent / "old", root)
            held.append(_lock(root))
            before[:] = _snapshot(root)

    monkeypatch.setattr(time, "sleep", sleep)
    try:
        rc, out, err = run(capsys, *argv)
    finally:
        for fd in held:
            os.close(fd)
    name = argv[0]
    assert rc == review_scratch.REFUSED and out == "", err
    assert err == (
        f"review-scratch: refused: another review-scratch command is working in root {_q(root)}; {name} waited "
        f"90 s and removed and made no round; re-run {name} once that command has ended\n"
    )
    assert len(held) == 1 + replaced and 89 < sum(slept) < 90.5 and _snapshot(root) == before, sum(slept)
    rc, _out, err = run(capsys, *argv)
    assert rc == review_scratch.OK, err


@pytest.mark.parametrize("command", _COMMANDS)
def test_a_command_goes_on_with_what_it_finds_once_the_root_is_free(tmp_path, capsys, monkeypatch, command):
    """What it decides on is read after the wait: here the round it would have kept or
    removed was begun again, or, for end, made, by the command it waited for."""
    root = _whole_rounds(tmp_path, ("r02", "r03") if command == "end" else ("r01", "r02", "r03"))
    held = [_lock(root)]

    def sleep(_seconds):
        if held:
            (root / "r01").mkdir(mode=0o700, exist_ok=True)
            _date(root / "r01", begun=9_000)
            (root / "r05").mkdir(mode=0o700)
            _date(root / "r05", begun=8_000)
            os.close(held.pop())

    monkeypatch.setattr(time, "sleep", sleep)
    rc, _out, err = run(capsys, *_COMMANDS[command](root))
    assert rc == review_scratch.OK and not held, err
    left = {"begin": ["r01", "r04"], "begin-lane": ["r01", "r02"], "prune": ["r01"], "prune-0": None, "end": ["r02", "r03", "r05"]}[command]
    assert (_rounds(root) if root.exists() else None) == left, err


@pytest.mark.parametrize("command", _COMMANDS)
@pytest.mark.parametrize("when", ["then-free", "still-held", "just-before-the-lock"])
@pytest.mark.parametrize("what", ["removed", "moved-aside", "made-again"])
def test_a_root_gone_before_it_is_locked_is_never_worked_in(tmp_path, capsys, monkeypatch, command, when, what):
    """The lock of a directory that is no longer the root is not the root's: the command
    opens what is at the path, or finds the root absent, and leaves the old one alone.
    The root goes while the command waits, or between its open and the lock it gets at once."""
    if what == "removed":
        _skip_where_an_open_directory_must_stay()
    root = _whole_rounds(tmp_path)
    old = root.parent / (f"{review_scratch.SWEEPING_PREFIX}{TAG}-424242-0badc0de" if what == "moved-aside" else "old")
    held = [] if when == "just-before-the-lock" else [_lock(root)]
    before, waits, real = [], [], fcntl.flock

    def go():
        if before:
            return
        os.rename(root, old)
        if what == "removed":
            shutil.rmtree(old)
        else:
            if what == "made-again":
                shutil.copytree(old, root)
                _date(root / "r02", begun=9_000)
            before.append(_tree(old))
        before.append(None)
        if when == "then-free":
            os.close(held.pop())

    def sleep(_seconds):
        waits.append(None)
        assert len(waits) < 100, "it waits for a root that is gone"
        go()

    def flock(fd, operation):
        if when == "just-before-the-lock":
            go()
        real(fd, operation)

    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(fcntl, "flock", flock)
    fds = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
    rc, out, err = run(capsys, *_COMMANDS[command](root))
    if fds is not None:
        assert len(os.listdir("/proc/self/fd")) == fds - (when == "then-free"), "a root descriptor was left open"
    for fd in held:
        os.close(fd)
    assert "another review-scratch command" not in err, err
    if what != "removed":
        assert _tree(old) == before[0], err
    if what == "moved-aside" and command.startswith("begin"):
        assert rc == review_scratch.REFUSED and "root moved aside by a sweep" in err and not root.exists(), err
        return
    assert rc == review_scratch.OK, err
    if what == "made-again":
        left = {"begin": ["r02", "r04"], "begin-lane": ["r02", "r03"], "prune": ["r02"], "prune-0": None, "end": ["r02", "r03"]}[command]
        assert (_rounds(root) if root.exists() else None) == left, err
    elif command.startswith("begin"):
        assert _rounds(root) == [{"begin": "r04", "begin-lane": "r02"}[command]] and json.loads(out), err
    else:
        assert not root.exists() and ("absent=" in err or "kept=- pruned=- skipped=-" in err), err


@pytest.mark.parametrize("command", _COMMANDS)
def test_a_root_that_moves_at_every_open_is_refused_in_the_end(tmp_path, capsys, monkeypatch, command):
    root = _whole_rounds(tmp_path)
    before, asked = _tree(root), []
    monkeypatch.setattr(review_scratch, "_root_moved", lambda *_args: asked.append(1) or True)
    rc, out, err = run(capsys, *_COMMANDS[command](root))
    assert rc == review_scratch.REFUSED and out == "" and "refused: root moved while " in err, err
    assert len(asked) == 5 and _tree(root) == before, asked


@pytest.mark.parametrize("times", [1, review_scratch.ROOT_LOCK_OPENS - 1, review_scratch.ROOT_LOCK_OPENS])
def test_a_new_root_that_goes_before_its_lock_is_made_again_a_few_times(tmp_path, capsys, monkeypatch, times):
    """The root begin just made and opened is removed before begin locks it, the first times."""
    _skip_where_an_open_directory_must_stay()
    root = tmp_path / f"pact-review-{TAG}"
    real, made = review_scratch.ensure_private_root, []

    def ensure_private_root(*args, **kwargs):
        fd = real(*args, **kwargs)
        made.append(1)
        if len(made) <= times:
            os.rmdir(root)
        return fd

    monkeypatch.setattr(review_scratch, "ensure_private_root", ensure_private_root)
    rc, out, err = run(capsys, *_begin_argv(root, "r01"))
    if times < review_scratch.ROOT_LOCK_OPENS:
        assert rc == review_scratch.OK and len(made) == times + 1 and _rounds(root) == ["r01"] and json.loads(out), err
    else:
        assert rc == review_scratch.REFUSED and len(made) == times and out == "" and not root.exists(), err
        assert f"refused: {review_scratch.root_moved_refusal(str(root))}" in err, err


@pytest.mark.parametrize("command", _COMMANDS)
@pytest.mark.parametrize("name", ["ENOTSUP", "ENOLCK", "EINVAL", "EBADF", "ENOSYS", "EACCES", "EIO"])
def test_without_lock_support_a_command_works_as_before_and_says_nothing(tmp_path, capsys, monkeypatch, command, name):
    outputs = []
    for supported in ("yes", "not"):
        base = tmp_path / supported
        base.mkdir()
        root = _whole_rounds(base)

        def flock(_fd, _operation):
            raise OSError(getattr(errno, name), os.strerror(getattr(errno, name)))

        with monkeypatch.context() as mp:
            if supported == "not":
                mp.setattr(fcntl, "flock", flock)
                mp.setattr(review_scratch, "ROOT_LOCK_SECONDS", 0)  # an error taken for a held lock fails at once
            rc, _out, err = run(capsys, *_COMMANDS[command](root))
        assert rc == review_scratch.OK, err
        outputs.append((re.sub(r"free=\S+ tmpdir_len=\d+", "", err.replace(str(base), "")), _tree(root) if root.exists() else None))
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize("command", _COMMANDS)
def test_the_root_stays_locked_until_the_last_change_and_is_free_after(
    tmp_path, capsys, monkeypatch, request, command
):
    """At each directory made, name replaced, entry removed and time set after the lock
    is taken, the removal of the root included, another command finds the root locked; no child process inherits the
    lock, and taking it changes no time."""
    if sys.platform == "darwin" and command == "prune-0":
        pytest.skip("an open directory cannot be removed there, so prune lets the root go first")
    root = _whole_rounds(tmp_path)
    probe = os.open(root, os.O_RDONLY)
    request.addfinalizer(lambda: os.close(probe))
    real_lock, seen, taken = review_scratch._lock_root, [], []

    def lock_root(fd, *args):
        before = os.fstat(fd)
        done = real_lock(fd, *args)
        after = os.fstat(fd)
        taken.append((
            done, os.get_inheritable(fd),
            (before.st_atime_ns, before.st_mtime_ns, before.st_ctime_ns) == (after.st_atime_ns, after.st_mtime_ns, after.st_ctime_ns),
        ))
        return done

    def busy():
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(probe, fcntl.LOCK_UN)
        return False

    def around(name, real):
        def call(*args, **kwargs):
            if taken:
                seen.append((name, busy()))
            return real(*args, **kwargs)
        return call

    with monkeypatch.context() as mp:
        mp.setattr(review_scratch, "_lock_root", lock_root)
        for name in ("mkdir", "replace", "unlink", "rmdir", "utime"):
            mp.setattr(os, name, around(name, getattr(os, name)))
        rc, _out, err = run(capsys, *_COMMANDS[command](root))
    assert rc == review_scratch.OK, err
    assert taken == [(True, False, True)] and seen and all(held for _name, held in seen), (taken, seen)
    assert not busy() and (command == "prune-0") == (not root.exists())


def test_begin_judges_the_roots_mode_as_it_is_once_it_holds_the_lock(tmp_path, capsys, monkeypatch):
    """A root private at begin's first look and opened to others while begin waited is
    judged as it is under the lock: an others-writable round in it is not trusted."""
    root = _whole_rounds(tmp_path)
    os.chmod(root / "r01", 0o777)
    real_lock, modes = review_scratch._lock_root, []

    def lock_root(fd, *args):
        os.chmod(root, 0o755)
        done = real_lock(fd, *args)
        modes.append(stat.S_IMODE(os.fstat(fd).st_mode))
        return done

    monkeypatch.setattr(review_scratch, "_lock_root", lock_root)
    rc, _out, err = run(capsys, *_begin_argv(root, "r04", "--keep", "1"))
    assert rc == review_scratch.OK and modes == [0o755] and stat.S_IMODE(os.lstat(root).st_mode) == 0o700, err
    assert _rounds(root) == ["r01", "r04"] and f"skipped {_q(root / 'r01')}: " in err, err


def test_begin_that_cannot_set_the_mode_of_its_locked_root_exits_1_and_changes_nothing(tmp_path, capsys, monkeypatch):
    root = _whole_rounds(tmp_path)
    before, ino, real = _snapshot(root), os.lstat(root).st_ino, os.fchmod

    def fchmod(fd, mode):
        if os.fstat(fd).st_ino == ino:
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
        real(fd, mode)

    monkeypatch.setattr(os, "fchmod", fchmod)
    rc, out, err = run(capsys, *_begin_argv(root, "r04", "--keep", "1"))
    assert (rc, out) == (review_scratch.USAGE, "") and _snapshot(root) == before, err
    assert err == f"review-scratch: error: cannot open root {_q(root)}: [Errno 1] Operation not permitted\n"


@pytest.mark.parametrize("mode", [0o770, 0o707], ids=["group", "other"])
@pytest.mark.parametrize("step", ["_lock_root", "scan_rounds"], ids=["at-the-lock", "after-the-first-check"])
def test_begin_refuses_a_root_opened_to_other_writers_before_its_first_removal(tmp_path, capsys, monkeypatch, step, mode):
    root = _whole_rounds(tmp_path)
    before, real = _tree(root), getattr(review_scratch, step)

    def opened(*args, **kwargs):
        os.chmod(root, mode)
        return real(*args, **kwargs)

    monkeypatch.setattr(review_scratch, step, opened)
    rc, out, err = run(capsys, *_begin_argv(root, "r04", "--keep", "1"))
    assert (rc, out) == (review_scratch.REFUSED, "") and "no group/other write bit" in err, err
    assert _tree(root) == before and stat.S_IMODE(os.lstat(root).st_mode) == mode, err


@pytest.mark.parametrize("filled", [False, True])
def test_a_begin_that_cannot_read_the_round_it_just_made_removes_it_only_while_empty(tmp_path, capsys, monkeypatch, filled):
    root = _whole_rounds(tmp_path)
    real, failed = os.fstat, []

    def fstat(fd):
        st = real(fd)
        if not failed and sys._getframe(1).f_code.co_name == "cmd_begin" and (root / "r04").exists() and (
            st.st_ino == os.lstat(root / "r04").st_ino
        ):
            failed.append(fd)
            if filled:
                (root / "r04" / "notes").write_text("x")
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return st

    monkeypatch.setattr(os, "fstat", fstat)
    rc, out, err = run(capsys, *_begin_argv(root, "r04", "--keep", "9"))
    assert failed and (rc, out) == (review_scratch.USAGE, ""), err
    assert (root / "r04").exists() is filled and (f"; failed={_q(root / 'r04')}" in err) is filled, err
    assert not filled or _tree(root / "r04") == ["notes"], err


def test_a_lane_begin_on_a_marked_round_says_what_became_of_it(tmp_path, capsys):
    """The round was there: the warning does not call it missing."""
    root = _whole_rounds(tmp_path)
    os.chmod(root / "r02", 0o1700)
    rc, out, err = run(capsys, *_begin_argv(root, "r02", "--lane", "sec-x", "--keep", "9"))
    assert rc == review_scratch.OK and json.loads(out)["pruned"] == [str(root / "r02")], err
    assert (
        "review-scratch: warning: round r02 was marked as being deleted, so begin removed what was left of it and "
        f"this --lane begin recreated it empty: {_q(root / 'r02')}; send the rebuild message to the round's reviewers "
        "already dispatched\n"
    ) in err, err
    assert "was missing" not in err, err


@pytest.mark.parametrize("error", [PermissionError(errno.EPERM, "no"), MemoryError()], ids=["EPERM", "memory"])
def test_a_sweeps_failed_first_removal_leaves_the_round_unmarked(tmp_path, monkeypatch, error):
    """The sweep renames that root back with the round whole, so its session keeps it."""
    root = _whole_rounds(tmp_path, labels=("r01",))
    before, fd = _tree(root), os.open(root, os.O_RDONLY)

    def fail(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(os, "unlink", fail)
    monkeypatch.setattr(os, "rmdir", fail)
    failures = []
    try:
        review_scratch.clear_dir_fd(fd, str(root), failures, [], keep=review_scratch.SESSION_MARKER, rounds="children")
    finally:
        os.close(fd)
    assert failures and _tree(root) == before and not _marked(root / "r01"), failures


def test_a_sweep_takes_no_lock(tmp_path, capsys):
    """The age rule and the marker's heartbeat protect a root in use from a sweep, not the
    lock: where an open directory can be removed, a stopped command that keeps it does not
    keep an idle root for ever."""
    root = _whole_rounds(tmp_path)
    fd = _lock(root)
    try:
        rc, _out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(tmp_path), "--orphan-hours", "24")
        assert rc == review_scratch.OK and root.exists(), err  # just made, so in use
        _skip_where_an_open_directory_must_stay()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(review_scratch, "_now", lambda: time.time() + 200 * HOUR)
            rc, _out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(tmp_path), "--orphan-hours", "24")
        assert rc == review_scratch.OK and not root.exists(), err
    finally:
        os.close(fd)


def _modes_written(monkeypatch, path):
    """The mode of every fchmod of the directory now at path, in order, as they run."""
    ino, modes, real = os.lstat(path).st_ino, [], os.fchmod

    def fchmod(fd, new):
        if os.fstat(fd).st_ino == ino:
            modes.append(new)
        real(fd, new)

    monkeypatch.setattr(os, "fchmod", fchmod)
    return modes


@pytest.mark.parametrize("command", ["end", "sweep"])
@pytest.mark.parametrize("mode, repairs", [(0o700, 0), (0o750, 0), (0o500, 1)])
def test_a_delete_changes_a_rounds_mode_only_when_the_owner_bits_are_missing(
    tmp_path, capsys, monkeypatch, command, mode, repairs
):
    """A mode written back would wipe a mark another delete set since it was read."""
    root = _whole_rounds(tmp_path, labels=("r01",))
    os.chmod(root / "r01", mode)
    modes, argv = _modes_written(monkeypatch, root / "r01"), _COMMANDS["end"](root)
    if command == "sweep":
        monkeypatch.setattr(review_scratch, "_now", lambda: time.time() + 200 * HOUR)
        argv = ["sweep", "--session", OWN, "--parent", str(tmp_path), "--orphan-hours", "24"]
    rc, _out, err = run(capsys, *argv)
    assert rc == review_scratch.OK and not (root / "r01").exists(), err
    assert [bool(new & stat.S_ISVTX) for new in modes] == [False] * repairs + [True], [oct(new) for new in modes]


@pytest.mark.parametrize("mode, written", [(0o700, []), (0o750, [0o700])])
def test_a_begin_changes_the_mode_of_a_round_it_opens_only_when_it_is_not_0700(tmp_path, capsys, monkeypatch, mode, written):
    """A sweep takes no lock, so it can mark the round between begin's read of its mode and
    a write of the same mode, which would wipe the mark."""
    root = _whole_rounds(tmp_path, labels=("r01",))
    os.chmod(root / "r01", mode)
    modes = _modes_written(monkeypatch, root / "r01")
    rc, _out, err = run(capsys, *_begin_argv(root, "r01", "--lane", "sec-x"))
    assert rc == review_scratch.OK and modes == written, (err, [oct(new) for new in modes])
    assert stat.S_IMODE(os.lstat(root / "r01").st_mode) == 0o700


@pytest.mark.parametrize("help_text, clause", [
    ("HELP_MAIN", f"another waits up to {review_scratch.ROOT_LOCK_SECONDS:g} s, then is refused (exit 2, 'another review-scratch "
                  "command is working in root'), having removed and made no round; re-run it once the other has ended."),
    ("HELP_MAIN", "begin, prune and end lock the root while they work, so that one of them at a time works in it: "),
    ("HELP_MAIN", "A killed command leaves no lock; a suspended one keeps it."),
    ("HELP_MAIN", "A sweep neither takes the lock nor waits for it."),
    ("HELP_MAIN", "Where the lock cannot be taken (some network filesystems have none), a command goes on without it. There, "
                  "or beside a command of an older version, commands can overlap: a third command, or one killed at the wrong moment, can then delete a "
                  "round that was just begun again."),
    ("HELP_MAIN", f"opens what is then at the path, up to {review_scratch.ROOT_LOCK_OPENS} times, or finds the root absent."),
])
def test_help_states_the_root_lock(help_text, clause):
    assert clause in " ".join(getattr(review_scratch, help_text).split())


def test_the_changelog_and_command_files_state_the_root_lock():
    repo = Path(__file__).resolve().parents[2]
    changelog = _changelog_entry()
    assert ("`begin`, `prune` and `end` lock the root, so one of them at a time works in it. Where the filesystem has no "
            "locks they work without one, as before.") in changelog
    assert "(`another review-scratch command is working in root`, after a wait of up to 90 s)" in changelog
    refusal = "`another review-scratch command is working in root`"
    wait = "wait for every review-scratch command of this session still running in the background to finish, then "
    commands = repo / "pact-plugin" / "commands"
    for name in ("pause", "refresh", "wrap-up"):
        text = (commands / f"{name}.md").read_text(encoding="utf-8")
        assert (f"If the prune is refused with {refusal}, {wait}run the same prune once more, and if it is refused the "
                "same way again, continue.") in text, name
    review = (commands / "peer-review.md").read_text(encoding="utf-8")
    for clause in (
        f"**Dispatch: root moved** and an {refusal} refusal follows **Dispatch: root in use**. `begin` exits 5",
        f"**Dispatch: root in use.** Nothing is wrong with the root when a `begin` is refused with {refusal}: {wait}re-run "
        "the same `begin` as **Dispatch: re-run limits** allows.",
        f"**Review scratch: root moved**; (2) {refusal}: follow **Dispatch: root in use**; (3)",
        f"If `end` is refused with {refusal}, {wait}run the same `end` once more.",
    ):
        assert clause in review, clause


@pytest.mark.parametrize("help_text, clause", [
    ("HELP_MAIN", "A round made readable to hold it open and then kept before its removal starts gets its mode back; one kept "
                  "after a failed try keeps the sticky bit and any owner permission that try added."),
    ("HELP_MAIN", "The status lines of begin and end JSON-quote their paths, and kept= names only rounds still there."),
    ("HELP_BEGIN", "One whose mount id cannot be read is not cleared either: begin warns ('cannot inspect PATH') and keeps "
                   "its exit."),
    ("HELP_BEGIN", "A begin that fails while creating its round removes only the directories it made that are still empty "
                   "and names any other in failed=."),
    ("HELP_SWEEP", "A delete that stops because its aside's name no longer holds the root is not in swept: 'sweep gave up on "
                   "ASIDE' names it and says that part of it may already be gone."),
    ("HELP_SWEEP", "The summary line's failed= names each entry relative to --parent."),
    ("HELP_SWEEP", "When a deleted root's session made a fresh root at its name meanwhile, a warning says so and that the "
                   "session's earlier rounds are lost."),
    ("HELP_SWEEP", f"A record file that would pass {review_scratch.SWEEP_CACHE_MAX_BYTES >> 20} MiB drops its "
                   "oldest records with a warning, and a later sweep judges those roots again."),
])
def test_help_states_the_rules_the_release_notes_leave_to_it(help_text, clause):
    assert clause in " ".join(getattr(review_scratch, help_text).split())


@pytest.mark.parametrize("help_text, clause", [
    ("HELP_MAIN", "is when it was last begun, never when something in it changed."),
    ("HELP_MAIN", "dated now or one second after the newest other round, whichever is later: a begin that adds a lane to "
                  "an older round makes that round the newest, and a clock set back never makes an older round win."),
    ("HELP_MAIN", "ranks behind every round with one, and among those the higher number is newer."),
    ("HELP_MAIN", "A round begun again after prune or begin listed it is kept as one changed since. After a clock was set "
                  "back by more than 1 h, a file dated ahead keeps the root from a sweep until the clock has caught up."),
    ("HELP_BEGIN", "Begin's last step is the .pact-review-begun file that makes its round the newest"),
    ("HELP_BEGIN", "Anything but a plain file at that name in an existing round is refused (exit 2, 'begin record must be "
                   "a regular file') before anything is removed."),
    ("HELP_BEGIN", "a removal that makes an earlier step fail is refused with that step's error. Either way, re-run begin."),
    ("HELP_BEGIN", "When it cannot write that file it refuses with exit 1, or 3 when the disk or quota is full ('cannot write begin record'), names what it "
                   "pruned in pruned=, and removes what it made; an existing round keeps its earlier file. A begin refused "
                   "after it wrote that file in an existing round leaves that round the newest."),
    ("HELP_BEGIN", "Where commands can overlap (see One at a time there), a prune can remove a new round until that step, "
                   "so begin then checks, with its last check of the root, that what it made is still there"),
    ("HELP_BEGIN", "(exit 2, 'another command removed this round, or started to, while begin was creating it')"),
    ("HELP_MAIN", "Just before a delete by end, prune, begin or a sweep removes the first thing from a round, it sets the "
                  "sticky bit on the round's directory; when it cannot, it removes nothing from that round and reports it."),
    ("HELP_MAIN", "A round with that bit set is never one prune or begin keeps, whatever its times and --keep: the next "
                  "prune or begin removes what a killed delete left of it, and so does an end of that round."),
    ("HELP_MAIN", "A begin, or a prune with --keep above 0, that removed a round whose bit was set when it listed the root "
                  "says so: 'COMMAND removed PATH: it was marked as being deleted (its sticky bit was set), so --keep did not "
                  "count it', except that a begin --lane says it of the round it makes again in its 'recreated it empty' warning."),
    ("HELP_MAIN", "One that still cannot be fully removed (a mount in it, say) is tried again, and named in failed= "
                  "(exit 4), by each of them."),
    ("HELP_MAIN", "it removes nothing from that round and reports it. A sticky bit you set on a round or copy onto one counts "
                  "the same."),
    ("HELP_MAIN", "Where commands can overlap, or beside a sweep, two commands can delete one round at once: what the other removes first is no failure, and failed= "
                  "can name only what is still there."),
    ("HELP_MAIN", "On a filesystem that drops the sticky bit this does not hold: what a killed delete left there can "
                  "rank as the newest round. Nor does it hold for a round that another command of the session had begun to "
                  "delete under a sweep's bit, when that sweep could remove nothing from the round and took its bit back, "
                  "and that command was then killed. Nor does it hold when a delete of a round that lacks an owner "
                  "permission, or a begin that opens a round whose mode is not 0700 (one with a group or other "
                  "permission, say), sets the round's mode just as another command sets the bit: that write can take the "
                  "bit off."),
    ("HELP_MAIN", "A command killed right after it set the bit, before its first removal, leaves a whole round with the bit "
                  "set, and the next prune or begin deletes it all the same: such a round in an aside that begin renames "
                  "back to the root's name is not kept."),
    ("HELP_MAIN", "A sweep that can remove nothing from a round takes its bit off again, unless that fails or an entry of the round vanished "
                  "before the sweep removed anything: its session may have removed that entry, or another delete. The bit "
                  "then stays, and a warning 'sweep removed nothing from round PATH but left it marked as being deleted' names the "
                  "round, which may be whole. The session's next begin or prune removes it, so first copy what is still "
                  "needed out of it to a place outside any review root. A begin that takes the root back during the sweep can "
                  "remove such a round before the warning."),
    ("HELP_BEGIN", "begin removes what is left of it together with the rounds it prunes, once its first checks (its arguments, "
                   "the root and the root's marker) have passed, lists it in pruned= and makes the round afresh. A later "
                   "refusal can still follow the removal (such as exit 3 for free space, or a root that has moved by then): the "
                   "remains are gone, and pruned= in the refusal names the round. When it cannot remove it, or, where "
                   "commands can overlap (see One at a time there) or beside a sweep, another command starts to delete the "
                   "round before begin has opened it, begin refuses (exit 2) and "
                   "does not use it; a warning says when the root was moved aside or replaced by then."),
    ("HELP_PRUNE", "with every round whose delete was started and not finished"),
    ("HELP_PRUNE", "A prune with --keep above 0 warns too when its root was moved aside or replaced by the time it ends, "
                   "and a refused one says where it now is."),
    ("HELP_PRUNE", "Every prune that is not refused and does not exit 5 names the asides of this session's tag it finds, "
                   "or warns that it could not look for them, as end does when it finds the round or the root absent, except its own root moved aside with nothing left in it."),
    ("HELP_SWEEP", "No such line comes when the directory the sweep judged is no longer at the aside's name by then; when it "
                   "leaves that name"),
])
def test_help_states_the_unfinished_delete_rules(help_text, clause):
    assert clause in " ".join(getattr(review_scratch, help_text).split())


@contextlib.contextmanager
def _full_disk(after=0, code=errno.ENOSPC):
    """No file or directory can be made once `after` of them have been, or, when it is WRITES, all can but
    nothing can be written into a file, or, when it is CLOSES, only the close of a file just made says so;
    renames and removals still work."""
    room, real_open, real_mkdir, real_close, new = [after], os.open, os.mkdir, os.close, set()

    def take(path, dir_fd=None):
        try:
            os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            if not room[0]:
                raise OSError(code, os.strerror(code), path) from None
            room[0] -= 1  # a name that is there takes no room: the call itself then says that it exists

    def open_(path, flags, *args, **kwargs):
        if flags & os.O_CREAT:
            take(path, kwargs.get("dir_fd"))
        return real_open(path, flags, *args, **kwargs)

    def mkdir(path, *args, **kwargs):
        take(path, kwargs.get("dir_fd"))
        return real_mkdir(path, *args, **kwargs)

    def write(_fd, _data):
        raise OSError(code, os.strerror(code))

    def open_noting(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if flags & os.O_CREAT:
            new.add(fd)
        return fd

    def close(fd):
        real_close(fd)
        if fd in new:
            new.remove(fd)
            raise OSError(code, os.strerror(code))

    with pytest.MonkeyPatch.context() as mp:
        if after == WRITES:
            mp.setattr(os, "write", write)
        elif after == CLOSES:
            mp.setattr(os, "open", open_noting)
            mp.setattr(os, "close", close)
        else:
            mp.setattr(os, "open", open_)
            mp.setattr(os, "mkdir", mkdir)
        yield


WRITES = "writes"
CLOSES = "closes"
FULL = " (exit 3: disk or quota full)"
UNFINISHED = "; the sweep of other sessions' review roots has not finished; to finish it run: "


def _full_disk_rig(tmp_path, tag=TAG):
    """A dead root of another session beside this session's absent one, and a round-start begin."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    dead = make_session_root(parent, "0a1b2c3d", files=("r01/f.txt",))
    root = parent / f"pact-review-{tag}"
    return parent, dead, root, ["begin", "--session", tag, "--root", str(root), "--label", "r01", "--min-free-gb", "0"]


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT], ids=["ENOSPC", "EDQUOT"])
@pytest.mark.parametrize("after, blank", [(0, False), (1, False), (WRITES, False), (WRITES, True), (CLOSES, False), (CLOSES, True)],
                         ids=["at-its-root", "at-its-marker", "writing-its-marker", "writing-over-a-blank-marker",
                              "closing-its-marker", "closing-over-a-blank-marker"])
def test_a_begin_stopped_by_a_full_disk_names_the_sweep_that_lets_the_next_begin_go_on(
    tmp_path, capsys, clock, after, blank, code
):
    """begin exits 3 before its own sweep has run; the command it names, and the prune
    peer-review runs before it, work while the disk is still full, leave no half-written
    marker, and the next begin succeeds."""
    parent, dead, root, argv = _full_disk_rig(tmp_path)
    marker = root / review_scratch.SESSION_MARKER
    if blank:
        root.mkdir(mode=0o700)
        marker.touch(mode=0o600)
    with _full_disk(after, code):
        rc, out, err = run(capsys, *argv)
        assert rc == review_scratch.BELOW_THRESHOLD and out == "" and dead.is_dir(), err
        refusal, named, command = err.splitlines()[0].partition(FULL + UNFINISHED)
        assert refusal.startswith("review-scratch: refused: cannot ") and os.strerror(code) in refusal and named, err
        assert not marker.exists(), err
        script, *sweep = shlex.split(command)[1:]
        assert script == os.path.abspath(review_scratch.__file__), err
        rc, _out, err = run(capsys, "prune", *_ARGS, str(root), "--keep", "99")
        assert rc == review_scratch.OK and not marker.exists(), err
        rc, out, err = run(capsys, *sweep)
        assert rc == review_scratch.OK and json.loads(out)["swept"] == [str(dead)] and not dead.exists(), err
    rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.OK and json.loads(out)["round_dir"] == str(root / "r01"), err


@pytest.mark.parametrize("after", [0, WRITES], ids=["creates", "writes"])
@pytest.mark.parametrize("command", ["sweep", "begin"])
def test_a_sweep_on_a_full_disk_deletes_and_leaves_its_record_file_whole(tmp_path, capsys, clock, command, after):
    """The records it cannot write are lost, never half written over the ones there. Of begin's own
    files only the marker holds data, so beside one that is there a begin needs room only to create."""
    parent, dead, root, begin = _full_disk_rig(tmp_path)
    sweep = ["sweep", "--session", TAG, "--parent", str(parent)]
    kept = make_session_root(parent, "1a1b2c3d", files=("r01/f.txt",))
    (kept / review_scratch.SESSION_MARKER).write_text("2a1b2c3d\n", encoding="utf-8")
    assert run(capsys, *begin)[0] == review_scratch.OK and not dead.exists()
    cache = root / review_scratch.SWEEP_CACHE
    records, names = cache.read_bytes(), sorted(os.listdir(root))
    assert list(json.loads(records)) == [kept.name]
    dead = make_session_root(parent, "0a1b2c3d", files=("r01/f.txt",))
    kept.rename(parent / "pact-review-3a1b2c3d")  # so this sweep has another record to write
    with _full_disk(after):
        rc, _out, err = run(capsys, *(sweep if command == "sweep" else begin))
    assert rc == (review_scratch.BELOW_THRESHOLD if (command, after) == ("begin", 0) else review_scratch.OK), err
    assert not dead.exists() and cache.read_bytes() == records and sorted(os.listdir(root)) == names, err


@pytest.mark.parametrize("why", ["lane", "disabled", "bad-orphan-age", "tag-not-8-hex", "sweep-finished", "sweep-unfinished"])
def test_a_full_disk_refusal_names_a_sweep_only_when_one_is_left_to_run(tmp_path, capsys, clock, monkeypatch, why):
    """No command for a begin that would run no sweep, or whose own sweep left nothing for it;
    one whose sweep ran out of time still names it, on the refusal's own line."""
    parent, dead, root, argv = _full_disk_rig(tmp_path, "test" if why == "tag-not-8-hex" else TAG)
    if why == "lane":
        argv += ["--lane", "sec-x"]
    elif why == "disabled":
        argv += ["--orphan-hours", "0"]
    elif why == "bad-orphan-age":
        monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "soon")
    elif why == "sweep-unfinished":
        monkeypatch.setattr(review_scratch, "SWEEP_BUDGET_SECONDS", 0)
    swept_first = why.startswith("sweep-")
    if swept_first:  # the disk fills up once the sweep has run, as begin makes its round
        real = review_scratch.ensure_private_child

        def full(*args, **kwargs):
            with _full_disk():
                return real(*args, **kwargs)

        monkeypatch.setattr(review_scratch, "ensure_private_child", full)
        rc, out, err = run(capsys, *argv)
    else:
        with _full_disk():
            rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.BELOW_THRESHOLD and out == "", err
    first = err.splitlines()[0]
    assert first.startswith("review-scratch: refused: cannot create ") and FULL in first, err
    assert dead.exists() is (why != "sweep-finished"), err
    assert any(line.startswith("review-scratch: sweep parent=") for line in err.splitlines()[1:]) is swept_first, err
    if why == "sweep-unfinished":
        assert "1 root(s) left; to finish it run: " in first and first.endswith(
            f" sweep --session {TAG} --parent {shlex.quote(str(parent))} --orphan-hours 96"
        ), err
    else:
        idle = f"; other sessions' review roots under {_q(parent)} are swept after 96 h idle"
        assert first.endswith(FULL + (idle if why == "sweep-finished" else "")) and "to finish it run" not in err, err


# What only that case's refusal says of its sweep; a sweep that finished says none of these, a lane begin nothing.
_SWEEP_SAID = {
    "disabled": "; the sweep is disabled (--orphan-hours 0)",
    "bad-orphan-age": "; the sweep did not run (PACT_REVIEW_ORPHAN_HOURS is not a number: 'soon')",
    "tag-not-8-hex": "; the sweep did not run (--session is not 8 lowercase hex characters)",
    "parent-refused": "so no sweep can run there until",
    "over-budget": "time budget with 1 root(s) left",
    "stopped": "stopped on an error before it finished",
    "not-moved": "kept 1 stale root(s) it could not move aside",
    "entry-limit": "kept 1 root(s) without judging them for a lasting reason",
}


@pytest.mark.parametrize("why, command", [
    ("finished", None), ("lane", None), ("disabled", None), ("bad-orphan-age", None), ("tag-not-8-hex", None),
    ("parent-refused", None), ("over-budget", "to finish it run: "), ("stopped", "to finish it run: "),
    ("not-moved", "to finish it run: "), ("entry-limit", "to re-check them run: "),
])
def test_a_full_disk_refusal_after_the_sweep_says_of_it_what_the_free_space_refusal_says(
    tmp_path, capsys, clock, monkeypatch, why, command
):
    said = []
    for refusal in ("free-space", "full-disk"):
        base = tmp_path / refusal
        base.mkdir(mode=0o700)
        parent, _dead, _root, argv = _full_disk_rig(base, "test" if why == "tag-not-8-hex" else TAG)
        with monkeypatch.context() as mp:
            if why == "lane":
                argv += ["--lane", "sec-x"]
            elif why == "disabled":
                argv += ["--orphan-hours", "0"]
            elif why == "bad-orphan-age":
                mp.setenv("PACT_REVIEW_ORPHAN_HOURS", "soon")
            elif why == "parent-refused":
                parent.chmod(0o777)
            elif why == "over-budget":
                mp.setattr(review_scratch, "SWEEP_BUDGET_SECONDS", 0)
            elif why == "stopped":
                mp.setattr(review_scratch, "sweep_parent", lambda *_a, **_k: _raise())
            elif why == "not-moved":
                mp.setattr(review_scratch, "_rename_noreplace_at", lambda *_a: _raise_eperm())
            elif why == "entry-limit":
                mp.setattr(review_scratch, "WALK_LIMIT", 1)
            real = review_scratch.ensure_private_child

            def full(*args, real=real, **kwargs):
                with _full_disk():
                    return real(*args, **kwargs)

            if refusal == "full-disk":
                mp.setattr(review_scratch, "ensure_private_child", full)
            else:
                argv[argv.index("--min-free-gb") + 1] = "1e9"
            rc, out, err = run(capsys, *argv)
        assert rc == review_scratch.BELOW_THRESHOLD and out == "", err
        first, *lines = err.splitlines()
        end = FULL if refusal == "full-disk" else "override with --min-free-gb or PACT_REVIEW_MIN_FREE_GB"
        _head, found, hint = first.partition(end)
        assert found and (command is None or command in hint) and (" run: " in hint) is (command is not None), err
        assert [case for case, text in _SWEEP_SAID.items() if text in hint] == [why] * (why in _SWEEP_SAID), err
        assert (hint == "") is (why == "lane"), err
        said.append([text.replace(str(parent), "PARENT") for text in (hint, *lines)])
    assert said[0] == said[1], said


def _no_room(*_args, **_kwargs):
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


def _idle_own_aside(parent):
    """An aside of this session's root, idle past the orphan age, which the sweep command deletes."""
    root = make_session_root(parent, TAG, files=("r01/f.txt",))
    return root.rename(parent / f"{review_scratch.SWEEPING_PREFIX}{TAG}-1-0badc0de")


def test_a_begin_makes_no_new_root_when_only_the_rename_back_hits_a_full_disk(tmp_path, capsys, clock, monkeypatch):
    """A new root would leave the earlier rounds aside; the next begin renames them back."""
    parent, _dead, root, argv = _full_disk_rig(tmp_path)
    aside = _idle_own_aside(parent)
    with monkeypatch.context() as mp:
        mp.setattr(review_scratch, "_rename_noreplace_at", _no_room)
        rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.BELOW_THRESHOLD and out == "" and _q(aside) in err, err
    assert "cannot look for, or rename back, an earlier root" in err and " run: " not in err, err
    assert aside.is_dir() and not root.exists(), err
    rc, _out, err = run(capsys, *argv)
    assert rc == review_scratch.OK and root.is_dir() and not aside.exists(), err


def test_a_begin_a_full_disk_keeps_from_renaming_its_aside_back_names_it_and_no_sweep(
    tmp_path, capsys, clock, monkeypatch
):
    """With no root, no other line names the aside, and the sweep command would delete it with
    this session's rounds: begin says to copy out of it and gives no command."""
    parent, dead, root, argv = _full_disk_rig(tmp_path)
    aside = _idle_own_aside(parent)
    with _full_disk(), monkeypatch.context() as mp:
        mp.setattr(review_scratch, "_rename_noreplace_at", _no_room)
        rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.BELOW_THRESHOLD and out == "" and not root.exists() and dead.is_dir(), err
    named, refusal = err.splitlines()
    assert _q(aside) in named and review_scratch.COPY_ADVICE in named, err
    assert refusal.endswith(FULL + UNFINISHED.removesuffix("; to finish it run: ")), err
    rc, out, err = run(capsys, "sweep", "--session", TAG, "--parent", str(parent))
    assert str(aside) in json.loads(out)["swept"], err  # what the command left out would have done


@pytest.mark.parametrize("left", ["over-budget", "entry-limit"])
@pytest.mark.parametrize("refusal", ["free-space", "full-disk"])
def test_a_refusal_for_space_once_the_root_is_moved_names_its_asides_and_no_sweep(
    tmp_path, capsys, clock, monkeypatch, refusal, left
):
    """The root is moved aside after begin's sweep: nothing is at its name, so without this
    no line would name the older aside, which the sweep command deletes."""
    parent, _dead, root, argv = _full_disk_rig(tmp_path)
    aside = _idle_own_aside(parent)
    root.mkdir(mode=0o700)
    moved = parent / f"{review_scratch.SWEEPING_PREFIX}{TAG}-2-0badc0de"
    monkeypatch.setattr(review_scratch, "SWEEP_BUDGET_SECONDS" if left == "over-budget" else "WALK_LIMIT", 0)

    def move_first(*_args, **_kwargs):
        if root.exists():
            root.rename(moved)
        return 0 if refusal == "free-space" else _no_room()

    if refusal == "free-space":
        argv[argv.index("--min-free-gb") + 1] = "1"
    monkeypatch.setattr(review_scratch, "measure_free" if refusal == "free-space" else "ensure_private_child", move_first)
    rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.BELOW_THRESHOLD and out == "" and not root.exists(), err
    [named] = [line for line in err.splitlines() if review_scratch.COPY_ADVICE in line]
    assert _q(aside) in named and _q(moved) in named, err
    assert " run: " not in err and " sweep --session " not in err, err
    assert ("root(s) left" if left == "over-budget" else "lasting reason") in err, err


@pytest.mark.parametrize("beside", ["aside", "failed-look", "both"])
@pytest.mark.parametrize("left", ["over-budget", "entry-limit", "overrun"])
@pytest.mark.parametrize("refusal", ["free-space", "full-disk"])
def test_a_refusal_for_space_beside_an_aside_of_the_session_gives_no_sweep(
    tmp_path, capsys, clock, monkeypatch, refusal, left, beside
):
    """A root is at the name too. The aside is named by the look that leaves the command out,
    taken once; a look that failed can hide an aside, so it leaves the command out too, and
    one that names an aside but cannot inspect another says both. A
    kept root's line below still asks for the sweep command, so the aside's line comes first
    and says to run no sweep before the copy."""
    parent, _dead, root, argv = _full_disk_rig(tmp_path)
    aside = _idle_own_aside(parent) if beside != "failed-look" else None
    hidden = parent / f"{review_scratch.SWEEPING_PREFIX}{TAG}-2-0badc0de"
    if beside == "both":
        hidden.mkdir(mode=0o700)
    root.mkdir(mode=0o700)
    if left == "overrun":  # an earlier begin's budget ran out in the dead root's walk
        with monkeypatch.context() as mp:
            mp.setattr(review_scratch, "judge_liveness_fd", lambda *_args, **_kwargs: ("budget", ""))
            assert run(capsys, *argv)[0] == review_scratch.OK
        argv[argv.index("r01")] = "r02"
    else:
        monkeypatch.setattr(review_scratch, "SWEEP_BUDGET_SECONDS" if left == "over-budget" else "WALK_LIMIT", 0)
    looks, real, real_lstat = [], review_scratch.own_aside_warnings, os.lstat

    def lstat(path, *args, **kwargs):
        if path == str(hidden):
            raise OSError(errno.EIO, os.strerror(errno.EIO), path)
        return real_lstat(path, *args, **kwargs)

    def look(*args, **kwargs):
        looks.append(args)
        if aside is None:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        with monkeypatch.context() as mp:
            mp.setattr(os, "lstat", lstat)
            return real(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "own_aside_warnings", look)
    if refusal == "free-space":
        argv[argv.index("--min-free-gb") + 1] = "1"
        monkeypatch.setattr(review_scratch, "measure_free", lambda _path: 0)
    else:
        monkeypatch.setattr(review_scratch, "ensure_private_child", _no_room)
    rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.BELOW_THRESHOLD and out == "" and len(looks) == 1, (looks, err)
    assert err.count("could not look for other roots of this session") == (beside != "aside"), err
    assert aside is None or err.count(f"is at {_q(aside)} while") == 1, err
    assert " run: " not in err and " sweep --session " not in err, err
    said = {"over-budget": "root(s) left", "entry-limit": "lasting reason", "overrun": "earlier begin's budget"}
    assert said[left] in err, err
    asks = {"entry-limit": "run the sweep command, which has", "overrun": "left for the sweep command: "}.get(left)
    if asks is not None:
        assert err.count(asks) == 1, err
        assert err.count("; run no sweep before that copy, even if another line says to") == 1, err
        assert err.index("; run no sweep before that copy, even if another line says to") < err.index(asks), err


@pytest.mark.parametrize("known", [True, False], ids=["aside", "unknown-place"])
@pytest.mark.parametrize("taken", [False, True], ids=["name-free", "name-taken"])
def test_a_begin_whose_root_moves_last_says_to_copy_before_any_sweep(tmp_path, capsys, clock, monkeypatch, taken, known):
    """A kept root's line asks for the sweep command, which deletes an older aside of the
    session: the asides' own line names it and says to copy first, once, also with nothing
    at the root's name."""
    parent, _dead, root, argv = _full_disk_rig(tmp_path)
    older = _idle_own_aside(parent)
    root.mkdir(mode=0o700)
    aside = parent / (f"{review_scratch.SWEEPING_PREFIX}{TAG}-2-0badc0d0" if known else "elsewhere")
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    real = review_scratch.root_moved_line

    def moved_first(*args, **kwargs):
        root.rename(aside)
        if taken:
            root.mkdir(mode=0o700)
        return real(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "root_moved_line", moved_first)
    rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.OK and out and "run the sweep command, which has" in err, err
    assert _moved_since("begin", root, aside if known else None, advised=True) in err.splitlines(), err
    assert err.count("run no sweep before that copy, even if another line says to") == 1 and _q(older) in err, err


def _os_error(code):
    return lambda: OSError(code, os.strerror(code))


# How a begin whose root leaves its name ends: the exit, the helper it leaves in, and that helper's error.
_ENDINGS = {
    "done": (review_scratch.OK, "root_moved_line", None),
    "round-not-made": (review_scratch.USAGE, "ensure_private_child", _os_error(errno.EACCES)),
    "moved-before-its-round": (review_scratch.REFUSED, "measure_free", None),
    "moved-before-its-prune-for-space": (review_scratch.REFUSED, "measure_free", None),
    "moved-while-making-its-round": (review_scratch.REFUSED, "ensure_child_in_round", None),
    "round-refused": (review_scratch.REFUSED, "ensure_private_child", lambda: review_scratch.Refusal("probe")),
    "short-of-space": (review_scratch.BELOW_THRESHOLD, "measure_free", None),
    "short-after-its-prune": (review_scratch.BELOW_THRESHOLD, "measure_free", None),
    "space-unmeasured": (review_scratch.BELOW_THRESHOLD, "measure_free", _os_error(errno.EIO)),
    "space-unmeasured-after-its-prune": (review_scratch.BELOW_THRESHOLD, "measure_free", _os_error(errno.EIO)),
    "full-disk": (review_scratch.BELOW_THRESHOLD, "ensure_private_child", _os_error(errno.ENOSPC)),
    "a-delete-failed": (review_scratch.DELETE_FAILED, "root_moved_line", None),
    "unexpected-error": (review_scratch.INTERNAL_ERROR, "ensure_private_child", lambda: RuntimeError("boom")),
    "unexpected-error-before-its-round": (review_scratch.INTERNAL_ERROR, "measure_free", lambda: RuntimeError("boom")),
    "cleanup-failed": (review_scratch.INTERNAL_ERROR, "release_pins", lambda: RuntimeError("boom")),
}
_SHORT_OF_SPACE = (
    "moved-before-its-prune-for-space", "short-of-space", "short-after-its-prune", "space-unmeasured-after-its-prune",
)


@pytest.mark.parametrize("taken", [False, True], ids=["name-free", "name-taken"])
@pytest.mark.parametrize("look", ["fine", "failed"])
@pytest.mark.parametrize("ending", _ENDINGS)
def test_a_begin_that_asks_for_a_sweep_says_once_to_copy_first(
    tmp_path, capsys, clock, monkeypatch, ending, look, taken
):
    """However begin ends: its sweep left a root to the sweep command, which also deletes this
    session's older aside."""
    parent, _dead, root, argv = _full_disk_rig(tmp_path)
    make_session_root(parent, TAG, files=("r00/f.txt",))
    older = root.rename(parent / f"{review_scratch.SWEEPING_PREFIX}{TAG}-1-0badc0de")
    make_session_root(parent, TAG, files=("r00/f.txt",))
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    code, leaves_in, error = _ENDINGS[ending]
    real, calls = getattr(review_scratch, leaves_in), []

    def leave(*args, **kwargs):
        calls.append(leaves_in)
        if ending == "cleanup-failed" and not (root / "r01" / BEGUN).exists():
            return real(*args, **kwargs)  # not begin's cleanup yet
        if ending.endswith("-after-its-prune") and len(calls) == 1:
            return 0
        if not moved.exists():
            root.rename(moved)
            if taken:
                root.mkdir(mode=0o700)
        if error is not None:
            raise error()
        return 0 if ending in _SHORT_OF_SPACE else real(*args, **kwargs)

    def failed_look(_root, _session, failed):
        failed(OSError(errno.EMFILE, os.strerror(errno.EMFILE)))
        return []

    def failed_delete(_fd, _doomed, _stats, _pins, _command, _warnings, failures, _pruned):
        failures.append((str(root / "r00"), "OSError: denied"))

    moved = parent / f"{review_scratch.SWEEPING_PREFIX}{TAG}-2-0badc0de"
    monkeypatch.setattr(review_scratch, leaves_in, leave)
    if look == "failed":
        monkeypatch.setattr(review_scratch, "_own_tag_asides", failed_look)
    if ending == "a-delete-failed":
        monkeypatch.setattr(review_scratch, "remove_listed_rounds", failed_delete)
    if ending in _SHORT_OF_SPACE:
        argv[argv.index("--min-free-gb") + 1] = "1"
    if ending == "short-of-space":
        argv += ["--keep", "1"]  # no round left to prune for space, so it is not checked again
    rc, _out, err = run(capsys, *argv)
    assert rc == code and moved.is_dir() and root.exists() is taken, err
    assert "run the sweep command, which has" in err, err
    assert err.count(review_scratch.COPY_BEFORE_SWEEP) == 1, err
    assert look == "failed" or _q(older) in err, err


@pytest.mark.parametrize("command", ["begin", "prune"])
@pytest.mark.parametrize("how", ["write", "short", "close"])
def test_a_marker_that_took_the_name_of_one_that_failed_is_left(tmp_path, capsys, monkeypatch, command, how):
    """The command removes only the marker it made, never one put at that name since."""
    _parent, _dead, root, begin = _full_disk_rig(tmp_path)
    root.mkdir(mode=0o700)
    marker, real_write, real_close, made = root / review_scratch.SESSION_MARKER, os.write, os.close, []

    def swap():
        other = root.with_name("other")
        other.write_text(TAG + "\n", encoding="utf-8")
        other.replace(marker)

    def write(fd, data):
        made.append(fd)
        if how == "close":
            return real_write(fd, data)
        swap()
        if how == "short":
            return 2
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    def close(fd):
        real_close(fd)
        if how == "close" and made == [fd]:
            made.append(None)
            swap()
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(os, "write", write)
    monkeypatch.setattr(os, "close", close)
    before = sorted(os.listdir("/dev/fd"))
    rc, _out, err = run(capsys, *(begin if command == "begin" else ["prune", *_ARGS, str(root), "--keep", "99"]))
    assert sorted(os.listdir("/dev/fd")) == before, "the marker's descriptor was left open"
    if how == "short":
        assert rc == review_scratch.REFUSED and "short write to session marker" in err, err
    elif command == "begin":
        assert rc == review_scratch.BELOW_THRESHOLD and "cannot write session marker" in err, err
    else:
        assert rc == review_scratch.OK and "cannot refresh session marker" in err and "recreated" not in err, err
    assert marker.read_text(encoding="utf-8") == TAG + "\n", err


def test_a_full_disk_met_in_a_root_that_moved_is_refused_as_a_moved_root(tmp_path, capsys, clock, monkeypatch):
    """The full disk is then not what to act on: begin, stopped as it marks the root, exits 2 for the move."""
    _parent, _dead, root, argv = _full_disk_rig(tmp_path)
    root.mkdir(mode=0o700)
    real, moved = review_scratch.check_session, []

    def check_session(*args, **kwargs):
        with _full_disk():
            try:
                return real(*args, **kwargs)
            finally:
                moved.append(sys.exc_info()[1])
                root.rename(root.with_name("elsewhere"))

    monkeypatch.setattr(review_scratch, "check_session", check_session)
    rc, out, err = run(capsys, *argv)
    assert len(moved) == 1 and os.strerror(errno.ENOSPC) in str(moved[0]), moved
    assert rc == review_scratch.REFUSED and out == "", err
    assert err.startswith("review-scratch: refused: root moved while begin was opening or reading it ") and FULL not in err, err


def test_begin_clears_a_kept_rounds_tmp_in_the_root_it_holds(tmp_path, capsys, monkeypatch):
    """A root moved aside while begin looks at a kept round's tmp and back before its next
    check: the look goes through the open root, so that tmp is cleared, not passed over."""
    root = _whole_rounds(tmp_path, labels=("r01",))
    aside, real, looked = root.with_name("elsewhere"), review_scratch.clear_tmp, []

    def clear_tmp(*args, **kwargs):
        root.rename(aside)
        try:
            return real(*args, **kwargs)
        finally:
            looked.append(sorted(os.listdir(aside / "r01" / "tmp")))
            aside.rename(root)

    monkeypatch.setattr(review_scratch, "clear_tmp", clear_tmp)
    rc, _out, err = run(capsys, *_begin_argv(root, "r02"))
    # The message names the root, whose path can itself contain "r01".
    assert rc == review_scratch.OK and looked == [[]] and "r01" not in err.replace(str(root), ""), err


@pytest.mark.parametrize("command", ["sweep", "begin"])
@pytest.mark.parametrize("step", ["_identity", "_first_walk", "_recheck", "_delete", "after-the-delete"])
def test_an_unexpected_error_names_the_root_it_left_aside(tmp_path, capsys, clock, monkeypatch, command, step):
    """A root the sweep had moved aside when an unexpected error stopped it is named with its
    own name; one not moved yet, or already gone, is not."""
    parent, dead, root, begin = _full_disk_rig(tmp_path)
    real = review_scratch._SweepCandidate._delete

    def boom(self):
        if step == "after-the-delete":
            real(self)
        raise RuntimeError("boom")

    monkeypatch.setattr(review_scratch._SweepCandidate, "_delete" if step == "after-the-delete" else step, boom)
    argv = begin if command == "begin" else ["sweep", "--session", TAG, "--parent", str(parent)]
    rc, _out, err = run(capsys, *argv)
    assert rc == (review_scratch.INTERNAL_ERROR if command == "sweep" else review_scratch.OK) and "boom" in err, err
    failed = [line for line in err.splitlines() if "sweep failed" in line]
    asides = [path for path in parent.iterdir() if path.name.startswith(review_scratch.SWEEPING_PREFIX)]
    if step in ("_recheck", "_delete"):
        [aside] = asides
        why = f"left aside by an unexpected error, from {dead}: RuntimeError: boom"
        assert failed == [f"review-scratch: warning: sweep failed {_q(aside)}: {_q(why)}"] and not dead.exists(), err
    else:
        assert failed == [] and asides == [] and dead.exists() is (step != "after-the-delete"), err


def test_a_begin_beside_a_round_dated_at_the_last_second_there_is_removes_what_it_made(tmp_path, capsys, monkeypatch):
    """No record can be dated after it (os.utime overflows): begin exits 1 and leaves no round of its own."""
    root, real = _whole_rounds(tmp_path), review_scratch.scan_rounds

    def scan_rounds(*args, **kwargs):
        rounds, *rest = real(*args, **kwargs)
        last = (2**63 - 1) * 10**9
        return [(path, name, (rank[0], last, *rank[2:])) for path, name, rank in rounds], *rest

    monkeypatch.setattr(review_scratch, "scan_rounds", scan_rounds)
    rc, out, err = run(capsys, *_begin_argv(root, "r04", "--keep", "9"))
    assert rc == review_scratch.USAGE and out == "", err
    assert f"cannot write begin record {_q(root / 'r04' / BEGUN)}: " in err and "; failed=" not in err, err
    assert _rounds(root) == ["r01", "r02", "r03"], err


def _fail_one_close(mp, caller, path, nth=1):
    """Make `caller`'s nth close of a descriptor on path (or on a directory with the stat
    given) fail as one that did close can (EIO); returns that descriptor, once closed, and
    every descriptor closed when it was not open."""
    real, seen, failed, again = os.close, [], [], []

    def close(fd):
        try:
            here = os.fstat(fd)
        except OSError:
            again.append(fd)
            return real(fd)
        if sys._getframe(1).f_code.co_name == caller:
            wanted = path if isinstance(path, os.stat_result) else os.lstat(path) if path.exists() else None
            if wanted is not None and os.path.samestat(here, wanted):
                seen.append(fd)
        real(fd)
        if len(seen) == nth and not failed:
            failed.append(fd)
            raise OSError(errno.EIO, os.strerror(errno.EIO))

    mp.setattr(os, "close", close)
    return failed, again


@pytest.mark.parametrize("at, nth", [("r04", 1), ("r04/sec-x", 1), ("r04/sec-x", 2), ("r04", 2)],
                         ids=["round", "lane", "reopened-lane", "reopened-round"])
@pytest.mark.parametrize("record, code", [("EACCES", review_scratch.USAGE), ("ENOSPC", review_scratch.BELOW_THRESHOLD)])
def test_a_rollback_close_that_fails_is_a_warning_and_the_rollback_goes_on(tmp_path, capsys, at, nth, record, code):
    """It is not repeated; what begin made still goes, and the first error keeps its exit and message."""
    root = _whole_rounds(tmp_path)
    with pytest.MonkeyPatch.context() as mp:
        _fail_the_record(mp, record)
        failed, again = _fail_one_close(mp, "<lambda>", root / at, nth)
        before = sorted(os.listdir("/dev/fd"))
        rc, _out, err = run(capsys, *_begin_argv(root, "r04", "--lane", "sec-x"))
    assert len(failed) == 1 and again == [] and sorted(os.listdir("/dev/fd")) == before, (failed, again)
    assert rc == code and "cannot write begin record" in err and os.strerror(getattr(errno, record)) in err, err
    warning = f"review-scratch: warning: begin could not close {_q(root / at)}: "
    assert err.count("begin could not ") == err.count(warning) == 1 and os.strerror(errno.EIO) in err, err
    assert _rounds(root) == ["r03"] and "failed=" not in err, err


@pytest.mark.parametrize("command", ["prune", "sweep"])
def test_a_close_before_a_darwin_rmdir_that_fails_is_not_repeated_and_shows_its_own_error(tmp_path, capsys, clock, command):
    parent, dead, _root, _argv = _full_disk_rig(tmp_path)
    if command == "prune":
        root = _whole_rounds(tmp_path)
        caller, held, argv = "cmd_prune", os.lstat(root), ["prune", *_ARGS, str(root), "--keep", "0"]
    else:
        caller, held, argv = "remove_pinned_tree", os.lstat(dead), ["sweep", "--session", TAG, "--parent", str(parent)]
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sys, "platform", "darwin")
        failed, again = _fail_one_close(mp, caller, held)
        rc, _out, err = run(capsys, *argv)
    assert len(failed) == 1 and again == [], (failed, again)
    assert rc == review_scratch.INTERNAL_ERROR and os.strerror(errno.EIO) in err.splitlines()[-1], err


@pytest.mark.parametrize("failing", ["0a1b2c3d", "0b1b2c3d"])
def test_a_close_that_fails_once_a_root_is_deleted_hides_no_delete_and_stops_no_sweep(tmp_path, capsys, clock, failing):
    parent, dead, _root, _argv = _full_disk_rig(tmp_path)
    roots = [dead, make_session_root(parent, "0b1b2c3d", files=("r01/f.txt",))]
    held = os.lstat(parent / f"pact-review-{failing}")
    with pytest.MonkeyPatch.context() as mp:
        failed, again = _fail_one_close(mp, "remove_pinned_tree", held)
        rc, out, err = run(capsys, "sweep", "--session", TAG, "--parent", str(parent))
    assert len(failed) == 1 and again == [], (failed, again)
    assert rc == review_scratch.OK and sorted(json.loads(out)["swept"]) == sorted(map(str, roots)), err
    assert not any(path.exists() for path in roots), err


@pytest.mark.parametrize("code", [errno.ENOMEM, errno.EIO, errno.ENOENT], ids=["ENOMEM", "EIO", "ENOENT"])
def test_only_a_missing_name_makes_begin_say_that_its_root_moved(tmp_path, capsys, monkeypatch, code):
    """begin saw its root and looks at its name once more before it opens it: any error but a
    missing name is reported as that error, as when the open itself fails."""
    root, real, failed = _whole_rounds(tmp_path), os.lstat, []

    def lstat(path, *args, **kwargs):
        if sys._getframe(1).f_code.co_name == "_ensure_private_dir" and not failed:
            failed.append(path)
            raise OSError(code, os.strerror(code))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    rc, out, err = run(capsys, *_begin_argv(root, "r04"))
    assert failed == [str(root)] and out == "" and _rounds(root) == ["r01", "r02", "r03"], (failed, err)
    if code == errno.ENOENT:
        assert rc == review_scratch.REFUSED and review_scratch.root_moved_refusal(str(root)) in err, err
        return
    assert rc == review_scratch.USAGE and "root moved" not in err, err
    assert err.splitlines()[-1] == f"review-scratch: error: cannot open root {_q(root)}: [Errno {code}] {os.strerror(code)}", err


@pytest.mark.parametrize("at", ["r01", "r01/a"], ids=["on-the-way", "the-last-close"])
def test_a_leftover_whose_look_fails_at_a_close_counts_as_present(tmp_path, at):
    root, _marker = make_review_root(tmp_path, TAG)
    (root / "r01" / "a").mkdir(parents=True)  # nothing at a/gone, so only the failed close can answer True
    root_fd = os.open(root, os.O_RDONLY)
    try:
        assert not review_scratch.present_at(root_fd, str(root), str(root / "r01" / "a" / "gone"))
        with pytest.MonkeyPatch.context() as mp:
            failed, again = _fail_one_close(mp, "present_at", root / at)
            assert review_scratch.present_at(root_fd, str(root), str(root / "r01" / "a" / "gone"))
        assert len(failed) == 1 and again == [], (failed, again)
    finally:
        os.close(root_fd)


def _the_marker_refresh(parent, root, root_fd):
    warnings = []
    review_scratch.refresh_session_marker_at(root_fd, str(root), TAG, warnings)
    return warnings


def _the_left_root(parent, root, root_fd):
    place, entries = review_scratch.look_at_left_root(str(root), os.lstat(root))
    return place, [name for name, _st in entries or []]


def _the_own_asides(parent, root, root_fd):
    root.rename(parent / f"{review_scratch.SWEEPING_PREFIX}{TAG}-4242-cafebabe")
    return [(path, used, unread) for path, _st, used, unread in review_scratch._own_asides(str(root), TAG)]


def _the_rename_back(parent, root, root_fd):
    aside = root.rename(parent / f"{review_scratch.SWEEPING_PREFIX}{TAG}-4242-cafebabe")
    parent_fd = os.open(parent, os.O_RDONLY)
    try:
        return review_scratch._restore_undeleted_aside(parent_fd, aside.name, str(aside), TAG, os.lstat(aside))
    finally:
        os.close(parent_fd)


def _the_walk(parent, root, root_fd):
    """Stopped at the fresh r01/f, with r01 still open; r01 alone, since every file here is fresh."""
    (parent / "alone").mkdir()
    (root / "r01").rename(parent / "alone" / "r01")
    alone_fd = os.open(parent / "alone", os.O_RDONLY)
    try:
        return review_scratch.judge_liveness_fd(alone_fd, str(parent / "alone"), time.time(), 3600)
    finally:
        os.close(alone_fd)


def _the_record_file(parent, root, root_fd):
    return review_scratch._read_sweep_cache_bytes(root_fd)


def _the_rest_verdict(parent, root, root_fd):
    parent_fd = os.open(parent, os.O_RDONLY)
    try:
        judge = types.SimpleNamespace(parent_fd=parent_fd, deadline=None, judge=lambda *_args: ("stale", ""))
        return review_scratch._SweepCandidate._rest_verdict(judge, str(root))  # pyright: ignore[reportArgumentType]
    finally:
        os.close(parent_fd)


@pytest.mark.parametrize(("ask", "caller", "at"), [
    (_the_marker_refresh, "refresh_session_marker_at", review_scratch.SESSION_MARKER),
    (_the_left_root, "look_at_left_root", ""),
    (_the_walk, "_judge_walk", "r01"),
    (_the_own_asides, "_own_asides", ""),
    (_the_rename_back, "_restore_undeleted_aside", ""),
    (_the_record_file, "_read_sweep_cache_bytes", review_scratch.SWEEP_CACHE),
    (_the_rest_verdict, "_rest_verdict", ""),
], ids=["refresh", "left-root", "walk", "own-asides", "rename-back", "record-file", "rest-verdict"])
def test_a_helper_that_answers_on_any_error_keeps_its_answer_when_its_close_fails(tmp_path, ask, caller, at):
    """Each of these promises an answer whatever fails; a close that fails after the
    answer is known neither raises nor changes it."""
    def answer(parent, fail):
        parent.mkdir(mode=0o700)
        root = parent / f"pact-review-{TAG}"
        (root / "r01").mkdir(mode=0o700, parents=True)
        root.chmod(0o700)
        (root / "r01" / "f").write_text("x", encoding="utf-8")
        (root / review_scratch.SESSION_MARKER).write_text(TAG, encoding="utf-8")
        (root / review_scratch.SWEEP_CACHE).write_bytes(b"{}")
        os.utime(root / review_scratch.SESSION_MARKER, (1_000, 1_000))
        os.utime(root / "r01", (1_000, 1_000))
        root_fd = os.open(root, os.O_RDONLY)
        try:
            with pytest.MonkeyPatch.context() as mp:
                failed, again = _fail_one_close(mp, caller, os.lstat(root / at)) if fail else ([], [])
                got = ask(parent, root, root_fd)
            assert len(failed) == fail and again == [], (failed, again)
        finally:
            os.close(root_fd)
        return repr(got).replace(str(parent), "P")

    expected = answer(tmp_path / "a", False)
    assert answer(tmp_path / "b", True) == expected and expected != "None", expected
