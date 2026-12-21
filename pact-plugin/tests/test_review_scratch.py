"""Tests for scripts/review_scratch.py — the lead-owned review scratch lifecycle.

Risk tier: CRITICAL. This module deletes directories in consumer sessions, so
the containment controls (test_containment_positive_control and
test_leaf_symlink_root_is_refused_but_symlinked_parent_is_allowed) are
load-bearing: without them "nothing was deleted" and "the guard passed" are
indistinguishable.
"""

import argparse
import ast
import errno
import functools
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import typing
from pathlib import Path

import pytest

import review_scratch  # pyright: ignore[reportMissingImports]  # conftest adds scripts/ to sys.path
from helpers import CHILD_PYTHON

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "review_scratch.py"
# Captured before the autouse isolation fixture repoints the temp dir at tmp_path.
REAL_TEMPDIR = tempfile.gettempdir()
REAL_REMOVE_PINNED_TREE = review_scratch.remove_pinned_tree


# Root ignores directory permission bits, so a chmod-based denial arm would pass vacuously.
needs_non_root = pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses directory permissions")


def _q(path):
    """A path or error as the stderr lines quote it, built here rather than by
    calling review_scratch.quoted, so each pin states its own expectation: JSON
    without ASCII escaping, which already writes \\n, \\t, \\r, \\b and \\f as
    two-character escapes, then every other non-printable character except space
    as a lowercase \\uXXXX escape (a surrogate pair above U+FFFF). _QUOTED_CASES
    is the authority this encoder is checked against."""
    out = []
    for ch in json.dumps(str(path), ensure_ascii=False):
        if ch.isprintable():
            out.append(ch)
            continue
        code = ord(ch)
        if code > 0xFFFF:
            code -= 0x10000
            out.append(f"\\u{0xD800 + (code >> 10):04x}\\u{0xDC00 + (code & 0x3FF):04x}")
        else:
            out.append(f"\\u{code:04x}")
    return "".join(out)


def _moved_while_opening(root):
    """begin's refusal for a root that left its path while begin opened it or read its marker and rounds."""
    return f"root moved while begin was opening or reading it (another session's sweep took it): {_q(root)}; re-run begin"


def _moved_before_round(root):
    """begin's refusal for a root that left its path at a later check, before the round exists."""
    return f"root moved before begin could create the round (most likely another session's sweep): {_q(root)}; re-run begin"


# (raw text, its quoted form) written out by hand: the escape spelling is part of the contract.
_QUOTED_CASES = [
    ("a\x85b", '"a\\u0085b"'),  # NEL: str.splitlines() breaks on it
    ("a\u2028b", '"a\\u2028b"'),  # LINE SEPARATOR
    ("a\u2029b", '"a\\u2029b"'),  # PARAGRAPH SEPARATOR
    ("a\u202eb", '"a\\u202eb"'),  # RIGHT-TO-LEFT OVERRIDE: reorders what follows on screen
    ("a\U000e0001b", '"a\\udb40\\udc01b"'),  # LANGUAGE TAG, above U+FFFF: a surrogate pair
    ("a\udc80b", '"a\\udc80b"'),  # a lone surrogate, as os.fsdecode makes from byte 0x80
    ("a\u00a0b", '"a\\u00a0b"'),  # NO-BREAK SPACE: isprintable() rejects it
    ("a\x7fb", '"a\\u007fb"'),  # DEL
    ("a\nb\tc", '"a\\nb\\tc"'),  # C0 keeps JSON's own short escapes
    ("a\rb\bc\fd", '"a\\rb\\bc\\fd"'),  # the other three short escapes, two characters each, not \\u000d
    ("é ü", '"é ü"'),  # printable non-ASCII and space stay as they are
    ("a\U0001f600b", '"a\U0001f600b"'),  # a printable character above U+FFFF stays as it is, not a surrogate pair
]


def make_root(tmp_path, name="pact-review-test"):
    root = tmp_path / name
    root.mkdir(mode=0o700)
    return root


def _same_dir(fd, path):
    """True when the open directory fd is the directory at path."""
    st, at = os.fstat(fd), os.stat(path)
    return (st.st_dev, st.st_ino) == (at.st_dev, at.st_ino)


def _lists(path, root):
    """True when a scandir argument (a path or an open fd) lists root."""
    return _same_dir(path, root) if isinstance(path, int) else os.fspath(path) == str(root)


def _names_in(path, dir_fd, target):
    """True when a stat's path (absolute, or a name in the open directory dir_fd) names target."""
    if dir_fd is None:
        return os.fspath(path) == str(target)
    return os.fspath(path) == target.name and _same_dir(dir_fd, target.parent)


def make_round(root, label, mtime=None, files=()):
    round_dir = root / label
    round_dir.mkdir(mode=0o700)
    for relative in files:
        target = round_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")
    if mtime is not None:
        os.utime(round_dir, (mtime, mtime))
    return round_dir


def round_names(root):
    """Root entry names excluding the session marker."""
    return sorted(
        path.name for path in root.iterdir() if path.name != review_scratch.SESSION_MARKER
    )


def register_lane(round_dir, lane):
    """Write the begin-registered lane marker the clear path keys on."""
    marker = round_dir / (review_scratch.LANE_MARKER_PREFIX + lane)
    marker.write_text("", encoding="utf-8")
    return marker


def root_argument(argv):
    for index, token in enumerate(argv):
        if token == "--root" and index + 1 < len(argv):
            return argv[index + 1]
        if token.startswith("--root="):
            return token.split("=", 1)[1]
    return None


def session_for(root):
    name = os.path.basename(os.path.normpath(root))
    if name.startswith(review_scratch.ROOT_PREFIX):
        return name[len(review_scratch.ROOT_PREFIX):]
    return "test"


def run(capsys, *argv):
    """Invoke the CLI seam in-process; return (rc, stdout, stderr).

    --session is required by the CLI. Unless an arm passes its own, derive it
    from the --root value so each arm exercises the session it names.
    """
    argv = list(argv)
    if "--session" not in argv and not any(
        token.startswith("--session=") for token in argv
    ):
        root = root_argument(argv)
        if root is not None:
            argv.extend(["--session", session_for(root)])
    rc = review_scratch.main(argv)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def test_retention_is_numeric_not_lexical(tmp_path, capsys):
    root = make_root(tmp_path)
    for label in ("r2", "r10", "r11"):
        make_round(root, label, mtime=1_700_000_000)
    rc, _out, _err = run(capsys, "prune", "--root", str(root), "--keep", "2")
    assert rc == 0
    assert round_names(root) == ["r10", "r11"]


@pytest.mark.parametrize(
    ("keep", "expected"),
    [
        (0, []),
        (3, ["r3", "r4", "r5"]),
        (4, ["r2", "r3", "r4", "r5"]),
        (8, ["r1", "r2", "r3", "r4", "r5"]),
    ],
)
def test_retention_boundaries(tmp_path, capsys, keep, expected):
    root = make_root(tmp_path)
    for index in range(1, 6):
        make_round(root, f"r{index}", mtime=1_700_000_000)
    rc, _out, _err = run(capsys, "prune", "--root", str(root), "--keep", str(keep))
    assert rc == 0
    if keep == 0:
        # --keep 0 removes every child and then the root itself.
        assert not root.exists()
        return
    assert round_names(root) == sorted(expected)


def test_retention_orders_by_mtime_not_name(tmp_path, capsys):
    root = make_root(tmp_path)
    make_round(root, "r11", mtime=1_000)
    make_round(root, "r10", mtime=2_000)
    make_round(root, "r2", mtime=3_000)
    rc, _out, _err = run(capsys, "prune", "--root", str(root), "--keep", "2")
    assert rc == 0
    assert round_names(root) == ["r10", "r2"]


def test_containment_positive_control(tmp_path, capsys):
    root = make_root(tmp_path)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    link = root / "r0"
    link.symlink_to(foreign, target_is_directory=True)
    real_round = make_round(root, "r1", files=("scratch.txt",))
    os.chmod(root, 0o755)  # not private: a round-named non-directory is left alone
    rc, _out, _err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0
    # Positive control: a real round in the root was deleted in the same run.
    assert not real_round.exists()
    # The foreign directory and the symlink to it were neither followed nor removed.
    assert link.is_symlink()
    assert (foreign / "keep.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("label", ["r1/../x", "../r1", "r1\n"])
def test_labels_with_separators_or_dotdot_are_refused(tmp_path, capsys, label):
    """A malformed label is a usage error (exit 1), not a safety refusal."""
    root = make_root(tmp_path)
    rc, out, err = run(capsys, "end", "--root", str(root), "--label", label)
    assert rc == review_scratch.USAGE, err
    assert err == f"review-scratch: error: label must match r<digits>: {label!r}\n", err
    assert out == ""


def test_missing_root_is_success_for_end_and_prune(tmp_path, capsys):
    root = tmp_path / "pact-review-missing"
    rc, out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 0
    assert out == ""
    assert f"{_peer_review_trigger('absent=')}{root / 'r1'}" in err, err
    rc, out, _err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 0
    assert out == ""


def test_free_above_threshold_does_only_the_retention_prune(
    tmp_path, capsys, monkeypatch
):
    root = make_root(tmp_path)
    make_round(root, "r0", mtime=1_000)
    make_round(root, "r1", mtime=2_000)
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=20 * 1024 ** 3),
    )
    rc, out, _err = run(capsys, "begin", "--root", str(root), "--label", "r2", "--keep", "2")
    assert rc == 0
    payload = json.loads(out)
    assert round_names(root) == ["r1", "r2"]
    assert payload["pruned"] == [str(root / "r0")]


def test_free_below_threshold_prunes_then_proceeds(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    make_round(root, "r0", mtime=1_000)
    make_round(root, "r1", mtime=2_000)
    frees = iter([5 * 1024 ** 3, 20 * 1024 ** 3])
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=next(frees)),
    )
    rc, out, _err = run(capsys, "begin", "--root", str(root), "--label", "r2", "--keep", "2")
    assert rc == 0
    payload = json.loads(out)
    assert round_names(root) == ["r2"]
    assert payload["pruned"] == [str(root / "r0"), str(root / "r1")]


def test_free_below_threshold_after_prune_exits_3_without_creating_the_round(
    tmp_path, capsys, monkeypatch
):
    root = make_root(tmp_path)
    make_round(root, "r1")
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=5 * 1024 ** 3),
    )
    rc, out, err = run(capsys, "begin", "--root", str(root), "--label", "r2")
    assert rc == 3
    assert out == ""
    assert not (root / "r2").exists()
    assert "GiB free" in err
    assert "threshold" in err


def test_end_is_idempotent(tmp_path, capsys):
    root = make_root(tmp_path)
    round_dir = make_round(root, "r1", files=("tmp/x.txt",))
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 0
    assert "removed=" in err
    assert not round_dir.exists()
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 0
    assert "absent=" in err


def test_delete_failure_exits_4_and_names_the_path(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01", files=("x.txt",))
    real_rmdir = os.rmdir

    def failing_rmdir(path, *args, **kwargs):
        if path == round_dir.name and kwargs.get("dir_fd") is not None:
            raise OSError(13, "Permission denied", path)
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "rmdir", failing_rmdir)
    rc, out, err = run(capsys, "end", "--root", str(root), "--label", "r01")
    assert rc == 4
    assert out == ""
    assert "failed=" in err
    assert "left=" in err
    assert "removed=" not in err
    assert str(round_dir) in err
    assert round_dir.is_dir()


def test_cli_subprocess_roundtrip(tmp_path):
    root = tmp_path / "pact-review-cli"
    result = subprocess.run(
        [
            CHILD_PYTHON,
            str(SCRIPT),
            "begin",
            "--root",
            str(root),
            "--session",
            "cli",
            "--label",
            "r01",
            "--min-free-gb",
            "0",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["scratch_dir"] == payload["round_dir"] == str(root / "r01")

    usage = subprocess.run(
        [CHILD_PYTHON, str(SCRIPT), "begin", "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert usage.returncode == 1
    assert "review-scratch: error:" in usage.stderr


def test_leaf_symlink_root_is_refused_but_symlinked_parent_is_allowed(tmp_path, capsys):
    real_root = tmp_path / "pact-review-real"
    real_root.mkdir()
    link_root = tmp_path / "pact-review-link"
    link_root.symlink_to(real_root, target_is_directory=True)
    rc, _out, err = run(
        capsys, "begin", "--root", str(link_root), "--label", "r1", "--min-free-gb", "0"
    )
    assert rc == 2
    assert "refused" in err

    real_parent = tmp_path / "realparent"
    real_parent.mkdir()
    link_parent = tmp_path / "linkparent"
    link_parent.symlink_to(real_parent, target_is_directory=True)
    root = link_parent / "pact-review-via-parent"
    rc, _out, _err = run(
        capsys, "begin", "--root", str(root), "--label", "r1", "--min-free-gb", "0"
    )
    assert rc == 0
    assert (real_parent / "pact-review-via-parent" / "r1" / "tmp").is_dir()


def test_begin_is_idempotent_for_the_same_label_and_a_new_lane(tmp_path, capsys):
    root = make_root(tmp_path)
    rc, _out, _err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    rc, out, _err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        "cold",
        "--min-free-gb",
        "0",
    )
    assert rc == 0
    assert (root / "r01" / "cold").is_dir()
    assert json.loads(out)["scratch_dir"] == str(root / "r01")


def test_tmpdir_len_warning_boundary(tmp_path, capsys, monkeypatch):
    """The threshold is relative to the actual tmp path, not a fixed length.

    A fixed-length root would break under the PR's own TMPDIR convention
    (TMPDIR=<scratch>/tmp pytest), where pytest's tmp_path sits several
    directories deeper.
    """
    root_ok = make_root(tmp_path, "pact-review-0a0a0a0a")  # 8 hex, so begin sweeps and warns about nothing
    ok_len = len(os.fsencode(os.path.join(str(root_ok), "r01", "tmp")))
    monkeypatch.setattr(review_scratch, "TMPDIR_WARN_BYTES", ok_len)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root_ok), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    assert f"tmpdir_len={ok_len}" in err
    assert "review-scratch: warning:" not in err

    root_warn = make_root(tmp_path, "pact-review-0b0b0b0b")
    warn_len = len(os.fsencode(os.path.join(str(root_warn), "r02", "tmp")))
    monkeypatch.setattr(review_scratch, "TMPDIR_WARN_BYTES", warn_len - 1)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root_warn), "--label", "r02", "--min-free-gb", "0"
    )
    assert rc == 0
    assert f"tmpdir_len={warn_len}" in err
    assert f"warning: TMPDIR path is {warn_len} bytes" in err


def test_prune_does_not_clear_tmp_in_retained_rounds(tmp_path, capsys):
    root = make_root(tmp_path)
    kept = make_round(root, "r1", files=("tmp/keep.txt",))
    rc, _out, _err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 0
    assert (kept / "tmp" / "keep.txt").is_file()


def test_begin_clears_tmp_only_in_retained_non_current_rounds(tmp_path, capsys):
    root = make_root(tmp_path)
    previous = make_round(root, "r0", mtime=1_000, files=("tmp/old.txt",))
    current = make_round(root, "r01", mtime=2_000, files=("tmp/current.txt",))
    rc, _out, _err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--keep",
        "2",
        "--min-free-gb",
        "0",
    )
    assert rc == 0
    assert not (previous / "tmp" / "old.txt").exists()
    assert (previous / "tmp").is_dir()
    assert (current / "tmp" / "current.txt").is_file()


def test_begin_without_lane_creates_only_the_round_and_tmp(tmp_path, capsys):
    root = make_root(tmp_path)
    rc, out, _err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    payload = json.loads(out)
    assert sorted(path.name for path in (root / "r01").iterdir()) == ["tmp"]
    assert payload["scratch_dir"] == payload["round_dir"] == str(root / "r01")


def test_end_refuses_a_symlinked_round(tmp_path, capsys, monkeypatch):
    """A round entry that is a symlink is a safety refusal, not a delete.

    check_dir_safety also refuses the link (its mode carries the
    group/other-write bits), so this arm no-ops that guard to bind the
    S_ISDIR-on-lstat branch: without it the message would be different and the
    descriptor-relative delete would report an ELOOP failure instead of a clean
    refusal.
    """
    monkeypatch.setattr(review_scratch, "check_dir_safety", lambda *_a, **_k: None)
    root = make_root(tmp_path)
    foreign = root / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    link = root / "r1"
    link.symlink_to(foreign, target_is_directory=True)
    rc, out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 2
    assert "round is not a plain directory inside the root" in err
    assert out == ""
    assert link.is_symlink()
    assert (foreign / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_begin_refuses_a_symlinked_target_round(tmp_path, capsys):
    """An existing target round that is a symlink is a safety refusal.

    The link points inside the root, so in_root()'s parent test passes; the
    target is refused by the symlink checks, and neither the link nor its
    target is written to.
    """
    root = make_root(tmp_path)
    foreign = root / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    link = root / "r01"
    link.symlink_to(foreign, target_is_directory=True)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 2
    assert "refused" in err
    assert out == ""
    assert link.is_symlink()
    assert not (foreign / "tmp").exists()


def test_root_without_the_prefix_basename_is_refused(tmp_path, capsys):
    root = tmp_path / "not-a-review-root"
    root.mkdir(mode=0o700)
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 2
    assert "refused" in err
    assert out == ""


def test_relative_root_is_a_usage_error(tmp_path, capsys, monkeypatch):
    """A relative root is a usage error (exit 1), not a safety refusal."""
    monkeypatch.chdir(tmp_path)
    rc, out, err = run(
        capsys, "begin", "--root", "pact-review-relative", "--label", "r01",
        "--min-free-gb", "0",
    )
    assert rc == review_scratch.USAGE, err
    assert err == 'review-scratch: error: root must be an absolute path: "pact-review-relative"\n', err
    assert out == ""
    assert not (tmp_path / "pact-review-relative").exists()


def test_root_with_dotdot_component_is_a_usage_error(tmp_path, capsys):
    root = tmp_path / "pact-review-a" / ".." / "pact-review-b"
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == review_scratch.USAGE, err
    assert err == f"review-scratch: error: root must not contain a '..' component: {_q(root)}\n", err
    assert out == ""


@pytest.mark.parametrize("command", ["end", "prune"])
def test_relative_root_is_a_usage_error_for_end_and_prune(tmp_path, capsys, monkeypatch, command):
    monkeypatch.chdir(tmp_path)
    extra = ["--label", "r01"] if command == "end" else ["--keep", "1"]
    rc, out, err = run(capsys, command, "--root", "pact-review-relative", *extra)
    assert rc == review_scratch.USAGE, err
    assert 'review-scratch: error: root must be an absolute path: "pact-review-relative"' in err, err
    assert out == ""


@pytest.mark.parametrize("shape", ["relative", "dotdot"])
def test_a_relative_or_dotdot_sweep_parent_is_a_usage_error(tmp_path, capsys, clock, monkeypatch, shape):
    """A relative --parent or one with a '..' component exits 1 and
    sweeps nothing; an unsafe real parent stays a refusal (exit 2, see
    test_sweep_refuses_a_world_writable_non_sticky_parent)."""
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    monkeypatch.chdir(tmp_path)
    given = "parent" if shape == "relative" else f"{parent}/../parent"
    rc, payload, err = _sweep(capsys, given)
    assert rc == review_scratch.USAGE, err
    assert payload == {}
    assert err == f"review-scratch: error: sweep parent must be an absolute path without '..': {_q(given)}\n", err
    assert (stale / "r01/lane/f.txt").is_file()


@pytest.mark.parametrize("command", ["begin", "end", "prune"])
def test_a_malformed_session_is_a_usage_error_for_every_root_command(tmp_path, capsys, command):
    """Begin, end and prune all report a malformed --session as a usage
    error (exit 1), as sweep does."""
    root = tmp_path / "pact-review-x"
    extra = {"begin": ["--label", "r01", "--min-free-gb", "0"], "end": ["--label", "r01"], "prune": ["--keep", "1"]}
    rc, out, err = run(capsys, command, "--root", str(root), "--session", "BAD", *extra[command])
    assert rc == review_scratch.USAGE, err
    assert err == "review-scratch: error: session must match [a-z0-9][a-z0-9-]{0,63}: 'BAD'\n", err
    assert out == ""


@pytest.mark.parametrize(
    "argv, line",
    [
        (["prune", "--root", "rel", "--session", "BAD", "--keep", "1"],
         "session must match [a-z0-9][a-z0-9-]{0,63}: 'BAD'"),
        (["begin", "--root", "/", "--session", "x", "--label", "x1", "--min-free-gb", "0"],
         "label must match r<digits>: 'x1'"),
        (["begin", "--root", "/", "--session", "x", "--label", "r01", "--lane", "Bad", "--min-free-gb", "0"],
         "lane must match [a-z0-9][a-z0-9-]*: 'Bad'"),
        (["prune", "--root", "/", "--session", "x", "--keep", "-1"], "--keep must be >= 0: -1"),
        (["end", "--root", "/", "--session", "x", "--label", "x1"], "label must match r<digits>: 'x1'"),
        (["begin", "--root", "/", "--session", "x", "--label", "r01", "--keep", "-1", "--min-free-gb", "0"],
         "--keep must be >= 0: -1"),
    ],
    ids=["relative-root-bad-session", "slash-root-bad-label", "slash-root-bad-lane", "slash-root-bad-keep",
         "end-slash-root-bad-label", "begin-slash-root-bad-keep"],
)
def test_a_caller_mistake_is_reported_before_any_safety_refusal(tmp_path, capsys, monkeypatch, argv, line):
    """The usage checks run before the root's safety checks, so a caller
    mistake beside an unsafe or relative root still exits 1."""
    monkeypatch.chdir(tmp_path)
    rc, out, err = run(capsys, *argv)
    assert rc == review_scratch.USAGE, err
    assert err == f"review-scratch: error: {line}\n", err
    assert out == ""


@pytest.mark.skipif(os.geteuid() == 0, reason="mode 000 does not stop root")
@pytest.mark.parametrize("command", ["begin", "end", "prune"])
def test_an_unreadable_root_exits_1_for_begin_and_2_for_end_and_prune(tmp_path, capsys, command):
    """Begin reports a root it cannot open as one it cannot create
    (exit 1); end and prune refuse it (exit 2). Nothing inside is touched."""
    root = make_root(tmp_path)
    kept = make_round(root, "r1", files=("keep.txt",))
    real = os.path.realpath(root)
    argv = {
        "begin": ["--label", "r2", "--min-free-gb", "0", "--orphan-hours", "0"],
        "end": ["--label", "r1"],
        "prune": ["--keep", "0"],
    }[command]
    os.chmod(root, 0)
    try:
        rc, out, err = run(capsys, command, "--root", str(root), *argv)
    finally:
        os.chmod(root, 0o700)
    denied = f"[Errno 13] Permission denied: {real!r}"
    if command == "begin":
        assert rc == review_scratch.USAGE, err
        assert err == f"review-scratch: error: cannot create root {_q(real)}: {denied}\n", err
    else:
        assert rc == review_scratch.REFUSED, err
        assert err == f"review-scratch: refused: cannot open root {_q(real)}: {denied}\n", err
    assert out == ""
    assert (kept / "keep.txt").is_file()


@pytest.mark.parametrize(
    "root, line",
    [
        ("/", "root must not be /"),
        ("{tmp}/notreview", 'root basename must be pact-review-0a1b2c3d: "{tmp}/notreview"'),
        ("{tmp}/pact-review-ffffffff", 'root basename must be pact-review-0a1b2c3d: "{tmp}/pact-review-ffffffff"'),
    ],
    ids=["slash", "wrong-basename", "another-sessions-name"],
)
def test_a_well_formed_call_on_the_wrong_root_is_still_a_safety_refusal(tmp_path, capsys, root, line):
    """Only format mistakes moved to exit 1; a root of / or one named for
    another session stays a safety refusal (exit 2)."""
    root = root.format(tmp=tmp_path)
    rc, out, err = run(capsys, "prune", "--root", root, "--session", "0a1b2c3d", "--keep", "1")
    assert rc == review_scratch.REFUSED, err
    assert err == "review-scratch: refused: " + line.format(tmp=tmp_path) + "\n", err
    assert out == ""


def test_root_that_is_a_file_is_refused(tmp_path, capsys):
    root = tmp_path / "pact-review-file"
    root.write_text("x", encoding="utf-8")
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 2
    assert "refused" in err
    assert out == ""


def test_invalid_lane_is_refused(tmp_path, capsys):
    root = make_root(tmp_path)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--lane",
        "Bad_Lane", "--min-free-gb", "0",
    )
    assert rc == review_scratch.USAGE, err
    assert err == "review-scratch: error: lane must match [a-z0-9][a-z0-9-]*: 'Bad_Lane'\n", err
    assert out == ""
    assert not (root / "r01").exists()


@pytest.mark.parametrize("lanes", [("a",), ("a", "b"), ("a", "a")], ids=["once", "twice", "same-twice"])
def test_begin_refuses_a_lane_given_more_than_once(tmp_path, capsys, lanes):
    """A --lane given more than once is a usage error that names the flag, and
    creates nothing, instead of keeping only the last value; once, it makes the lane."""
    root = make_root(tmp_path)
    flags = [arg for lane in lanes for arg in ("--lane", lane)]
    session = root.name[len("pact-review-"):]
    argv = ["begin", "--root", str(root), "--session", session, "--label", "r01", *flags, "--min-free-gb", "0"]
    if len(lanes) == 1:
        rc, _out, err = run(capsys, *argv)
        assert rc == 0, err
        assert (root / "r01" / "a").is_dir(), err
        return
    with pytest.raises(SystemExit) as exc:
        review_scratch.main(argv)
    assert exc.value.code == review_scratch.USAGE
    captured = capsys.readouterr()
    assert captured.err.splitlines()[0] == "review-scratch: error: argument --lane: given more than once", captured.err
    assert captured.out == ""
    assert not (root / "r01").exists(), sorted(p.name for p in root.iterdir())


# Every flag that takes a value, as (subcommand, flag, its value in the base call, a second value).
REPEATABLE_VALUE_FLAGS = [
    ("begin", "--root", "ROOT", "ROOT"),
    ("begin", "--session", "0a1b2c3d", "0a1b2c3d"),
    ("begin", "--label", "r01", "r02"),
    ("begin", "--lane", "a", "b"),
    ("begin", "--keep", "2", "0"),
    ("begin", "--min-free-gb", "0", "0"),
    ("begin", "--orphan-hours", "0", "24"),
    ("end", "--root", "ROOT", "ROOT"),
    ("end", "--session", "0a1b2c3d", "0a1b2c3d"),
    ("end", "--label", "r01", "r02"),
    ("prune", "--root", "ROOT", "ROOT"),
    ("prune", "--session", "0a1b2c3d", "0a1b2c3d"),
    ("prune", "--keep", "5", "0"),
    ("sweep", "--session", "0a1b2c3d", "0a1b2c3d"),
    ("sweep", "--parent", "PARENT", "PARENT"),
    ("sweep", "--orphan-hours", "96", "24"),
]


def _repeat_fixture(tmp_path):
    """A parent holding a root with two rounds, and the tree as it stands."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/lane/f.txt", "r02/lane/f.txt"))
    return parent, root, _tree(tmp_path)


def _base_argv(command, parent, root):
    """One valid call of COMMAND with each of its value flags given once."""
    values = {flag: first for cmd, flag, first, _second in REPEATABLE_VALUE_FLAGS if cmd == command}
    argv = [command]
    for flag, value in values.items():
        argv += [flag, {"ROOT": str(root), "PARENT": str(parent)}.get(value, value)]
    return argv


def _refused_repeat(capsys, argv, flag):
    with pytest.raises(SystemExit) as exc:
        review_scratch.main(argv)
    assert exc.value.code == review_scratch.USAGE, argv
    captured = capsys.readouterr()
    assert captured.err.splitlines()[0] == f"review-scratch: error: argument {flag}: given more than once", captured.err
    assert captured.out == ""


def test_the_repeat_table_names_every_value_flag_of_every_subcommand():
    """The table below covers exactly the flags that take a value, so a new one is
    pinned too; --help and --dry-run take none."""
    parser = review_scratch.build_parser()
    [subparsers] = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]
    found = {
        (name, option)
        for name, sub in subparsers.choices.items()
        for action in sub._actions
        if action.option_strings and action.nargs != 0
        for option in action.option_strings
    }
    assert found == {(cmd, flag) for cmd, flag, _first, _second in REPEATABLE_VALUE_FLAGS}


@pytest.mark.parametrize(
    "command, flag, second",
    [(cmd, flag, second) for cmd, flag, _first, second in REPEATABLE_VALUE_FLAGS],
    ids=[f"{cmd}{flag}" for cmd, flag, _first, _second in REPEATABLE_VALUE_FLAGS],
)
def test_every_value_flag_given_twice_is_a_usage_error_that_changes_nothing(
    tmp_path, capsys, monkeypatch, command, flag, second
):
    """A value flag given twice exits 1 naming the flag, instead of keeping the last
    value, and creates, ends, prunes or sweeps nothing."""
    monkeypatch.chdir(tmp_path)
    parent, root, before = _repeat_fixture(tmp_path)
    value = {"ROOT": str(root), "PARENT": str(parent)}.get(second, second)
    _refused_repeat(capsys, _base_argv(command, parent, root) + [flag, value], flag)
    assert _tree(tmp_path) == before


@pytest.mark.parametrize(
    "command, flags, flag",
    [
        ("prune", ["--keep", "5", "--keep", "0"], "--keep"),
        ("prune", ["--keep=5", "--keep=0"], "--keep"),
        ("prune", ["--kee", "5", "--keep", "0"], "--keep"),
        ("prune", ["--keep=5", "--ke", "0"], "--keep"),
        ("end", ["--label", "r01", "--label", "r02"], "--label"),
        ("end", ["--label=r01", "--lab=r02"], "--label"),
        ("begin", ["--orphan-hours=0", "--orph", "24"], "--orphan-hours"),
        ("sweep", ["--par", "PARENT", "--parent=PARENT"], "--parent"),
    ],
    ids=["prune-keep", "prune-keep-eq", "prune-keep-abbrev", "prune-keep-eq-then-abbrev", "end-label",
         "end-label-eq-abbrev", "begin-orphan-hours-eq-abbrev", "sweep-parent-abbrev-eq"],
)
def test_a_repeat_in_any_form_is_refused_and_changes_nothing(tmp_path, capsys, monkeypatch, command, flags, flag):
    """'prune --keep 5 --keep 0' keeps every round and the root, 'end --label r01
    --label r02' ends neither round, and the = and abbreviated forms are refused the
    same way, naming the flag in full."""
    monkeypatch.chdir(tmp_path)
    parent, root, before = _repeat_fixture(tmp_path)
    argv = _base_argv(command, parent, root)
    at = argv.index(flag)
    del argv[at:at + 2]
    filled = [arg.replace("PARENT", str(parent)) for arg in flags]
    _refused_repeat(capsys, argv + filled, flag)
    assert _tree(tmp_path) == before
    assert (root / "r01").is_dir() and (root / "r02").is_dir()


@pytest.mark.parametrize("command", ["begin-keep", "prune-keep"])
def test_a_value_flag_given_once_still_works_including_one_with_a_default(tmp_path, capsys, command):
    """One occurrence of a flag is taken as before, including begin --keep, which has a
    default, so the repeat check counts the flags given, not the values set."""
    parent, root, _before = _repeat_fixture(tmp_path)
    if command == "begin-keep":
        rc, _out, err = run(
            capsys, "begin", "--root", str(root), "--session", "0a1b2c3d", "--label", "r03", "--keep", "1",
            "--min-free-gb", "0", "--orphan-hours", "0",
        )
        assert rc == 0, err
        assert sorted(p.name for p in root.iterdir() if p.name.startswith("r")) == ["r03"], err
    else:
        rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", "0a1b2c3d", "--keep", "1")
        assert rc == 0, err
        assert sorted(p.name for p in root.iterdir() if p.name.startswith("r")) == ["r02"], err


def test_begin_refuses_a_symlinked_tmp(tmp_path, capsys):
    root = make_root(tmp_path)
    foreign = tmp_path / "foreign-tmp"
    foreign.mkdir()
    round_dir = root / "r01"
    round_dir.mkdir(mode=0o700)
    (round_dir / "tmp").symlink_to(foreign, target_is_directory=True)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 2
    assert "refused" in err
    assert out == ""
    assert (round_dir / "tmp").is_symlink()


@pytest.mark.parametrize("suffix", ["/", "/."])
def test_symlink_root_with_separator_or_dot_is_refused(tmp_path, capsys, suffix):
    real_root = tmp_path / "pact-review-real"
    real_root.mkdir(mode=0o700)
    link_root = tmp_path / "pact-review-link"
    link_root.symlink_to(real_root, target_is_directory=True)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(link_root) + suffix,
        "--label",
        "r01",
        "--min-free-gb",
        "0",
    )
    assert rc == 2
    assert "refused" in err
    # The exact phrase cannot occur in a fixture path; a bare "symlink" can
    # (pytest's tmp_path carries the test name), which would bind the fixture
    # rather than the guard. Only normalization reaches this islink refusal.
    assert "root must not be a symlink" in err
    assert out == ""
    assert not (real_root / "r01").exists()


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "-1"])
def test_non_finite_or_negative_thresholds_are_refused(tmp_path, capsys, value):
    root = make_root(tmp_path)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", f"--min-free-gb={value}"
    )
    assert rc == 1
    assert "review-scratch: error:" in err
    assert out == ""
    assert not (root / "r01").exists()


def test_nan_threshold_from_environment_is_refused(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    monkeypatch.setenv("PACT_REVIEW_MIN_FREE_GB", "nan")
    rc, out, err = run(capsys, "begin", "--root", str(root), "--label", "r01")
    assert rc == 1
    assert "review-scratch: error:" in err
    assert out == ""
    assert not (root / "r01").exists()

@pytest.mark.parametrize(
    ("flag", "env", "default", "suffix"),
    [
        (None, None, 5.0, ""),
        (None, None, float("nan"), ""),
        (None, "5", 96.0, " (from PACT_REVIEW_ORPHAN_HOURS)"),
        (5.0, None, 96.0, ""),
    ],
    ids=["default-too-low", "default-not-finite", "env", "flag"],
)
def test_an_orphan_age_error_names_the_variable_only_when_it_gave_the_value(monkeypatch, flag, env, default, suffix):
    """A refused orphan age names PACT_REVIEW_ORPHAN_HOURS as its source only when the
    value came from that variable, never for the default or the flag."""
    monkeypatch.setattr(review_scratch, "DEFAULT_ORPHAN_HOURS", default)
    if env is None:
        monkeypatch.delenv("PACT_REVIEW_ORPHAN_HOURS", raising=False)
    else:
        monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", env)
    with pytest.raises(review_scratch.UsageError) as exc:
        review_scratch.resolve_orphan_hours(flag)
    message = str(exc.value)
    value = "nan" if default != default else "5"
    assert message.endswith(f": {value}{suffix}"), message


def test_group_writable_root_is_refused(tmp_path, capsys):
    root = make_root(tmp_path)
    os.chmod(root, 0o770)
    for argv in (
        ("begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"),
        ("end", "--root", str(root), "--label", "r01"),
        ("prune", "--root", str(root), "--keep", "0"),
    ):
        rc, out, err = run(capsys, *argv)
        assert rc == 2
        assert "refused" in err
        assert out == ""
    assert not (root / "r01").exists()


def test_group_writable_target_round_is_refused(tmp_path, capsys):
    root = make_root(tmp_path)
    round_dir = make_round(root, "r1", files=("keep.txt",))
    os.chmod(round_dir, 0o770)
    for argv in (
        ("begin", "--root", str(root), "--label", "r1", "--min-free-gb", "0"),
        ("end", "--root", str(root), "--label", "r1"),
    ):
        # Not private (begin re-privatizes the root): end's strict check applies.
        os.chmod(root, 0o755)
        rc, out, err = run(capsys, *argv)
        assert rc == 2
        assert "refused" in err
        assert out == ""
    assert (round_dir / "keep.txt").is_file()


def test_unsafe_candidate_round_is_skipped_and_reported(tmp_path, capsys):
    root = make_root(tmp_path)
    os.chmod(root, 0o755)  # not private: the strict child check applies
    unsafe = make_round(root, "r0", files=("keep.txt",))
    make_round(root, "r1", mtime=2_000)
    os.utime(unsafe, (1_000, 1_000))
    os.chmod(unsafe, 0o770)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0
    assert f"skipped {_q(unsafe)}" in err
    assert (unsafe / "keep.txt").is_file()


def test_unsafe_survivor_round_tmp_is_not_cleared(tmp_path, capsys):
    """An unsafe round is never cleared, even when it fills a retention slot."""
    root = make_root(tmp_path)
    safe = make_round(root, "r0", mtime=1_000, files=("tmp/old.txt",))
    unsafe = make_round(root, "r1", mtime=2_000, files=("tmp/keep.txt",))
    os.chmod(unsafe, 0o770)
    os.chmod(root, 0o755)  # not private, so begin's strict check applies
    rc, _out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r2",
        "--keep",
        "2",
        "--min-free-gb",
        "0",
    )
    assert rc == 0
    assert f"skipped {_q(unsafe)}" in err
    assert (unsafe / "tmp" / "keep.txt").is_file()
    # The one safe candidate fills the surviving slot and has its tmp cleared.
    assert (safe / "tmp").is_dir()
    assert not (safe / "tmp" / "old.txt").exists()


def test_unsafe_candidate_does_not_consume_a_retention_slot(tmp_path, capsys):
    """A skipped unsafe round must not displace the safe round that should survive."""
    root = make_root(tmp_path)
    unsafe = make_round(root, "r1", mtime=3_000, files=("tmp/keep.txt",))
    safe_old = make_round(root, "r2", mtime=2_000, files=("tmp/old.txt",))
    safe_new = make_round(root, "r3", mtime=1_000)
    os.chmod(unsafe, 0o770)
    os.chmod(root, 0o755)  # not private, so begin's strict check applies
    rc, _out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r4",
        "--keep",
        "2",
        "--min-free-gb",
        "0",
    )
    assert rc == 0
    assert f"skipped {_q(unsafe)}" in err
    assert (unsafe / "tmp" / "keep.txt").is_file()
    assert safe_old.is_dir()  # the only safe round in the keep-1 slot
    assert not safe_new.exists()  # pruned; it must not be displaced by r1
    assert (root / "r4").is_dir()


@needs_non_root
def test_mode_000_tree_is_still_deletable(tmp_path, capsys):
    root = make_root(tmp_path)
    round_dir = make_round(root, "r1", files=("nested/x.txt", "tmp/t.txt"))
    os.chmod(round_dir / "nested", 0o000)
    os.chmod(round_dir, 0o000)
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 0, err
    assert not round_dir.exists()


def test_created_directories_are_private(tmp_path, capsys):
    root = tmp_path / "pact-review-private"
    rc, out, _err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        "cold",
        "--min-free-gb",
        "0",
    )
    assert rc == 0
    assert json.loads(out)["scratch_dir"] == str(root / "r01")
    for path in (root, root / "r01", root / "r01" / "tmp", root / "r01" / "cold"):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o700


def test_existing_root_is_tightened_to_private(tmp_path, capsys):
    root = make_root(tmp_path)
    os.chmod(root, 0o750)
    rc, _out, _err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    assert stat.S_IMODE(os.stat(root).st_mode) == 0o700


def test_deletion_unlinks_an_in_tree_symlink_without_following_it(tmp_path, capsys):
    root = make_root(tmp_path)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    round_dir = make_round(root, "r1", files=("x.txt", "tmp/tmp.txt"))
    (round_dir / "link").symlink_to(foreign, target_is_directory=True)
    (round_dir / "tmp" / "tmp-link").symlink_to(foreign, target_is_directory=True)
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 0, err
    assert not round_dir.exists()
    assert (foreign / "keep.txt").is_file()


def test_deletion_never_re_resolves_a_path_by_name(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    make_round(root, "r1", files=("nested/x.txt",))
    real_unlink, real_rmdir = os.unlink, os.rmdir
    unlink_dir_fds = []
    rmdir_dir_fds = []

    def record_unlink(path, *args, **kwargs):
        unlink_dir_fds.append(kwargs.get("dir_fd"))
        return real_unlink(path, *args, **kwargs)

    def record_rmdir(path, *args, **kwargs):
        rmdir_dir_fds.append(kwargs.get("dir_fd"))
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", record_unlink)
    monkeypatch.setattr(os, "rmdir", record_rmdir)
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 0, err
    assert unlink_dir_fds and all(fd is not None for fd in unlink_dir_fds)
    assert rmdir_dir_fds and all(fd is not None for fd in rmdir_dir_fds)
    assert not (root / "r1").exists()


def test_negative_keep_is_a_usage_error(tmp_path, capsys):
    root = make_root(tmp_path)
    make_round(root, "r1")
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "-1")
    assert rc == 1
    assert "must be >= 0" in err
    assert out == ""
    assert (root / "r1").is_dir()


def test_non_numeric_environment_threshold_is_a_usage_error(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    monkeypatch.setenv("PACT_REVIEW_MIN_FREE_GB", "not-a-number")
    rc, out, err = run(capsys, "begin", "--root", str(root), "--label", "r01")
    assert rc == 1
    assert "is not a number" in err
    assert out == ""
    assert not (root / "r01").exists()


def test_disk_measurement_error_is_a_refusal(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)

    def failing_disk_usage(_path):
        raise OSError(5, "I/O error", _path)

    monkeypatch.setattr(review_scratch.shutil, "disk_usage", failing_disk_usage)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 3
    assert "cannot measure free space" in err
    assert out == ""
    assert not (root / "r01").exists()


def test_unstatable_candidate_is_skipped_and_reported(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)

    class Entry:
        name = "r1"
        path = str(root / "r1")

        def is_dir(self, follow_symlinks=False):
            return True

        def stat(self, follow_symlinks=False):
            raise OSError(5, "I/O error", self.path)

    class Scandir:
        def __enter__(self):
            return iter([Entry()])

        def __exit__(self, *exc_info):
            return False

    monkeypatch.setattr(review_scratch.os, "scandir", lambda _path: Scandir())
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0
    assert "warning: skipped" in err
    assert out == ""


def test_retained_round_with_a_symlinked_tmp_is_skipped_and_reported(tmp_path, capsys):
    root = make_root(tmp_path)
    previous = root / "r0"
    previous.mkdir(mode=0o700)
    foreign = tmp_path / "foreign-tmp"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    (previous / "tmp").symlink_to(foreign, target_is_directory=True)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--keep", "2",
        "--min-free-gb", "0",
    )
    assert rc == 0
    assert "skipped" in err and "symlink" in err
    assert (foreign / "keep.txt").is_file()
    assert (previous / "tmp").is_symlink()


def test_unverifiable_root_safety_is_a_refusal(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    real_stat = os.stat

    def fake_stat(path, *args, **kwargs):
        if kwargs.get("follow_symlinks") is False and os.fspath(path) == str(root):
            raise OSError(5, "I/O error", path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "stat", fake_stat)
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 2
    assert "cannot verify" in err
    assert out == ""


def test_an_unopenable_root_is_a_usage_error(tmp_path, capsys, monkeypatch):
    root = tmp_path / "pact-review-unopenable"
    real_open = os.open

    def fake_open(path, flags, *args, **kwargs):
        if os.fspath(path) == str(root):
            raise OSError(errno.EACCES, "Permission denied", path)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "open", fake_open)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 1
    assert "cannot create root" in err
    assert out == ""


def test_candidate_whose_safety_stat_fails_is_skipped_not_deleted(
    tmp_path, capsys, monkeypatch
):
    """The failure is in the safety gate's lstat of the round's name in the opened
    root, not scan_rounds' DirEntry.stat (covered by
    test_unstatable_candidate_is_skipped_and_reported).
    """
    root = make_root(tmp_path)
    make_round(root, "r0")
    real_stat = os.stat

    def fake_stat(path, *args, **kwargs):
        if kwargs.get("follow_symlinks") is False and _names_in(path, kwargs.get("dir_fd"), root / "r0"):
            raise OSError(5, "I/O error", path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "stat", fake_stat)
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0
    assert "warning: skipped" in err
    assert (root / "r0").is_dir()


def test_nearest_existing_walks_up_to_an_existing_ancestor(tmp_path):
    missing = tmp_path / "pact-review-missing" / "r01" / "tmp"
    assert review_scratch.nearest_existing(str(missing)) == str(tmp_path)


def _rmtree_iterative(path):
    """Remove a deep tree without recursion, so a failed arm leaves no 1500-deep
    tree for pytest's recursive tmp_path teardown to crash on."""
    root_fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stack = [{"fd": root_fd, "entries": os.scandir(root_fd), "parent": None, "name": None}]
    while stack:
        frame = stack[-1]
        try:
            entry = next(frame["entries"])
        except StopIteration:
            frame["entries"].close()
            os.close(frame["fd"])
            stack.pop()
            if frame["parent"] is not None:
                os.rmdir(frame["name"], dir_fd=frame["parent"])
            continue
        if entry.is_dir(follow_symlinks=False):
            child = os.open(
                entry.name,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=frame["fd"],
            )
            stack.append(
                {"fd": child, "entries": os.scandir(child), "parent": frame["fd"], "name": entry.name}
            )
        else:
            os.unlink(entry.name, dir_fd=frame["fd"])


_DEEP_END_CHILD = r"""
import importlib.util, os, resource, sys
script, root, session, margin = sys.argv[1:5]
spec = importlib.util.spec_from_file_location("review_scratch", script)
review_scratch = importlib.util.module_from_spec(spec)
sys.modules["review_scratch"] = review_scratch
spec.loader.exec_module(review_scratch)
open_now = 0
for fd in range(4096):
    try:
        os.fstat(fd)
    except OSError:
        continue
    open_now += 1
soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
limit = open_now + int(margin)
if soft != resource.RLIM_INFINITY and soft < limit:
    sys.exit(97)
resource.setrlimit(resource.RLIMIT_NOFILE, (limit, hard))
sys.exit(review_scratch.main(["end", "--root", root, "--label", "r01", "--session", session]))
"""


def test_end_on_a_tree_deeper_than_the_descriptor_limit_exits_4_and_keeps_it(tmp_path):
    """end has no depth cap and holds one descriptor per level, so a round deeper than
    the descriptor limit it runs under is not deleted: a child that only lowers its
    limit (never raises it, as a real end does not) exits 4, reports the failure, and
    the round is still there to remove by hand."""
    depth = 200
    margin = 32  # well below depth, well above what end needs besides the levels
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    fd = os.open(round_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for _ in range(depth):
            os.mkdir("d", dir_fd=fd)
            child = os.open("d", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        os.close(os.open("leaf.txt", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=fd))
    finally:
        os.close(fd)
    result = subprocess.run(
        [CHILD_PYTHON, "-c", _DEEP_END_CHILD, str(SCRIPT), str(root), session_for(str(root)), str(margin)],
        capture_output=True, text=True, timeout=120, check=False,
    )
    if result.returncode == 97:
        pytest.skip("the soft open-file limit is already below the margin this arm lowers it to")
    try:
        assert result.returncode == review_scratch.DELETE_FAILED, result.stderr
        assert f"[Errno {errno.EMFILE}]" in result.stderr, result.stderr
        assert round_dir.is_dir()
    finally:
        _rmtree_iterative(round_dir)


def test_deep_tree_is_deleted_iteratively(tmp_path, capsys):
    """1500 levels: a recursive walk hits the recursion limit, so this arm reds
    under one. The tree is built and cleaned with dir_fd-relative calls because a
    1500-deep path exceeds macOS PATH_MAX. The soft RLIMIT_NOFILE is raised for
    the run because end holds one descriptor per level and has no depth cap, so
    this recursion arm needs depth + 64 descriptors; a real end never raises it,
    which test_end_on_a_tree_deeper_than_the_descriptor_limit_exits_4_and_keeps_it
    covers. Skipped with the measured hard limit where the platform will not allow
    the raise."""
    depth = 1500
    needed = depth + 64
    resource = pytest.importorskip("resource")
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard != resource.RLIM_INFINITY and hard < needed:
        pytest.skip(f"hard RLIMIT_NOFILE={hard} < {needed} needed for {depth} levels")
    raised = soft < needed
    if raised:
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (needed, hard))
        except (OSError, ValueError) as exc:
            pytest.skip(f"cannot raise soft RLIMIT_NOFILE to {needed} (hard={hard}): {exc}")
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    try:
        fd = os.open(round_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for _ in range(depth):
                os.mkdir("d", dir_fd=fd)
                child = os.open(
                    "d", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                )
                os.close(fd)
                fd = child
            leaf = os.open("leaf.txt", os.O_WRONLY | os.O_CREAT, 0o600, dir_fd=fd)
            os.write(leaf, b"x")
            os.close(leaf)
        finally:
            os.close(fd)
        rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r01")
        assert rc == 0, err
        assert not round_dir.exists()
    finally:
        if round_dir.exists():
            _rmtree_iterative(round_dir)
        if raised:
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def test_refused_begin_does_not_prune_retained_rounds(tmp_path, capsys):
    """A refused target lane must be detected before any pruning or clearing."""
    root = make_root(tmp_path)
    retained = make_round(root, "r0", files=("keep.txt",))
    round_dir = make_round(root, "r01", mtime=2_000, files=("tmp/t.txt",))
    foreign = tmp_path / "foreign-begin"
    foreign.mkdir()
    (round_dir / "cold").symlink_to(foreign, target_is_directory=True)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        "cold",
        "--keep",
        "1",
        "--min-free-gb",
        "0",
    )
    assert rc == 2
    assert "refused" in err
    assert out == ""
    assert (retained / "keep.txt").is_file()
    assert not (foreign / "tmp").exists()


@needs_non_root
def test_unsearchable_root_is_refused_not_reported_absent(tmp_path, capsys):
    """lexists() is False on EACCES; end/prune must refuse, not report absent."""
    root = make_root(tmp_path)
    make_round(root, "r1", files=("x.txt",))
    os.chmod(root, 0o000)
    try:
        rc, out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
        assert rc == 2
        assert "refused" in err
        assert "absent=" not in err
        assert out == ""
        rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
        assert rc == 2
        assert "refused" in err
        assert out == ""
    finally:
        os.chmod(root, 0o700)


def test_prune_reports_an_unreadable_root(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    real_scandir = os.scandir

    def failing_scandir(path="."):
        if _lists(path, root):
            raise PermissionError(13, "Permission denied", str(root))
        return real_scandir(path)

    monkeypatch.setattr(review_scratch.os, "scandir", failing_scandir)
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 2
    assert "cannot read root" in err
    assert out == ""


def test_begin_writes_the_session_marker(tmp_path, capsys):
    root = make_root(tmp_path)  # pact-review-test, session derived "test"
    rc, _out, _err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    assert (root / ".pact-review-session").read_text(encoding="utf-8").strip() == "test"


@pytest.mark.parametrize("command", ["begin", "end", "prune"])
def test_mismatched_session_marker_is_refused(tmp_path, capsys, command):
    root = make_root(tmp_path)
    round_dir = make_round(root, "r1", files=("keep.txt",))
    (root / ".pact-review-session").write_text("other\n", encoding="utf-8")
    if command == "begin":
        argv = (
            "begin", "--root", str(root), "--session", "test", "--label", "r1",
            "--min-free-gb", "0",
        )
    elif command == "end":
        argv = ("end", "--root", str(root), "--session", "test", "--label", "r1")
    else:
        argv = ("prune", "--root", str(root), "--session", "test", "--keep", "0")
    rc, out, err = run(capsys, *argv)
    assert rc == 2
    assert "session marker" in err
    assert out == ""
    assert (round_dir / "keep.txt").is_file()


def _marker_lines(err):
    return [line for line in err.splitlines() if "no session marker" in line]


def test_markerless_root_is_warned_about_by_end_and_prune(tmp_path, capsys):
    """End and prune on an unmarked root print one warning, which says
    what they did: the marker was recreated."""
    root = make_root(tmp_path)
    make_round(root, "r1", files=("x.txt",))
    marker = root / review_scratch.SESSION_MARKER
    expected = [f"review-scratch: warning: root had no session marker; recreated: {_q(os.path.realpath(root))}"]
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 0
    assert _marker_lines(err) == expected, err
    assert marker.read_text(encoding="utf-8").strip() == "test"
    marker.unlink()
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 0
    assert _marker_lines(err) == expected, err
    assert marker.read_text(encoding="utf-8").strip() == "test"


@pytest.mark.parametrize("case", ["root-removed", "round-left"])
def test_keep_zero_reports_a_recreated_marker_only_when_the_marker_stays(tmp_path, capsys, monkeypatch, case):
    """prune --keep 0 on a root with no session marker writes one while it works. A
    run that removes it again, with the root, prints no 'recreated' line; a run
    whose round it cannot remove keeps the root and the marker, and prints it."""
    root = make_root(tmp_path)
    make_round(root, "r1", files=("x.txt",))
    if case == "round-left":
        real_remove = review_scratch.safe_remove_at

        def fail_r1(parent_fd, name, display_path, warnings):
            if name == "r1":
                return [(display_path, "PermissionError: simulated")]
            return real_remove(parent_fd, name, display_path, warnings)

        monkeypatch.setattr(review_scratch, "safe_remove_at", fail_r1)
    real = os.path.realpath(root)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    if case == "root-removed":
        assert rc == 0 and not os.path.lexists(real), err
        assert _marker_lines(err) == [], err
    else:
        assert rc == review_scratch.DELETE_FAILED, err
        assert (root / review_scratch.SESSION_MARKER).is_file()
        assert _marker_lines(err) == [f"review-scratch: warning: root had no session marker; recreated: {_q(real)}"], err


def test_rnn_named_non_directory_is_reported(tmp_path, capsys):
    root = make_root(tmp_path)
    foreign = tmp_path / "foreign-nondir"
    foreign.mkdir()
    link = root / "r9"
    link.symlink_to(foreign, target_is_directory=True)
    plain = root / "r8"
    plain.write_text("x", encoding="utf-8")
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 0
    assert f"skipped {_q(link)}: not a directory" in err
    assert f"skipped {_q(plain)}: not a directory" in err
    assert link.is_symlink()
    assert plain.is_file()


def test_mount_point_child_is_skipped_and_reported(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    round_dir = make_round(root, "r1", files=("mnt/x.txt",))
    real_fstat = os.fstat
    real_open_dir_at = review_scratch.open_dir_at
    foreign_fds = set()
    foreign_dev = os.stat(round_dir).st_dev + 12345

    def tracking_open(parent_fd, name, expected=None, check=None):
        fd = real_open_dir_at(parent_fd, name, expected, check)
        if name == "mnt":
            foreign_fds.add(fd)
        return fd

    def fake_fstat(fd):
        result = real_fstat(fd)
        if fd in foreign_fds:
            values = list(result)
            values[2] = foreign_dev  # st_dev
            return os.stat_result(values)
        return result

    monkeypatch.setattr(review_scratch, "open_dir_at", tracking_open)
    monkeypatch.setattr(review_scratch.os, "fstat", fake_fstat)
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 4
    assert "mount point" in err
    assert round_dir.is_dir()


def test_end_retries_its_round_removal_once_then_succeeds(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    round_dir = make_round(root, "r1", files=("x.txt",))
    real_rmdir = os.rmdir
    calls = {"round": 0}

    def flaky_rmdir(path, *args, **kwargs):
        if path == round_dir.name and kwargs.get("dir_fd") is not None:
            calls["round"] += 1
            if calls["round"] == 1:
                raise OSError(13, "transient", path)
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "rmdir", flaky_rmdir)
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 0, err
    assert calls["round"] == 2
    assert not round_dir.exists()


def test_lane_json_and_lane_tmp_are_created(tmp_path, capsys):
    root = make_root(tmp_path)
    rc, out, _err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        "cold",
        "--min-free-gb",
        "0",
    )
    assert rc == 0
    payload = json.loads(out)
    assert payload["lane"] == str(root / "r01" / "cold")
    assert payload["lane_tmp"] == str(root / "r01" / "cold" / "tmp")
    assert (root / "r01" / "cold" / "tmp").is_dir()


def test_json_has_null_lane_keys_without_lane(tmp_path, capsys):
    root = make_root(tmp_path)
    rc, out, _err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    payload = json.loads(out)
    assert payload["lane"] is None
    assert payload["lane_tmp"] is None
    assert "lane_tmp_len" not in payload


def test_lane_tmp_length_drives_the_warning(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    round_len = len(os.fsencode(os.path.join(str(root), "r01", "tmp")))
    lane = "w" * 40
    lane_len = len(os.fsencode(os.path.join(str(root), "r01", lane, "tmp")))
    assert lane_len > round_len
    monkeypatch.setattr(review_scratch, "TMPDIR_WARN_BYTES", round_len)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        lane,
        "--min-free-gb",
        "0",
    )
    assert rc == 0
    payload = json.loads(out)
    assert payload["lane_tmp_len"] == lane_len
    assert f"tmpdir_len={round_len}" in err
    # The warning fires on the longer lane path even though the round tmp is
    # exactly at the threshold.
    assert f"TMPDIR path is {lane_len} bytes" in err


def test_empty_marker_is_treated_as_absent(tmp_path, capsys):
    root = make_root(tmp_path)
    (root / ".pact-review-session").write_text("", encoding="utf-8")
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 0
    assert "no session marker" in err
    assert (root / ".pact-review-session").read_text(encoding="utf-8").strip() == "test"
    rc, _out, _err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    assert (root / ".pact-review-session").read_text(encoding="utf-8").strip() == "test"


def test_marker_write_failure_leaves_no_empty_marker(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)

    def failing_write(_fd, _data):
        raise OSError(5, "I/O error")

    monkeypatch.setattr(review_scratch.os, "write", failing_write)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 2
    assert "cannot write session marker" in err
    assert out == ""
    assert not (root / ".pact-review-session").exists()


def test_refused_begin_with_a_plain_file_target_tmp_preserves_retained_rounds(
    tmp_path, capsys
):
    root = make_root(tmp_path)
    retained = make_round(root, "r0", files=("keep.txt",))
    round_dir = make_round(root, "r01", mtime=2_000)
    (round_dir / "tmp").write_text("not a directory", encoding="utf-8")
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--keep",
        "1",
        "--min-free-gb",
        "0",
    )
    assert rc == 2
    assert "scratch path must be a directory" in err
    assert out == ""
    assert (retained / "keep.txt").is_file()
    assert (round_dir / "tmp").is_file()


def test_directory_marker_is_refused_not_crashed(tmp_path, capsys):
    root = make_root(tmp_path)
    (root / ".pact-review-session").mkdir()
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 2
    assert "session marker must be a regular file" in err
    assert out == ""


def test_fifo_marker_is_refused_without_blocking(tmp_path):
    root = tmp_path / "pact-review-fifo"
    root.mkdir(mode=0o700)
    os.mkfifo(root / ".pact-review-session")
    result = subprocess.run(
        [
            CHILD_PYTHON,
            str(SCRIPT),
            "prune",
            "--root",
            str(root),
            "--session",
            "fifo",
            "--keep",
            "0",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 2
    assert "session marker must be a regular file" in result.stderr
    assert result.stdout == ""


def test_tmpdir_length_is_measured_in_bytes(tmp_path, capsys, monkeypatch):
    base = tmp_path / "é"
    base.mkdir()
    root = base / "pact-review-bytes"
    tmp_dir = os.path.join(str(root), "r01", "tmp")
    char_len = len(tmp_dir)
    byte_len = len(os.fsencode(tmp_dir))
    assert byte_len > char_len  # the non-ASCII parent costs extra bytes
    monkeypatch.setattr(review_scratch, "TMPDIR_WARN_BYTES", char_len)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    assert json.loads(out)["tmpdir_len"] == byte_len
    # Character counting would stay at the threshold and under-warn.
    assert f"TMPDIR path is {byte_len} bytes" in err


def test_begin_clears_retained_lane_tmps(tmp_path, capsys):
    root = make_root(tmp_path)
    previous = make_round(
        root, "r0", mtime=1_000, files=("tmp/cold.txt", "cold/tmp/warm.txt")
    )
    register_lane(previous, "cold")
    current = make_round(root, "r01", mtime=2_000, files=("cold/tmp/current.txt",))
    rc, _out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--keep",
        "2",
        "--min-free-gb",
        "0",
    )
    assert rc == 0, err
    assert not (previous / "tmp" / "cold.txt").exists()
    assert not (previous / "cold" / "tmp" / "warm.txt").exists()
    assert (previous / "tmp").is_dir()
    assert (previous / "cold" / "tmp").is_dir()
    # The current round's lane tmp is not a retained round's temp.
    assert (current / "cold" / "tmp" / "current.txt").is_file()


@needs_non_root
def test_unreadable_retained_tmp_warns_and_leaves_round_intact(tmp_path, capsys):
    root = make_root(tmp_path)
    previous = make_round(root, "r0", mtime=1_000, files=("tmp/keep.txt",))
    make_round(root, "r01", mtime=2_000)
    os.chmod(previous, 0o000)
    try:
        rc, _out, err = run(
            capsys,
            "begin",
            "--root",
            str(root),
            "--label",
            "r01",
            "--keep",
            "2",
            "--min-free-gb",
            "0",
        )
    finally:
        os.chmod(previous, 0o700)
    assert rc == 0
    assert "cannot inspect" in err
    assert (previous / "tmp" / "keep.txt").is_file()


def test_reserved_lane_name_is_refused(tmp_path, capsys):
    root = make_root(tmp_path)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        "tmp",
        "--min-free-gb",
        "0",
    )
    assert rc == review_scratch.USAGE, err
    assert err == "review-scratch: error: lane name 'tmp' is reserved\n", err
    assert out == ""
    assert not (root / "r01").exists()


@pytest.mark.parametrize("session", ["UPPER", "", "a" * 65, "bad_tag"])
def test_invalid_session_grammar_is_refused(tmp_path, capsys, session):
    root = tmp_path / "pact-review-test"
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--session",
        session,
        "--label",
        "r01",
        "--min-free-gb",
        "0",
    )
    assert rc == review_scratch.USAGE, err
    assert err == f"review-scratch: error: session must match [a-z0-9][a-z0-9-]{{0,63}}: {session!r}\n", err
    assert out == ""
    assert not root.exists()


def test_lane_length_bound_is_behavioral(tmp_path, capsys):
    """237 bytes is the largest lane whose marker name fits NAME_MAX (255 minus
    the 18-byte prefix); 238 is refused before anything is created. Literals,
    not LANE_MAX_BYTES, so a constant regression reds this arm."""
    lane_ok = "a" * 237
    root_ok = tmp_path / "pact-review-ok"
    rc, _out, err = run(
        capsys,
        "begin",
        "--root",
        str(root_ok),
        "--label",
        "r01",
        "--lane",
        lane_ok,
        "--min-free-gb",
        "0",
    )
    assert rc == 0, err
    marker = root_ok / "r01" / (review_scratch.LANE_MARKER_PREFIX + lane_ok)
    assert marker.is_file()
    assert len(marker.name.encode()) == 255

    root_bad = tmp_path / "pact-review-bad"
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root_bad),
        "--label",
        "r01",
        "--lane",
        "a" * 238,
        "--min-free-gb",
        "0",
    )
    assert rc == review_scratch.USAGE, err
    assert err.startswith("review-scratch: error: lane must be at most 237 bytes: "), err
    assert out == ""
    assert not root_bad.exists()


def test_exit3_reports_deletion_failures(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    make_round(root, "r0", mtime=1_000, files=("x.txt",))
    make_round(root, "r1", mtime=2_000)
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=5 * 1024 ** 3),
    )
    real_rmdir = os.rmdir

    def failing_rmdir(path, *args, **kwargs):
        if path in {"r0", "r1"} and kwargs.get("dir_fd") is not None:
            raise OSError(13, "Permission denied", path)
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "rmdir", failing_rmdir)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r2",
        "--keep",
        "2",
        "--min-free-gb",
        "15",
    )
    assert rc == 3
    assert out == ""
    assert "failed=" in err
    assert str(root / "r0") in err
    assert str(root / "r1") in err
    assert (root / "r0").is_dir()
    assert (root / "r1").is_dir()
    assert not (root / "r2").exists()


def test_exit3_names_unsafe_candidates(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    unsafe = make_round(root, "r0")
    os.chmod(unsafe, 0o770)
    os.chmod(root, 0o755)  # not private, so begin's strict check applies
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=5 * 1024 ** 3),
    )
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r1",
        "--keep",
        "0",
        "--min-free-gb",
        "15",
    )
    assert rc == 3
    assert out == ""
    assert f"skipped {_q(unsafe)}" in err
    assert not (root / "r1").exists()


def test_create_failure_removes_the_round_it_created(tmp_path, capsys, monkeypatch):
    root = tmp_path / "pact-review-test"
    real_ensure = review_scratch.ensure_private_child

    def failing_ensure(parent_fd, name, display_path):
        if name == "reviewer":
            raise OSError(errno.EIO, "I/O error", display_path)
        return real_ensure(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", failing_ensure)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        "reviewer",
        "--min-free-gb",
        "0",
    )
    assert rc == 1
    assert out == ""
    assert "cannot create scratch directory" in err
    assert str(root / "r01" / "reviewer") in err
    assert root.is_dir()
    assert not (root / "r01").exists()


def test_create_failure_preserves_a_preexisting_round(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    retained = make_round(root, "r01", files=("keep.txt",))
    real_ensure = review_scratch.ensure_private_child

    def failing_ensure(parent_fd, name, display_path):
        if name == "reviewer":
            raise OSError(errno.EIO, "I/O error", display_path)
        return real_ensure(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", failing_ensure)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        "reviewer",
        "--min-free-gb",
        "0",
    )
    assert rc == 1
    assert out == ""
    assert (retained / "keep.txt").is_file()
    assert not (retained / "tmp").exists()


def test_retained_tmp_clear_retries_once(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    previous = make_round(root, "r0", mtime=1_000, files=("tmp/old.txt",))
    make_round(root, "r1", mtime=2_000)
    real_unlink = os.unlink
    calls = {"n": 0}

    def flaky_unlink(path, *args, **kwargs):
        if os.fspath(path) == "old.txt" and kwargs.get("dir_fd") is not None:
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError(13, "transient", path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", flaky_unlink)
    rc, _out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r1",
        "--keep",
        "2",
        "--min-free-gb",
        "0",
    )
    assert rc == 0, err
    assert calls["n"] == 2
    assert not (previous / "tmp" / "old.txt").exists()
    assert "failed=" not in err


def test_prune_report_carries_skipped_labels(tmp_path, capsys):
    root = make_root(tmp_path)
    os.chmod(root, 0o755)  # not private: the strict child check applies
    unsafe = make_round(root, "r0")
    os.chmod(unsafe, 0o770)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (root / "r5").symlink_to(foreign, target_is_directory=True)
    make_round(root, "r6", mtime=2_000)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0
    assert "skipped=r5,r0" in err
    assert (root / "r5").is_symlink()
    assert unsafe.is_dir()


def test_begin_report_line_carries_the_session(tmp_path, capsys):
    root = make_root(tmp_path)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    assert "session=test" in err


def test_tmpdir_warning_names_the_bench_budget(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    monkeypatch.setattr(review_scratch, "TMPDIR_WARN_BYTES", 1)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    assert "51-char budget" in err
    assert "external evaluation harness's sandbox bridge" in err
    assert "native_eval.py" not in err, (
        "consumer stderr must name the budget, not cite the repository path "
        "that happens to define it"
    )


def test_cli_help_and_usage_errors_teach_examples():
    helped = subprocess.run(
        [CHILD_PYTHON, str(SCRIPT), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert helped.returncode == 0
    assert "Examples:" in helped.stdout
    assert " begin " in helped.stdout
    assert " end " in helped.stdout
    assert " prune " in helped.stdout

    wrong = subprocess.run(
        [CHILD_PYTHON, str(SCRIPT), "begin", "--session", "test", "--label", "r1"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert wrong.returncode == 1
    assert "Example:" in wrong.stderr
    assert " begin --root " in wrong.stderr
    assert wrong.stdout == ""


def test_missing_intermediate_parents_are_created_private(tmp_path, capsys):
    parent = tmp_path / "a" / "b"
    root = parent / "pact-review-test"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert stat.S_IMODE(os.stat(tmp_path / "a").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(parent).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(root).st_mode) == 0o700


@needs_non_root
def test_read_only_round_and_nested_directory_are_deleted(tmp_path, capsys):
    """0o500 (read+execute) trees delete only because each open directory fd is
    fchmodded to 0o700 before its entries are unlinked; deleting either fchmod
    turns this into exit 4."""
    root = make_root(tmp_path)
    round_dir = make_round(root, "r1", files=("nested/x.txt",))
    os.chmod(round_dir / "nested", 0o500)
    os.chmod(round_dir, 0o500)
    try:
        rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
        assert rc == 0, err
        assert not round_dir.exists()
    finally:
        for path in (round_dir / "nested", round_dir):
            if path.exists():
                os.chmod(path, 0o700)


def test_begin_exit4_still_creates_a_usable_round(tmp_path, capsys, monkeypatch):
    """A failed older-round delete is exit 4, not a failed begin: the round is
    created and stdout is the same single valid JSON line."""
    root = make_root(tmp_path)
    old = make_round(root, "r0", mtime=1_000, files=("x.txt",))
    real_rmdir = os.rmdir

    def failing_rmdir(path, *args, **kwargs):
        if path == "r0" and kwargs.get("dir_fd") is not None:
            raise OSError(13, "Permission denied", path)
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "rmdir", failing_rmdir)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r1",
        "--keep",
        "1",
        "--min-free-gb",
        "0",
    )
    assert rc == 4
    assert len(out.splitlines()) == 1
    payload = json.loads(out)
    assert payload["scratch_dir"] == str(root / "r1")
    assert (root / "r1" / "tmp").is_dir()
    assert "failed=" in err
    assert str(old) in err


def test_root_lstat_failure_refuses_instead_of_reporting_absent(
    tmp_path, capsys, monkeypatch
):
    """path_state must raise on EACCES: lexists() would report the root absent
    and end would exit 0 with the round still on disk."""
    root = make_root(tmp_path)
    make_round(root, "r1", files=("x.txt",))
    real_lstat = os.lstat

    def failing_lstat(path, *args, **kwargs):
        if os.fspath(path) == str(root):
            raise OSError(errno.EACCES, "Permission denied", path)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "lstat", failing_lstat)
    rc, out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 2
    assert "cannot inspect" in err
    assert "absent=" not in err
    assert out == ""
    assert (root / "r1" / "x.txt").is_file()


def test_short_marker_write_is_refused_and_marker_removed(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    real_write = os.write

    def short_write(fd, data):
        real_write(fd, data[:2])
        return 2

    monkeypatch.setattr(review_scratch.os, "write", short_write)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 2
    assert "short write" in err
    assert out == ""
    assert not (root / review_scratch.SESSION_MARKER).exists()


def test_retained_lane_tmp_symlink_is_skipped_and_reported(tmp_path, capsys):
    root = make_root(tmp_path)
    previous = make_round(root, "r0", mtime=3_000, files=("cold/x.txt",))
    register_lane(previous, "cold")
    make_round(root, "r1", mtime=2_000)
    foreign = tmp_path / "foreign-lane-tmp"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    (previous / "cold" / "tmp").symlink_to(foreign, target_is_directory=True)
    rc, _out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r2",
        "--keep",
        "2",
        "--min-free-gb",
        "0",
    )
    assert rc == 0
    assert f"skipped {_q(previous / 'cold' / 'tmp')}: symlink" in err
    assert (previous / "cold" / "tmp").is_symlink()
    assert (foreign / "keep.txt").is_file()


def test_retained_round_tmp_symlink_is_skipped_and_quoted(tmp_path, capsys):
    """A retained round whose tmp is a symlink is left alone with a warning that
    quotes the tmp path."""
    root = make_root(tmp_path)
    previous = make_round(root, "r0", mtime=3_000)
    make_round(root, "r1", mtime=2_000)
    foreign = tmp_path / "foreign-round-tmp"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    (previous / "tmp").symlink_to(foreign, target_is_directory=True)
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r2", "--keep", "2", "--min-free-gb", "0")
    assert rc == 0, err
    assert f"review-scratch: warning: skipped {_q(previous / 'tmp')}: symlink" in err, err
    assert (previous / "tmp").is_symlink()
    assert (foreign / "keep.txt").is_file()


def test_symlink_entries_never_reach_open_dir_at(tmp_path, capsys, monkeypatch):
    """The in-loop is_symlink branch unlinks the link before any open attempt;
    without it the entry would reach open_dir_at and only ELOOP would stop it."""
    root = make_root(tmp_path)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    round_dir = make_round(root, "r1", files=("x.txt",))
    (round_dir / "link").symlink_to(foreign, target_is_directory=True)
    real_open_dir_at = review_scratch.open_dir_at
    opened = []

    def tracking_open_dir_at(parent_fd, name, expected=None, check=None):
        opened.append(name)
        return real_open_dir_at(parent_fd, name, expected, check)

    monkeypatch.setattr(review_scratch, "open_dir_at", tracking_open_dir_at)
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 0, err
    assert "link" not in opened
    assert not round_dir.exists()
    assert (foreign / "keep.txt").is_file()


def test_tmpdir_default_boundary_is_100_bytes(capsys):
    """The real TMPDIR_WARN_BYTES default is 100: a 100-byte tmp path does not
    warn, 101 does. The default is not monkeypatched; the path is built under a
    short resolved temp base so the boundary is reachable on any runner."""
    # The script measures tmpdir_len from realpath(root). On macOS /tmp is a
    # symlink to /private/tmp, so a base spelled /tmp builds a path whose
    # realpath is longer by the link target and the 100-byte arm would warn.
    try:
        base = Path(
            tempfile.mkdtemp(
                prefix="pact-pr-",
                dir=os.path.realpath(REAL_TEMPDIR),
            )
        )
    except OSError as exc:
        pytest.skip(f"cannot create a short resolved-temp base: {exc}")
    assert os.path.realpath(str(base)) == str(base), (
        "the boundary base must already be resolved, or the script's realpath "
        "measurement will not match the constructed byte length"
    )
    name = "pact-review-test"
    try:
        base_len = len(os.fsencode(str(base)))
        if 100 - base_len - len(name) - len("/r01/tmp") - 2 <= 0:
            pytest.skip(f"the resolved temp base {str(base)!r} is {base_len} bytes, too long to build a 100-byte path")
        for target, should_warn in ((100, False), (101, True)):
            pad_len = target - base_len - len(name) - len("/r01/tmp") - 2
            root = base / ("p" * pad_len) / name
            rc, out, err = run(
                capsys,
                "begin",
                "--root",
                str(root),
                "--label",
                "r01",
                "--min-free-gb",
                "0",
            )
            assert rc == 0, err
            actual = len(os.fsencode(os.path.join(str(root), "r01", "tmp")))
            assert actual == target
            payload = json.loads(out)
            assert payload["tmpdir_len"] == target, (
                "the script's realpath-based tmpdir_len must equal the "
                "constructed byte length"
            )
            assert f"tmpdir_len={target}" in err
            if should_warn:
                assert f"TMPDIR path is {target} bytes" in err
            else:
                assert "TMPDIR path is" not in err
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_unregistered_direct_child_tmp_is_not_cleared(tmp_path, capsys):
    """A cold reviewer's clone is a direct child of the round with its own tmp;
    only a begin-written lane marker registers a lane whose tmp is cleared."""
    root = make_root(tmp_path)
    previous = make_round(root, "r0", mtime=3_000)
    clone_tmp = previous / "clone" / "tmp"
    clone_tmp.mkdir(parents=True)
    (clone_tmp / "keep.txt").write_text("keep", encoding="utf-8")
    register_lane(previous, "cold")
    registered_tmp = previous / "cold" / "tmp"
    registered_tmp.mkdir(parents=True)
    (registered_tmp / "drop.txt").write_text("x", encoding="utf-8")
    make_round(root, "r1", mtime=2_000)
    rc, _out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r2",
        "--keep",
        "2",
        "--min-free-gb",
        "0",
    )
    assert rc == 0, err
    assert (clone_tmp / "keep.txt").is_file()
    assert not (registered_tmp / "drop.txt").exists()
    assert registered_tmp.is_dir()


def test_symlinked_lane_marker_is_skipped_and_reported(tmp_path, capsys):
    root = make_root(tmp_path)
    previous = make_round(root, "r0", mtime=3_000)
    lane_tmp = previous / "cold" / "tmp"
    lane_tmp.mkdir(parents=True)
    (lane_tmp / "keep.txt").write_text("keep", encoding="utf-8")
    foreign = tmp_path / "foreign-marker"
    foreign.write_text("x", encoding="utf-8")
    marker = previous / (review_scratch.LANE_MARKER_PREFIX + "cold")
    marker.symlink_to(foreign)
    make_round(root, "r1", mtime=2_000)
    rc, _out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r2",
        "--keep",
        "2",
        "--min-free-gb",
        "0",
    )
    assert rc == 0
    assert f"skipped lane marker {_q(marker)}: not a regular file" in err
    assert (lane_tmp / "keep.txt").is_file()
    assert marker.is_symlink()


def test_a_round_that_vanishes_before_its_stat_is_skipped_and_quoted(tmp_path, capsys, monkeypatch):
    """A round listed under the root whose stat then fails is skipped with a
    warning that quotes its path."""
    root = make_root(tmp_path)
    make_round(root, "r0", mtime=3_000)
    gone = make_round(root, "r1", mtime=2_000)
    real_scandir = os.scandir

    def vanishing_scandir(path=".", *args):
        it = real_scandir(path, *args)
        if not _lists(path, root):
            return it

        class Listing:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                it.close()

            def __iter__(self):
                for entry in it:
                    if entry.name == "r1":
                        os.rmdir(root / entry.name)  # gone after the listing, before its stat
                    yield entry

        return Listing()

    monkeypatch.setattr(review_scratch.os, "scandir", vanishing_scandir)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "5")
    assert rc == 0, err
    assert f"review-scratch: warning: skipped {_q(gone)}: " in err, err


def test_prune_safe_candidate_fills_the_slot_an_unsafe_one_cannot(tmp_path, capsys):
    root = make_root(tmp_path)
    os.chmod(root, 0o755)  # not private: the strict child check applies
    unsafe = make_round(root, "r3", mtime=3_000, files=("keep.txt",))
    safe_new = make_round(root, "r2", mtime=2_000)
    safe_old = make_round(root, "r1", mtime=1_000)
    os.chmod(unsafe, 0o770)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 0
    assert "skipped=r3" in err
    assert safe_new.is_dir()
    assert not safe_old.exists()
    assert unsafe.is_dir()
    assert (unsafe / "keep.txt").is_file()


def test_begin_registers_the_lane_with_a_0600_marker(tmp_path, capsys):
    root = make_root(tmp_path)
    rc, _out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        "cold",
        "--min-free-gb",
        "0",
    )
    assert rc == 0, err
    marker = root / "r01" / (review_scratch.LANE_MARKER_PREFIX + "cold")
    assert marker.is_file()
    assert stat.S_IMODE(os.stat(marker).st_mode) == 0o600
    assert marker.stat().st_size == 0


@pytest.mark.parametrize("kind", ["symlink", "directory"])
def test_begin_refuses_a_non_regular_lane_marker(tmp_path, capsys, kind):
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    marker = round_dir / (review_scratch.LANE_MARKER_PREFIX + "cold")
    if kind == "symlink":
        foreign = tmp_path / "foreign-marker"
        foreign.write_text("x", encoding="utf-8")
        marker.symlink_to(foreign)
    else:
        marker.mkdir()
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        "cold",
        "--min-free-gb",
        "0",
    )
    assert rc == 2
    assert "lane marker must be a regular file" in err
    assert out == ""
    if kind == "symlink":
        assert marker.is_symlink()
    else:
        assert marker.is_dir()


def test_exit3_refusal_line_names_pruned_labels(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    make_round(root, "r0", mtime=1_000)
    make_round(root, "r1", mtime=2_000)
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=5 * 1024 ** 3),
    )
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r2",
        "--keep",
        "2",
        "--min-free-gb",
        "15",
    )
    assert rc == 3
    assert out == ""
    assert "(pruned=r0,r1)" in err
    assert f"({_peer_review_trigger('pruned=<labels>', labels='r0,r1')})" in err, err
    assert not (root / "r2").exists()


def test_unsafe_root_message_names_the_private_tmpdir_fix(tmp_path, capsys):
    root = make_root(tmp_path)
    os.chmod(root, 0o770)
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 2
    assert "use a private TMPDIR or a --root under a directory you own" in err
    assert out == ""


@pytest.mark.parametrize("failures", [1, 2], ids=["retry-removes-it", "left-for-good"])
def test_keep_0_reports_a_round_only_while_it_is_left(tmp_path, capsys, monkeypatch, failures):
    """Keep 0's children pass retries a round the main loop failed to
    remove. Removed on the retry, it is pruned and the root goes, with no
    failed=; left after both, it is named once and the root stays (exit 4)."""
    root = make_root(tmp_path)
    r01 = make_round(root, "r01")
    real_remove = review_scratch.safe_remove_at
    calls = []

    def flaky(parent_fd, name, display_path, warnings):
        if str(display_path) == str(r01):
            calls.append(name)
            if len(calls) <= failures:
                return [(display_path, "PermissionError: simulated")]
        return real_remove(parent_fd, name, display_path, warnings)

    monkeypatch.setattr(review_scratch, "safe_remove_at", flaky)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert len(calls) == 2, calls
    if failures == 1:
        assert rc == 0, err
        assert "failed=" not in err and "root=removed" in err, err
        assert "pruned=r01" in err, err
        assert not root.exists()
    else:
        assert rc == review_scratch.DELETE_FAILED, err
        assert err.count(str(r01)) == 1, err
        assert "root=left" in err, err
        assert r01.is_dir()


@pytest.mark.parametrize("vanishes", [True, False], ids=["gone-before-the-report", "left"])
def test_keep_1_reports_a_failed_round_only_while_it_is_left(tmp_path, capsys, monkeypatch, vanishes):
    """With --keep 1, a round whose remove failed but that is gone before the
    report is pruned, with no failed= and exit 0; one still there is named once
    and exits 4."""
    root = make_root(tmp_path)
    r01 = make_round(root, "r01", mtime=1_000)
    r02 = make_round(root, "r02", mtime=2_000)
    real_remove = review_scratch.safe_remove_at
    calls = []

    def failing(parent_fd, name, display_path, warnings):
        if str(display_path) == str(r01):
            calls.append(name)
            if vanishes:
                real_remove(parent_fd, name, display_path, warnings)
            return [(display_path, "PermissionError: simulated")]
        return real_remove(parent_fd, name, display_path, warnings)

    monkeypatch.setattr(review_scratch, "safe_remove_at", failing)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert calls, "the failing remove never ran"
    assert r02.is_dir()
    if vanishes:
        assert rc == 0, err
        assert "failed=" not in err and "pruned=r01" in err, err
        assert not r01.exists()
    else:
        assert rc == review_scratch.DELETE_FAILED, err
        assert err.count(str(r01)) == 1, err
        assert r01.is_dir()


def test_keep_1_never_lists_a_kept_round_removed_during_the_prune_as_pruned(tmp_path, capsys, monkeypatch):
    """A kept round that someone else removes while prune removes the others is
    not listed in pruned=: only the rounds past --keep are ever pruned."""
    root = make_root(tmp_path)
    make_round(root, "r01", mtime=1_000)
    make_round(root, "r02", mtime=2_000)
    r03 = make_round(root, "r03", mtime=3_000)
    real_remove = review_scratch.safe_remove_at
    calls = []

    def remove_and_drop_the_kept_round(parent_fd, name, display_path, warnings):
        calls.append(name)
        if r03.exists():
            shutil.rmtree(r03)
        return real_remove(parent_fd, name, display_path, warnings)

    monkeypatch.setattr(review_scratch, "safe_remove_at", remove_and_drop_the_kept_round)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 0, err
    assert sorted(calls) == ["r01", "r02"], calls
    pruned = re.findall(r"pruned=(\S+)", err)
    assert len(pruned) == 1 and sorted(pruned[0].split(",")) == ["r01", "r02"], err


@pytest.mark.parametrize("symlink", [False, True], ids=["moved-aside", "moved-aside-symlink-left"])
@pytest.mark.parametrize("keep", [0, 1], ids=["keep-0", "keep-1"])
def test_a_round_left_in_a_root_moved_aside_during_the_prune_is_reported(
    tmp_path, capsys, monkeypatch, keep, symlink
):
    """r01's remove fails and another session's sweep moves the root aside before
    the report. r01 is still in the moved root, so prune names it in failed=,
    never lists it as pruned, and exits 4. A symlink left at the root path, to a
    directory with no r01, changes nothing and is not followed."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    make_round(root, "r01", mtime=1_000)
    make_round(root, "r02", mtime=2_000)
    aside = tmp_path / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-0badc0de"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    (elsewhere / "keep.txt").write_text("keep", encoding="utf-8")
    real_remove = review_scratch.safe_remove_at

    def fail_r01_and_move_the_root(parent_fd, name, display_path, warnings):
        if name != "r01":
            return real_remove(parent_fd, name, display_path, warnings)
        if not aside.exists():
            os.rename(real, aside)
            if symlink:
                os.symlink(elsewhere, real, target_is_directory=True)
        return [(display_path, "PermissionError: simulated")]

    monkeypatch.setattr(review_scratch, "safe_remove_at", fail_r01_and_move_the_root)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", str(keep))
    assert aside.exists(), "the injected move never ran"
    assert rc == review_scratch.DELETE_FAILED, err
    pruned = re.findall(r"pruned=(\S+)", err)
    assert len(pruned) == 1 and "r01" not in pruned[0].split(","), err
    assert "r01" in err.split("failed=", 1)[-1] and "failed=" in err, err
    assert (aside / "r01").is_dir()
    if keep == 0:
        # A round is still in the moved root, so the children pass keeps the marker.
        assert (aside / review_scratch.SESSION_MARKER).is_file(), sorted(os.listdir(aside))
    if keep == 0 and not symlink:
        assert " root=gone" in err and (
            f"review-scratch: warning: root {_q(real)} was moved aside during the prune (another session's sweep) "
            "with what this prune left in it; that sweep judges it"
        ) in err.splitlines(), err
    if keep == 0 and symlink:
        # A path is at the root name again, so the root reads as left, not moved aside.
        assert " root=left" in err and "moved aside during the prune" not in err, err
    if symlink:
        assert os.path.islink(real) and os.listdir(elsewhere) == ["keep.txt"], "prune followed the symlink"
        assert (elsewhere / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_keep_0_removes_the_root_once_a_failed_round_is_gone_by_the_report(tmp_path, capsys, monkeypatch):
    """With --keep 0, a round whose remove failed in both passes but that is gone
    after the children pass, before the report, leaves only the session marker,
    which prune removes with the root: root=removed, no failed=, exit 0."""
    root = make_root(tmp_path)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    make_round(root, "r01", files=("x.txt",))
    r01 = root / "r01"
    real_remove = review_scratch.safe_remove_at
    real_children = review_scratch.prune_root_children
    calls = []

    def fail_r01(parent_fd, name, display_path, warnings):
        if name != "r01":
            return real_remove(parent_fd, name, display_path, warnings)
        calls.append(name)
        return [(display_path, "PermissionError: simulated")]

    def children_then_r01_goes(*args, **kwargs):
        try:
            return real_children(*args, **kwargs)
        finally:
            shutil.rmtree(r01)

    monkeypatch.setattr(review_scratch, "safe_remove_at", fail_r01)
    monkeypatch.setattr(review_scratch, "prune_root_children", children_then_r01_goes)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert len(calls) == 2, calls
    assert rc == 0, err
    assert "root=removed" in err and "failed=" not in err and "pruned=r01" in err, err
    assert not root.exists()


def test_begins_low_space_prune_names_a_round_left_in_a_root_moved_aside(tmp_path, capsys, monkeypatch):
    """begin's low-space prune fails to remove r0 and another session's sweep
    moves the root aside before the report: r0 is still in the moved root, so the
    exit-3 line names it in failed= rather than dropping it as gone."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    make_round(root, "r0", mtime=1_000)
    make_round(root, "r1", mtime=2_000)
    aside = tmp_path / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-0badc0de"
    real_remove = review_scratch.safe_remove_at

    def fail_r0_and_move_the_root(parent_fd, name, display_path, warnings):
        if name != "r0":
            return real_remove(parent_fd, name, display_path, warnings)
        if not aside.exists():
            os.rename(real, aside)
        return [(display_path, "PermissionError: simulated")]

    monkeypatch.setattr(review_scratch, "safe_remove_at", fail_r0_and_move_the_root)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r2", "--keep", "3", "--min-free-gb", "100000"
    )
    assert aside.exists(), "the injected move never ran"
    assert rc == review_scratch.BELOW_THRESHOLD and out == "", err
    assert "failed=" in err and "r0" in err.split("failed=", 1)[1], err
    assert all("r0" not in item.split(",") for item in re.findall(r"pruned=([^\s);]+)", err)), err
    assert (aside / "r0").is_dir()


def test_a_failed_round_that_cannot_be_read_is_never_listed_as_pruned(tmp_path, capsys, monkeypatch):
    """A failed round whose presence cannot be read through the root (an error
    other than not-found) counts as still there: named once in failed=, never
    listed as pruned, exit 4."""
    root = make_root(tmp_path)
    r01 = make_round(root, "r01", mtime=1_000)
    make_round(root, "r02", mtime=2_000)
    real_remove = review_scratch.safe_remove_at
    real_stat = os.stat
    failed = []

    def fail_r01(parent_fd, name, display_path, warnings):
        if name == "r01":
            failed.append(name)
            return [(display_path, "PermissionError: simulated")]
        return real_remove(parent_fd, name, display_path, warnings)

    def unreadable_once_failed(path, *args, **kwargs):
        if failed and path == "r01" and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "safe_remove_at", fail_r01)
    monkeypatch.setattr(review_scratch.os, "stat", unreadable_once_failed)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert failed == ["r01"], failed
    assert rc == review_scratch.DELETE_FAILED, err
    assert f"failed={_q(r01)}" in err and " pruned=- " in err, err
    assert r01.is_dir()


def test_keep_0_names_a_symlink_it_could_not_remove_even_when_its_target_is_gone(tmp_path, capsys, monkeypatch):
    """A dangling symlink child whose removal fails is still there: its presence
    is read without following it, so failed= names the link (not the root's
    'Directory not empty') and the root is left."""
    root = make_root(tmp_path)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    link = root / "r9"  # round-named: prune --keep 0 keeps a hand-made name without trying it
    os.symlink(tmp_path / "nowhere", link)
    real_unlink = os.unlink
    tried = []

    def link_fails(path, *args, **kwargs):
        if path == "r9" and kwargs.get("dir_fd") is not None:
            tried.append(path)
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", link_fails)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert tried, "the injected failure never ran"
    assert rc == review_scratch.DELETE_FAILED, err
    assert " root=left" in err and f"failed={_q(link)}" in err, err
    assert "Directory not empty" not in err, err
    assert os.path.islink(link)


def test_keep_0_names_the_marker_when_its_last_removal_fails(tmp_path, capsys, monkeypatch):
    """Once the failed round is gone, prune --keep 0 removes the marker it kept;
    when that unlink fails (not not-found), failed= names the marker, not the
    root's 'Directory not empty', and the exit is 4."""
    root = make_root(tmp_path)
    marker = root / review_scratch.SESSION_MARKER
    marker.write_text("test\n", encoding="utf-8")
    r01 = make_round(root, "r01", files=("x.txt",))
    real_remove = review_scratch.safe_remove_at
    real_children = review_scratch.prune_root_children
    real_unlink = os.unlink
    late = []

    def fail_r01(parent_fd, name, display_path, warnings):
        if name != "r01":
            return real_remove(parent_fd, name, display_path, warnings)
        return [(display_path, "PermissionError: simulated")]

    def children_then_r01_goes(*args, **kwargs):
        try:
            return real_children(*args, **kwargs)
        finally:
            shutil.rmtree(r01)
            late.append(True)

    def marker_fails_late(path, *args, **kwargs):
        if late and path == review_scratch.SESSION_MARKER and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "safe_remove_at", fail_r01)
    monkeypatch.setattr(review_scratch, "prune_root_children", children_then_r01_goes)
    monkeypatch.setattr(review_scratch.os, "unlink", marker_fails_late)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert late, "the children pass never ran"
    assert rc == review_scratch.DELETE_FAILED, err
    assert " root=left" in err and f"failed={_q(marker)}" in err, err
    assert "Directory not empty" not in err, err
    assert marker.is_file()


def test_keep_0_names_a_root_it_cannot_list_and_keeps_its_marker(tmp_path, capsys, monkeypatch):
    """When prune --keep 0 cannot list the root for its children pass, the root
    itself is the failure: failed= names that listing error, and the marker stays,
    since a child it could not see may still be there."""
    root = make_root(tmp_path)
    marker = root / review_scratch.SESSION_MARKER
    marker.write_text("test\n", encoding="utf-8")
    make_round(root, "r01", files=("x.txt",))
    (root / "notes.txt").write_text("n", encoding="utf-8")
    real_scandir = os.scandir
    listed = []

    def unlistable_in_children_pass(path=".", *args, **kwargs):
        if isinstance(path, int) and sys._getframe(1).f_code.co_name == "prune_root_children":
            listed.append(path)
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "scandir", unlistable_in_children_pass)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert len(listed) == 1, "the injected listing failure never ran"
    assert rc == review_scratch.DELETE_FAILED, err
    assert f'root=left; failed={_q(root)}: "PermissionError: [Errno 13] Permission denied"' in err, err
    assert marker.is_file() and (root / "notes.txt").is_file()


def test_unmeasurable_free_space_after_pruning_names_the_labels(
    tmp_path, capsys, monkeypatch
):
    """The first measure fails after retention pruned r0; the exit-3 line still
    names the pruned label with the unparenthesized `; pruned=` token."""
    root = make_root(tmp_path)
    old = make_round(root, "r0", mtime=1_000)

    def failing_disk_usage(_path):
        raise OSError(5, "I/O error", _path)

    monkeypatch.setattr(review_scratch.shutil, "disk_usage", failing_disk_usage)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r1",
        "--keep",
        "1",
        "--min-free-gb",
        "0",
    )
    assert rc == 3
    assert out == ""
    assert "; pruned=r0" in err
    assert not old.exists()
    assert not (root / "r1").exists()


def test_unmeasurable_free_space_after_the_extra_prune_names_the_labels(
    tmp_path, capsys, monkeypatch
):
    """The second measure fails after the threshold extra-prune; the exit-3 line
    names both labels with the unparenthesized `; pruned=` token."""
    root = make_root(tmp_path)
    make_round(root, "r0", mtime=1_000)
    make_round(root, "r1", mtime=2_000)
    calls = {"n": 0}

    def flaky_disk_usage(_path):
        calls["n"] += 1
        if calls["n"] == 1:
            return types.SimpleNamespace(free=5 * 1024 ** 3)
        raise OSError(5, "I/O error", _path)

    monkeypatch.setattr(review_scratch.shutil, "disk_usage", flaky_disk_usage)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r2",
        "--keep",
        "2",
        "--min-free-gb",
        "15",
    )
    assert rc == 3
    assert out == ""
    assert calls["n"] == 2
    assert "; pruned=r0,r1" in err
    assert not (root / "r2").exists()


def test_invalid_lane_marker_is_skipped_and_reported(tmp_path, capsys):
    root = make_root(tmp_path)
    previous = make_round(root, "r0", mtime=3_000)
    lane_tmp = previous / "Bad_Lane" / "tmp"
    lane_tmp.mkdir(parents=True)
    (lane_tmp / "keep.txt").write_text("keep", encoding="utf-8")
    marker = previous / (review_scratch.LANE_MARKER_PREFIX + "Bad_Lane")
    marker.write_text("", encoding="utf-8")
    make_round(root, "r1", mtime=2_000)
    rc, _out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r2",
        "--keep",
        "2",
        "--min-free-gb",
        "0",
    )
    assert rc == 0
    assert f"skipped lane marker {_q(marker)}: invalid lane name" in err
    assert (lane_tmp / "keep.txt").is_file()


@pytest.mark.parametrize("kind", ["symlink", "directory"])
def test_begin_validates_the_lane_marker_before_pruning(tmp_path, capsys, kind):
    """A non-regular marker in an existing target round is refused BEFORE any
    pruning: the older retained round and its contents survive the exit-2."""
    root = make_root(tmp_path)
    retained = make_round(root, "r00", mtime=1_000, files=("keep.txt",))
    target = make_round(root, "r01", mtime=2_000)
    marker = target / (review_scratch.LANE_MARKER_PREFIX + "cold")
    if kind == "symlink":
        foreign = tmp_path / "foreign-marker"
        foreign.write_text("x", encoding="utf-8")
        marker.symlink_to(foreign)
    else:
        marker.mkdir()
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        "cold",
        "--keep",
        "1",
        "--min-free-gb",
        "0",
    )
    assert rc == 2
    assert "lane marker must be a regular file" in err
    assert out == ""
    assert (retained / "keep.txt").is_file()
    if kind == "symlink":
        assert marker.is_symlink()
    else:
        assert marker.is_dir()


def test_create_failure_after_pruning_names_the_pruned_round(
    tmp_path, capsys, monkeypatch
):
    """A creation failure after the prune still names the round it removed."""
    root = make_root(tmp_path)
    old = make_round(root, "r00", mtime=1_000, files=("keep.txt",))
    make_round(root, "r01", mtime=2_000)
    real_ensure = review_scratch.ensure_private_child

    def failing_ensure(parent_fd, name, display_path):
        if display_path.endswith(os.path.join("cold", "tmp")):
            raise OSError(errno.EIO, "I/O error", display_path)
        return real_ensure(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", failing_ensure)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r01",
        "--lane",
        "cold",
        "--keep",
        "1",
        "--min-free-gb",
        "0",
    )
    assert rc == 1
    assert out == ""
    assert "; pruned=r00" in err
    assert not old.exists()


def test_lane_tmp_walk_oserror_is_a_warning_not_a_failure(
    tmp_path, capsys, monkeypatch
):
    """Warning parity with the round tmp clear: an EMFILE in a retained
    registered lane's tmp walk is reported and skipped, not an exit-4 failure."""
    root = make_root(tmp_path)
    previous = make_round(root, "r00", mtime=3_000)
    register_lane(previous, "cold")
    lane_tmp = previous / "cold" / "tmp"
    lane_tmp.mkdir(parents=True)
    (lane_tmp / "keep.txt").write_text("keep", encoding="utf-8")
    make_round(root, "r01", mtime=2_000)
    lane_tmp_ino = os.stat(lane_tmp).st_ino
    real_scandir = os.scandir

    def failing_scandir(target):
        try:
            st = os.fstat(target)
        except (TypeError, OSError):
            return real_scandir(target)
        if st.st_ino == lane_tmp_ino:
            raise OSError(errno.EMFILE, "Too many open files", target)
        return real_scandir(target)

    monkeypatch.setattr(review_scratch.os, "scandir", failing_scandir)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r02",
        "--keep",
        "2",
        "--min-free-gb",
        "0",
    )
    assert rc == 0
    assert json.loads(out)["round_dir"] == str(root / "r02")
    assert f"cannot inspect {_q(lane_tmp)}" in err
    assert err.count(f"cannot inspect {_q(lane_tmp)}") == 1
    assert "failed=" not in err
    assert "Traceback" not in err
    assert (lane_tmp / "keep.txt").is_file()


def test_unsafe_report_names_a_stat_failure_not_ownership(
    tmp_path, capsys, monkeypatch
):
    root = make_root(tmp_path)
    make_round(root, "r0")
    real_stat = os.stat

    def fake_stat(path, *args, **kwargs):
        if kwargs.get("follow_symlinks") is False and _names_in(path, kwargs.get("dir_fd"), root / "r0"):
            raise OSError(5, "I/O error", path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "stat", fake_stat)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0
    assert f"skipped {_q(root / 'r0')}: unsafe or unreadable" in err
    assert "not owned by the current user" not in err
    assert (root / "r0").is_dir()


def test_create_failure_reports_pruned_and_failed_leftovers(
    tmp_path, capsys, monkeypatch
):
    """A creation failure after the retention prune carries both halves: the
    label it pruned and the leftover whose deletion failed and survived."""
    root = make_root(tmp_path)
    failed_round = make_round(root, "r00", mtime=1_000, files=("keep.txt",))
    pruned_round = make_round(root, "r01", mtime=2_000)
    real_ensure = review_scratch.ensure_private_child
    real_rmdir = os.rmdir

    def failing_ensure(parent_fd, name, display_path):
        if display_path.endswith(os.path.join("cold", "tmp")):
            raise OSError(errno.EIO, "I/O error", display_path)
        return real_ensure(parent_fd, name, display_path)

    def failing_rmdir(path, *args, **kwargs):
        if path == "r00" and kwargs.get("dir_fd") is not None:
            raise OSError(13, "Permission denied", path)
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "ensure_private_child", failing_ensure)
    monkeypatch.setattr(os, "rmdir", failing_rmdir)
    rc, out, err = run(
        capsys,
        "begin",
        "--root",
        str(root),
        "--label",
        "r02",
        "--lane",
        "cold",
        "--keep",
        "1",
        "--min-free-gb",
        "0",
    )
    assert rc == 1
    assert out == ""
    assert "; pruned=r01" in err
    assert f"; failed={_q(failed_round)}" in err
    assert failed_round.is_dir()
    assert not pruned_round.exists()
    assert not (root / "r02").exists()


@pytest.mark.parametrize("mask", [0o277, 0])
def test_missing_intermediates_are_private_under_any_umask(tmp_path, capsys, mask):
    """mkdir's mode is umask-masked; every created component is fchmodded
    through its descriptor, so 0o277 and 0 both leave 0o700 dirs."""
    root = tmp_path / "a" / "b" / "pact-review-test"
    old_mask = os.umask(mask)
    try:
        rc, _out, err = run(
            capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
        )
    finally:
        os.umask(old_mask)
    assert rc == 0, err
    for path in (
        tmp_path / "a",
        tmp_path / "a" / "b",
        root,
        root / "r01",
        root / "r01" / "tmp",
    ):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o700


def test_swapped_intermediate_symlink_is_refused_not_followed(
    tmp_path, capsys, monkeypatch
):
    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o700)
    swapped = tmp_path / "a"
    root = swapped / "b" / "pact-review-test"
    real_mkdir = os.mkdir

    def swapping_mkdir(path, mode=0o777, *args, **kwargs):
        result = real_mkdir(path, mode, *args, **kwargs)
        if os.fspath(path) == str(swapped):
            os.rmdir(path)
            os.symlink(foreign, path)
        return result

    monkeypatch.setattr(review_scratch.os, "mkdir", swapping_mkdir)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 2
    assert "scratch path must be a plain directory" in err
    assert out == ""
    assert swapped.is_symlink()
    assert list(foreign.iterdir()) == []


def test_exit3_manual_sweep_quotes_the_parent_path(tmp_path, capsys, monkeypatch):
    """The suggested sweep command shell-quotes a user-controlled parent, so a
    space cannot break the command; the raw path stays unexecutable prose."""
    parent = tmp_path / "with space"
    parent.mkdir(mode=0o700)
    root = parent / "pact-review-0a1b2c3d"  # an 8-hex tag: only then does the hint print the sweep command
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=5 * 1024 ** 3),
    )
    # The command is printed only when the sweep left a root: here its budget runs out.
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    calls = iter([0.0])
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: next(calls, 1e9))
    make_session_root(parent, "22222222", age_hours=200)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "15"
    )
    assert rc == 3
    assert out == ""
    assert f"--parent '{parent}'" in err
    assert f"--parent {parent} " not in err


# ---------------------------------------------------------------------------
# The override as the deciding value, mode repair, the pinned root against a
# retargeted --root component, the label bound, a swapped lane, the kept=
# count, and the stale-failure report.
# ---------------------------------------------------------------------------


def test_free_space_override_is_the_deciding_value(tmp_path, capsys, monkeypatch):
    """25 GiB free must fail a 30 GiB threshold and pass a 20 GiB one.

    Both values differ from the 15 GiB default, so a regression that validates
    --min-free-gb but keeps the default for the decision reds here; every arm
    that uses the default (or a value that agrees with it on this runner)
    stays green."""
    root = make_root(tmp_path)
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=25 * 1024 ** 3),
    )
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "30"
    )
    assert rc == 3
    assert out == ""
    assert not (root / "r01").exists()
    assert "threshold 30 GiB" in err

    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "20"
    )
    assert rc == 0, err
    payload = json.loads(out)
    assert payload["round_dir"] == str(root / "r01")
    assert (root / "r01" / "tmp").is_dir()


def test_free_space_override_from_the_environment_is_the_deciding_value(
    tmp_path, capsys, monkeypatch
):
    root = make_root(tmp_path)
    monkeypatch.setenv("PACT_REVIEW_MIN_FREE_GB", "30")
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=25 * 1024 ** 3),
    )
    rc, out, err = run(capsys, "begin", "--root", str(root), "--label", "r01")
    assert rc == 3
    assert out == ""
    assert not (root / "r01").exists()
    assert "threshold 30 GiB" in err


def test_session_marker_is_created_with_mode_0600(tmp_path, capsys):
    root = make_root(tmp_path)
    rc, _out, _err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    marker = root / review_scratch.SESSION_MARKER
    assert marker.is_file()
    assert stat.S_IMODE(os.stat(marker).st_mode) == 0o600


@pytest.mark.parametrize("made", ["lane-marker", "sweep-record"])
def test_the_files_the_tool_writes_are_0600_under_a_permissive_umask(tmp_path, capsys, monkeypatch, made):
    """Under umask 0, a lane begin's lane marker and the sweep record file are
    created 0o600, as the session marker is: their modes never come from the umask."""
    if made == "lane-marker":
        root = make_root(tmp_path)
        argv = ["begin", "--root", str(root), "--label", "r01", "--lane", "cold", "--min-free-gb", "0"]
        path = root / "r01" / (review_scratch.LANE_MARKER_PREFIX + "cold")
    else:
        parent, own, _stale, _walked = _cache_fixture(tmp_path, monkeypatch)
        argv = ["sweep", "--session", OWN, "--parent", str(parent)]
        path = own / review_scratch.SWEEP_CACHE
    old = os.umask(0)
    try:
        rc, _out, err = run(capsys, *argv)
    finally:
        os.umask(old)
    assert rc == 0, err
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600, oct(os.lstat(path).st_mode)


@needs_non_root
@pytest.mark.parametrize("mode", [0o000, 0o100])
def test_non_readable_target_tmp_is_repaired(tmp_path, capsys, mode):
    """A target tmp we own but cannot read is repaired, not refused: the
    create-phase fchmod recovers the open by chmodding through the parent."""
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    tmp_dir = round_dir / "tmp"
    tmp_dir.mkdir()
    os.chmod(tmp_dir, mode)
    try:
        rc, out, err = run(
            capsys, "begin", "--root", str(root), "--label", "r01",
            "--min-free-gb", "0",
        )
    finally:
        if tmp_dir.exists():
            os.chmod(tmp_dir, 0o700)
    assert rc == 0, err
    assert json.loads(out)["round_dir"] == str(round_dir)
    assert stat.S_IMODE(os.stat(tmp_dir).st_mode) == 0o700


@needs_non_root
def test_non_readable_target_round_is_repaired(tmp_path, capsys):
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    os.chmod(round_dir, 0o300)
    try:
        rc, out, err = run(
            capsys, "begin", "--root", str(root), "--label", "r01",
            "--min-free-gb", "0",
        )
    finally:
        if round_dir.exists():
            os.chmod(round_dir, 0o700)
    assert rc == 0, err
    assert json.loads(out)["round_dir"] == str(round_dir)
    assert stat.S_IMODE(os.stat(round_dir).st_mode) == 0o700


@pytest.mark.parametrize("command", ["begin", "end"])
def test_label_over_the_name_max_bound_is_refused_before_any_prune(
    tmp_path, capsys, command
):
    """A label matching r<digits> but longer than NAME_MAX is a clean refusal;
    the validation runs before any pruning or deletion."""
    root = make_root(tmp_path)
    retained = make_round(root, "r0", files=("keep.txt",))
    label = "r" + "1" * 255  # 256 bytes: r<digits>, over the 255-byte bound
    assert len(os.fsencode(label)) == 256
    argv = ["--root", str(root), "--label", label]
    if command == "begin":
        argv.extend(["--min-free-gb", "0"])
    rc, out, err = run(capsys, command, *argv)
    assert rc == review_scratch.USAGE, err
    assert err.startswith("review-scratch: error: label must be at most 255 bytes: "), err
    assert out == ""
    assert (retained / "keep.txt").is_file()


def test_registered_lane_swapped_for_a_symlink_is_skipped(tmp_path, capsys):
    """A registered lane directory replaced by a symlink is warned about and
    not followed; the victim's tmp survives."""
    root = make_root(tmp_path)
    previous = make_round(root, "r0", mtime=3_000)
    register_lane(previous, "cold")
    victim = tmp_path / "victim-lane"
    (victim / "tmp").mkdir(parents=True)
    (victim / "tmp" / "keep.txt").write_text("keep", encoding="utf-8")
    (previous / "cold").symlink_to(victim, target_is_directory=True)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r1", "--keep", "2",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert f"skipped {_q(previous / 'cold')}: symlink" in err
    assert (previous / "cold").is_symlink()
    assert (victim / "tmp" / "keep.txt").is_file()


def test_begin_kept_count_excludes_unsafe_skipped_rounds(tmp_path, capsys):
    """kept= is the cap's survivors plus the target round, not every rNN
    directory present; an unsafe skipped round is not counted as kept."""
    root = make_root(tmp_path)
    survivor = make_round(root, "r02", mtime=1_000)
    unsafe = make_round(root, "r03", mtime=2_000, files=("keep.txt",))
    os.chmod(unsafe, 0o770)
    os.chmod(root, 0o755)  # not private, so begin's strict check applies
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r04", "--keep", "2",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert "kept=2" in err
    assert f"skipped {_q(unsafe)}" in err
    assert survivor.is_dir()
    assert (unsafe / "keep.txt").is_file()
    assert (root / "r04").is_dir()


def _record_tmp_clear_failure(monkeypatch, target_round, ghost):
    """Record a tmp-clear failure for ghost without touching the tree."""
    real_clear = review_scratch._clear_tmp_once

    def recording_clear(round_path, failures, warnings, parent_fd, name, seen):
        if os.fspath(round_path) == os.fspath(target_round):
            failures.append((ghost, "PermissionError: simulated"))
            return
        return real_clear(round_path, failures, warnings, parent_fd, name, seen=seen)

    monkeypatch.setattr(review_scratch, "_clear_tmp_once", recording_clear)


def test_stale_tmp_clear_failure_is_not_reported_after_the_extra_prune(
    tmp_path, capsys, monkeypatch
):
    """A recorded failure whose round the same invocation's extra prune removed
    is not a leftover: begin exits 0 and names neither failed= nor the path."""
    root = make_root(tmp_path)
    r01 = make_round(root, "r01", mtime=1_000, files=("tmp/ghost.txt",))
    make_round(root, "r02", mtime=2_000)
    ghost = os.path.join(str(r01), "tmp", "ghost.txt")
    _record_tmp_clear_failure(monkeypatch, r01, ghost)
    frees = iter([0, 10 ** 15])
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=next(frees)),
    )
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r02", "--keep", "2",
        "--min-free-gb", "100",
    )
    assert rc == 0, err
    assert not r01.exists()
    assert "failed=" not in err
    assert "ghost.txt" not in err


def test_surviving_tmp_clear_failure_is_still_reported(
    tmp_path, capsys, monkeypatch
):
    """The stale-failure filter must not suppress a genuine leftover: with no
    extra prune, the same recorded failure yields exit 4 and names the path."""
    root = make_root(tmp_path)
    r01 = make_round(root, "r01", mtime=1_000, files=("tmp/ghost.txt",))
    make_round(root, "r02", mtime=2_000)
    ghost = os.path.join(str(r01), "tmp", "ghost.txt")
    _record_tmp_clear_failure(monkeypatch, r01, ghost)
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=20 * 1024 ** 3),
    )
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r02", "--keep", "2",
        "--min-free-gb", "0",
    )
    assert rc == 4
    assert f"; failed={_q(ghost)}:" in err
    assert r01.is_dir()
    assert (r01 / "tmp" / "ghost.txt").is_file()


def _retarget_fixture(tmp_path):
    """A real root behind a symlinked parent, and a victim root with a
    different session marker, both named pact-review-seam."""
    session = "seam"
    real_parent = tmp_path / "realp"
    victim_parent = tmp_path / "victimp"
    real_parent.mkdir()
    victim_parent.mkdir()
    real_root = real_parent / f"pact-review-{session}"
    victim_root = victim_parent / f"pact-review-{session}"
    for path in (real_root, victim_root):
        path.mkdir(mode=0o700)
    (real_root / review_scratch.SESSION_MARKER).write_text(
        session + "\n", encoding="utf-8"
    )
    (victim_root / review_scratch.SESSION_MARKER).write_text(
        "othertag\n", encoding="utf-8"
    )
    real_r01 = real_root / "r01"
    (real_r01 / "tmp").mkdir(parents=True)
    (real_r01 / "tmp" / "real.txt").write_text("real", encoding="utf-8")
    (real_root / "r02").mkdir()
    victim_r01 = victim_root / "r01"
    (victim_r01 / "tmp").mkdir(parents=True)
    (victim_r01 / "tmp" / "keep.txt").write_text("keep", encoding="utf-8")
    # mkdir's mode is umask-masked; a group-writable umask would otherwise
    # make the safety check refuse the fixture round rather than test the pin.
    for path in (
        real_r01,
        real_r01 / "tmp",
        real_root / "r02",
        victim_r01,
        victim_r01 / "tmp",
    ):
        os.chmod(path, 0o700)
    link = tmp_path / "link"
    link.symlink_to(real_parent, target_is_directory=True)
    return session, real_root, victim_root, link


def _retarget_after_the_round_check(tmp_path, link, victim_parent, monkeypatch):
    """Retarget the --root's parent link right after the round safety check,
    the seam the fix pins: every later step must still use the real root."""
    real_check = review_scratch.check_dir_safety

    def retargeting_check(path, role, **kwargs):
        real_check(path, role, **kwargs)
        if role == "round":
            fresh = tmp_path / "link.new"
            fresh.symlink_to(victim_parent, target_is_directory=True)
            os.replace(fresh, link)

    monkeypatch.setattr(review_scratch, "check_dir_safety", retargeting_check)


def test_end_pins_the_root_against_a_retargeted_parent(
    tmp_path, capsys, monkeypatch
):
    session, real_root, victim_root, link = _retarget_fixture(tmp_path)
    _retarget_after_the_round_check(
        tmp_path, link, victim_root.parent, monkeypatch
    )
    rc, out, err = run(
        capsys, "end", "--root", str(link / f"pact-review-{session}"),
        "--session", session, "--label", "r01",
    )
    assert rc == 0, err
    assert out == ""
    assert not (real_root / "r01").exists()
    assert (victim_root / "r01" / "tmp" / "keep.txt").is_file()


def test_begin_pins_the_root_against_a_retargeted_parent(
    tmp_path, capsys, monkeypatch
):
    session, real_root, victim_root, link = _retarget_fixture(tmp_path)
    _retarget_after_the_round_check(
        tmp_path, link, victim_root.parent, monkeypatch
    )
    rc, out, err = run(
        capsys, "begin", "--root", str(link / f"pact-review-{session}"),
        "--session", session, "--label", "r02", "--keep", "1",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    payload = json.loads(out)
    assert payload["root"] == os.path.realpath(str(real_root))
    assert "kept=1" in err
    assert "pruned=1" in err
    assert not (real_root / "r01").exists()
    assert (real_root / "r02").is_dir()
    assert (victim_root / "r01" / "tmp" / "keep.txt").is_file()


# ---------------------------------------------------------------------------
# The low-free-space extra prune runs on the one held root fd, never on a
# second post-prune root open.
# ---------------------------------------------------------------------------


def _count_root_opens(monkeypatch, root, allow=2):
    """Make a third root-path open fail with EMFILE, the second-open variant."""
    real_open = os.open
    counter = {"root": 0}

    def counting_open(path, flags, *args, **kwargs):
        if kwargs.get("dir_fd") is None and isinstance(
            path, (str, bytes, os.PathLike)
        ):
            if os.fspath(path) == str(root):
                counter["root"] += 1
                if counter["root"] > allow:
                    raise OSError(errno.EMFILE, "Too many open files", path)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "open", counting_open)
    return counter


def test_begin_extra_prune_uses_only_the_held_root_fd(
    tmp_path, capsys, monkeypatch
):
    """The extra prune must act on the held root fd: a third root-path open is
    EMFILE here. In the second-open variant the extra prune opened a second
    root descriptor, so this arm exits 2 instead of creating the round."""
    root = make_root(tmp_path)
    r01 = make_round(root, "r01", mtime=1_000, files=("tmp/old.txt",))
    counter = _count_root_opens(monkeypatch, root)
    frees = iter([0, 10 ** 15])
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=next(frees)),
    )
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r02", "--keep", "2",
        "--min-free-gb", "100",
    )
    assert rc == 0, err
    assert counter["root"] == 1
    payload = json.loads(out)
    assert payload["round_dir"] == str(root / "r02")
    assert not r01.exists()
    assert (root / "r02" / "tmp").is_dir()


def test_begin_exit3_after_the_extra_prune_uses_only_the_held_root_fd(
    tmp_path, capsys, monkeypatch
):
    """The exit-3 refusal after the extra prune must not need a second root
    open: with a third open raising EMFILE, a finite 100000 GiB threshold still
    exits 3 naming pruned=r01 (the second-open variant exits 2 on the
    EMFILE)."""
    root = make_root(tmp_path)
    r01 = make_round(root, "r01", mtime=1_000, files=("tmp/old.txt",))
    counter = _count_root_opens(monkeypatch, root)
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=25 * 1024 ** 3),
    )
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r02", "--keep", "2",
        "--min-free-gb", "100000",
    )
    assert rc == 3
    assert out == ""
    assert counter["root"] == 1
    assert "pruned=r01" in err
    assert not r01.exists()
    assert not (root / "r02").exists()


def test_begin_extra_prune_reuses_the_doomed_round_descriptor(
    tmp_path, capsys, monkeypatch
):
    """The doomed-round removal and the extra-pruned survivor removal must use
    the same descriptor, still open at the second call.

    A bare fd-number comparison is not enough: a closed descriptor's number is
    recycled by the next open, so the close-then-reopen sequence in the
    second-open variant would show the same integer. The close log proves the
    first fd was never closed between the two removals."""
    root = make_root(tmp_path)
    r00 = make_round(root, "r00", mtime=1_000)
    r01 = make_round(root, "r01", mtime=2_000)
    events = []
    seen = []
    real_remove_at = review_scratch.safe_remove_at
    real_close = os.close

    def recording_remove_at(parent_fd, name, display_path, warnings):
        seen.append((parent_fd, name, len(events)))
        return real_remove_at(parent_fd, name, display_path, warnings)

    def recording_close(fd):
        events.append(("close", fd))
        return real_close(fd)

    monkeypatch.setattr(review_scratch, "safe_remove_at", recording_remove_at)
    monkeypatch.setattr(review_scratch.os, "close", recording_close)
    frees = iter([0, 10 ** 15])
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=next(frees)),
    )
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r02", "--keep", "2",
        "--min-free-gb", "100",
    )
    assert rc == 0, err
    assert [name for _, name, _ in seen] == ["r00", "r01"]
    first_fd = seen[0][0]
    assert len({fd for fd, _, _ in seen}) == 1, (
        f"the extra prune used a different descriptor: {seen}"
    )
    closed_between = [
        fd
        for kind, fd in events[seen[0][2]:seen[1][2]]
        if kind == "close" and fd == first_fd
    ]
    assert not closed_between, (
        f"the doomed-round descriptor was closed before the extra prune, so "
        f"the second removal reused a recycled fd number: {seen}, events={events}"
    )
    assert json.loads(out)["round_dir"] == str(root / "r02")
    assert not r00.exists()
    assert not r01.exists()
    assert (root / "r02").is_dir()


# ---------------------------------------------------------------------------
# The lane-marker create failure's exit band and prune's delete-failure exit
# path.
# ---------------------------------------------------------------------------


def test_lane_marker_create_failure_is_a_usage_error(tmp_path, capsys, monkeypatch):
    """An environmental lane-marker create failure (EDQUOT) is exit 1, not the
    exit-2 safety-refusal band, and the round this invocation created is
    removed."""
    root = make_root(tmp_path)
    real_open = os.open

    def failing_open(path, flags, *args, **kwargs):
        if isinstance(path, (str, bytes, os.PathLike)) and os.fsdecode(
            os.path.basename(os.fspath(path))
        ).startswith(review_scratch.LANE_MARKER_PREFIX):
            raise OSError(errno.EDQUOT, "Disk quota exceeded", path)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "open", failing_open)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--lane", "cold",
        "--min-free-gb", "0",
    )
    assert rc == 1
    assert out == ""
    assert "review-scratch: error:" in err
    assert "cannot create scratch directory" in err
    assert review_scratch.LANE_MARKER_PREFIX + "cold" in err
    assert not (root / "r01").exists()
    assert root.is_dir()


def test_prune_delete_failure_exits_4_and_names_the_leftover(
    tmp_path, capsys, monkeypatch
):
    """A failed prune removal is exit 4 with the leftover path named, and the
    round is not reported as pruned."""
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01", files=("x.txt",))
    real_rmdir = os.rmdir

    def failing_rmdir(path, *args, **kwargs):
        if path == round_dir.name and kwargs.get("dir_fd") is not None:
            raise OSError(13, "Permission denied", path)
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "rmdir", failing_rmdir)
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 4
    assert out == ""
    assert f"failed={_q(round_dir)}" in err
    assert "pruned=-" in err
    assert round_dir.is_dir()


# ---------------------------------------------------------------------------
# The creation and 0o700 repair of a round's children stay descriptor-relative:
# a swapped lane name cannot redirect the repair into another tree.
# ---------------------------------------------------------------------------


@needs_non_root
def test_lane_tmp_repair_never_opens_the_lane_parent_by_path(
    tmp_path, capsys, monkeypatch
):
    """A swapped lane name must not redirect the lane-tmp 0o700 repair.

    The lane tmp is mode 000, so creation must repair it through the lane
    descriptor. A recovery that re-opens the lane directory by full path can be
    retargeted to a victim tree before the chmod; this fake swaps `cold` to the
    victim exactly on that path-based parent open (the lane-dir ensure open
    carries O_NOFOLLOW and is not the recovery's parent open). With the
    descriptor-relative repair the trigger never fires: the real lane tmp
    becomes 0o700 and the victim's 0o000 tmp is untouched."""
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    lane_dir = round_dir / "cold"
    lane_dir.mkdir(mode=0o700)
    lane_tmp = lane_dir / "tmp"
    lane_tmp.mkdir()
    os.chmod(lane_tmp, 0o000)
    victim = tmp_path / "victim"
    victim_tmp = victim / "tmp"
    victim_tmp.mkdir(parents=True)
    (victim_tmp / "keep.txt").write_text("keep", encoding="utf-8")
    os.chmod(victim_tmp, 0o000)

    real_open = review_scratch.os.open
    lane_path = str(lane_dir)
    fired = {"n": 0}

    def swapping_open(path, flags, *args, **kwargs):
        if (
            kwargs.get("dir_fd") is None
            and isinstance(path, (str, bytes, os.PathLike))
            and os.fspath(path) == lane_path
            and not (flags & os.O_NOFOLLOW)
        ):
            fired["n"] += 1
            if not (round_dir / "cold.real").exists():
                os.rename(lane_dir, round_dir / "cold.real")
                os.symlink(victim, lane_dir, target_is_directory=True)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "open", swapping_open)
    try:
        rc, out, err = run(
            capsys, "begin", "--root", str(root), "--label", "r01",
            "--lane", "cold", "--min-free-gb", "0",
        )
        victim_mode = stat.S_IMODE(os.stat(victim_tmp).st_mode)
        lane_mode = (
            stat.S_IMODE(os.stat(lane_tmp).st_mode)
            if lane_tmp.exists()
            else None
        )
    finally:
        os.chmod(victim_tmp, 0o700)
        if lane_tmp.exists():
            os.chmod(lane_tmp, 0o700)
        moved_tmp = round_dir / "cold.real" / "tmp"
        if moved_tmp.exists():
            os.chmod(moved_tmp, 0o700)
    assert rc == 0, err
    assert fired["n"] == 0, (
        "the repair opened the lane parent by path; a swapped name would "
        "redirect the chmod"
    )
    assert lane_mode == 0o700
    assert victim_mode == 0o000
    assert (victim_tmp / "keep.txt").is_file()
    assert json.loads(out)["lane_tmp"] == str(lane_tmp)


def test_begin_creates_children_without_full_path_opens(
    tmp_path, capsys, monkeypatch
):
    """With a lane, every child directory is created through a parent fd: the
    only full-path opens are the root itself and the session marker."""
    root = make_root(tmp_path)
    opened = []
    real_open = review_scratch.os.open

    def recording_open(path, flags, *args, **kwargs):
        if kwargs.get("dir_fd") is None and isinstance(
            path, (str, bytes, os.PathLike)
        ):
            opened.append(os.fspath(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "open", recording_open)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--lane",
        "cold", "--min-free-gb", "0",
    )
    assert rc == 0, err
    child_paths = {
        str(root / "r01"),
        str(root / "r01" / "tmp"),
        str(root / "r01" / "cold"),
        str(root / "r01" / "cold" / "tmp"),
    }
    full_path_children = set(opened) & child_paths
    assert not full_path_children, (
        f"a child directory was opened by full path: {sorted(full_path_children)}"
    )
    assert str(root) in opened, (
        "the root's own path open is expected (ensure_private_root)"
    )


# ---------------------------------------------------------------------------
# The repair opens the explicit name, and the creation-failure cleanup removes
# only through the descriptors it holds.
# ---------------------------------------------------------------------------


@needs_non_root
def test_fchmod_private_dir_opens_the_explicit_name(tmp_path):
    """`name` is the entry opened under the parent fd, not a re-derived
    basename: a caller that created `real` while displaying `other` repairs
    `real`, and `other` is never touched."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    real = parent / "real"
    real.mkdir(mode=0o700)
    os.chmod(real, 0o000)
    pfd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = None
    try:
        fd = review_scratch._fchmod_private_dir(
            str(parent / "other"), parent_fd=pfd, name="real"
        )
        assert isinstance(fd, int)
        assert stat.S_IMODE(os.stat(real).st_mode) == 0o700
        assert not (parent / "other").exists()
    finally:
        if fd is not None:
            os.close(fd)
        os.close(pfd)
        os.chmod(real, 0o700)


def _retarget_cleanup_fixture(tmp_path, preexisting):
    """A real root whose parent is retargeted mid-cleanup, plus a victim tree."""
    tag = "test6"
    real_parent = tmp_path / "real"
    victim_parent = tmp_path / "victim"
    real_parent.mkdir()
    victim_parent.mkdir()
    real_root = real_parent / f"pact-review-{tag}"
    victim_root = victim_parent / f"pact-review-{tag}"
    real_root.mkdir(mode=0o700)
    victim_root.mkdir(mode=0o700)
    (real_root / review_scratch.SESSION_MARKER).write_text(
        tag + "\n", encoding="utf-8"
    )
    (victim_root / review_scratch.SESSION_MARKER).write_text(
        "othertag\n", encoding="utf-8"
    )
    label = "r01"
    if preexisting:
        (real_root / label).mkdir(mode=0o700)
    victim_label = victim_root / label
    victim_label.mkdir(mode=0o700)
    (victim_label / "keep.txt").write_text("keep", encoding="utf-8")
    if preexisting:
        (victim_label / "tmp").mkdir()
        (victim_label / "tmp" / "keep.txt").write_text("keep", encoding="utf-8")
    return tag, real_parent, victim_parent, real_root, victim_root, label


def _install_cleanup_retarget(monkeypatch, real_parent, victim_parent, label):
    """On the lane-tmp creation call, move the real parent aside and point the
    original path at the victim, then fail the creation."""
    real_ensure = review_scratch.ensure_private_child
    lane_tmp_suffix = os.path.join(label, "cold", "tmp")

    def retargeting_ensure(parent_fd, name, display_path):
        if display_path.endswith(lane_tmp_suffix):
            held = real_parent.parent / (real_parent.name + ".hold")
            os.rename(real_parent, held)
            os.symlink(victim_parent, real_parent, target_is_directory=True)
            raise OSError(errno.EIO, "I/O error", display_path)
        return real_ensure(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", retargeting_ensure)


def test_cleanup_after_lane_tmp_failure_removes_only_the_real_round(
    tmp_path, capsys, monkeypatch
):
    """The created round is removed through the held root fd: retargeting the
    root's parent at the failure must not redirect the cleanup into the
    victim tree."""
    tag, real_parent, victim_parent, real_root, victim_root, label = (
        _retarget_cleanup_fixture(tmp_path, preexisting=False)
    )
    _install_cleanup_retarget(monkeypatch, real_parent, victim_parent, label)
    rc, out, err = run(
        capsys, "begin", "--root", str(real_root), "--session", tag,
        "--label", label, "--lane", "cold", "--min-free-gb", "0",
    )
    assert rc == 1
    assert out == ""
    assert str(real_root / label / "cold" / "tmp") in err
    assert (victim_root / label / "keep.txt").is_file()
    held_root = (
        real_parent.parent / (real_parent.name + ".hold") / f"pact-review-{tag}"
    )
    assert not (held_root / label).exists()


def test_cleanup_after_lane_tmp_failure_preserves_the_real_round(
    tmp_path, capsys, monkeypatch
):
    """A preexisting round survives the cleanup; only the components this
    invocation created are removed, through the held round fd."""
    tag, real_parent, victim_parent, real_root, victim_root, label = (
        _retarget_cleanup_fixture(tmp_path, preexisting=True)
    )
    _install_cleanup_retarget(monkeypatch, real_parent, victim_parent, label)
    rc, out, err = run(
        capsys, "begin", "--root", str(real_root), "--session", tag,
        "--label", label, "--lane", "cold", "--min-free-gb", "0",
    )
    assert rc == 1
    assert out == ""
    assert str(real_root / label / "cold" / "tmp") in err
    assert (victim_root / label / "keep.txt").is_file()
    assert (victim_root / label / "tmp" / "keep.txt").is_file()
    held_root = (
        real_parent.parent / (real_parent.name + ".hold") / f"pact-review-{tag}"
    )
    assert (held_root / label).is_dir()
    assert not (held_root / label / "tmp").exists()
    assert not (held_root / label / "cold").exists()


# ---------------------------------------------------------------------------
# The create-failure rollback closes each child directory's descriptor before
# removing that directory: an open vnode makes rmdir fail on Darwin (EBUSY).
# ---------------------------------------------------------------------------


def _install_fd_ordering_probe(monkeypatch):
    """Record every created child's (path, fd, dev, ino) and fail the arm if a
    directory being removed is still open to its own recorded inode. Returns
    (ordering_failures, removals), removals being every path the rollback
    passed to rmdir_at, so a test proves the patched seam was called.

    fstat on the recorded fd is fd-number-reuse-safe: EBADF, or a different
    (st_dev, st_ino), means that directory is no longer open. Only the exact
    removed display path is compared, so an open PARENT fd is legitimate."""
    recorded = []
    ordering_failures = []
    removals = []
    real_ensure = review_scratch.ensure_private_child
    real_remove = review_scratch.rmdir_at

    def recording_ensure(parent_fd, name, display_path):
        if str(display_path).endswith(os.path.join("cold", "tmp")):
            raise OSError(errno.EIO, "I/O error", display_path)
        fd, created = real_ensure(parent_fd, name, display_path)
        st = os.fstat(fd)
        recorded.append((str(display_path), fd, st.st_dev, st.st_ino))
        return fd, created

    def checking_remove(parent_fd, name, display_path):
        removed = str(display_path)
        removals.append(removed)
        for rec_path, rec_fd, rec_dev, rec_ino in recorded:
            if rec_path != removed:
                continue
            try:
                st = os.fstat(rec_fd)
            except OSError as exc:
                if exc.errno == errno.EBADF:
                    continue  # the directory's own descriptor is closed
                raise
            if (st.st_dev, st.st_ino) == (rec_dev, rec_ino):
                ordering_failures.append((removed, rec_fd))
        return real_remove(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", recording_ensure)
    monkeypatch.setattr(review_scratch, "rmdir_at", checking_remove)
    return ordering_failures, removals


def test_rollback_closes_created_round_fds_before_removal(
    tmp_path, capsys, monkeypatch
):
    """A created round is removed only after its own descriptor (and its
    children's) are closed; zero ordering failures on the fixed code."""
    root = make_root(tmp_path)
    ordering_failures, removals = _install_fd_ordering_probe(monkeypatch)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r02", "--lane",
        "cold", "--min-free-gb", "0",
    )
    assert rc == 1
    assert out == ""
    assert removals == [str(root / "r02" / "cold"), str(root / "r02" / "tmp"), str(root / "r02")], removals
    assert str(root / "r02" / "cold" / "tmp") in err
    assert not (root / "r02").exists()
    assert not (root / "r02" / "tmp").exists()
    assert not (root / "r02" / "cold").exists()
    assert ordering_failures == [], (
        f"a directory was still open to its own inode at removal: "
        f"{ordering_failures}"
    )


def test_rollback_closes_reopened_lane_fd_before_lane_removal(
    tmp_path, capsys, monkeypatch
):
    """A preexisting round survives its rollback; the reopened lane fd is
    closed before the lane removal, so zero ordering failures are observed."""
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    ordering_failures, removals = _install_fd_ordering_probe(monkeypatch)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--lane",
        "cold", "--min-free-gb", "0",
    )
    assert rc == 1
    assert out == ""
    assert removals == [str(round_dir / "cold"), str(round_dir / "tmp")], removals
    assert str(root / "r01" / "cold" / "tmp") in err
    assert round_dir.is_dir()
    assert not (round_dir / "tmp").exists()
    assert not (round_dir / "cold").exists()
    assert ordering_failures == [], (
        f"a directory was still open to its own inode at removal: "
        f"{ordering_failures}"
    )


# ---------------------------------------------------------------------------
# A failure AFTER the lane tmp exists (the lane-marker write) must still close
# the lane-tmp descriptor before the rollback removes that directory.
# ---------------------------------------------------------------------------


def _install_marker_failure_probe(monkeypatch):
    """Record every created child fd, then fail the lane-marker write.

    Returns (recorded, ordering_failures, removals, reopened): rmdir_at records a
    failure when the exact removed display path is still open to its recorded
    inode, or when a descriptor the rollback reopened through open_dir_at is
    still open to the directory being removed; `recorded` supports a post-run
    leak check for the created-round case, `removals` lists every path passed
    to rmdir_at and `reopened` every name open_dir_at reopened, so a test proves
    the patched seams were called."""
    recorded = []
    ordering_failures = []
    removals = []
    reopened = []
    reopened_fds = []
    real_ensure = review_scratch.ensure_private_child
    real_remove = review_scratch.rmdir_at
    real_open_dir_at = review_scratch.open_dir_at

    def recording_open_dir_at(parent_fd, name):
        fd = real_open_dir_at(parent_fd, name)
        st = os.fstat(fd)
        reopened.append(name)
        reopened_fds.append((name, fd, st.st_dev, st.st_ino))
        return fd

    def recording_ensure(parent_fd, name, display_path):
        fd, created = real_ensure(parent_fd, name, display_path)
        st = os.fstat(fd)
        recorded.append((str(display_path), fd, st.st_dev, st.st_ino))
        return fd, created

    def failing_marker(round_dir, lane, parent_fd=None):
        raise OSError(
            errno.EDQUOT,
            "Disk quota exceeded",
            os.path.join(round_dir, review_scratch.LANE_MARKER_PREFIX + lane),
        )

    def checking_remove(parent_fd, name, display_path):
        removed = str(display_path)
        removals.append(removed)
        for rec_path, rec_fd, rec_dev, rec_ino in recorded:
            if rec_path != removed:
                continue
            try:
                st = os.fstat(rec_fd)
            except OSError as exc:
                if exc.errno == errno.EBADF:
                    continue
                raise
            if (st.st_dev, st.st_ino) == (rec_dev, rec_ino):
                ordering_failures.append((removed, rec_fd))
        try:
            target = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            target = None
        for rec_name, rec_fd, rec_dev, rec_ino in reopened_fds:
            if target is None or (rec_dev, rec_ino) != (target.st_dev, target.st_ino):
                continue
            try:
                st = os.fstat(rec_fd)
            except OSError as exc:
                if exc.errno == errno.EBADF:
                    continue
                raise
            if (st.st_dev, st.st_ino) == (rec_dev, rec_ino):
                ordering_failures.append((removed, f"reopened {rec_name}", rec_fd))
        return real_remove(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", recording_ensure)
    monkeypatch.setattr(review_scratch, "write_lane_marker", failing_marker)
    monkeypatch.setattr(review_scratch, "rmdir_at", checking_remove)
    monkeypatch.setattr(review_scratch, "open_dir_at", recording_open_dir_at)
    return recorded, ordering_failures, removals, reopened


def _still_open_recorded(recorded):
    """Recorded fds still open to their recorded inode after the run."""
    still_open = []
    for rec_path, rec_fd, rec_dev, rec_ino in recorded:
        try:
            st = os.fstat(rec_fd)
        except OSError as exc:
            if exc.errno == errno.EBADF:
                continue
            raise
        if (st.st_dev, st.st_ino) == (rec_dev, rec_ino):
            still_open.append((rec_path, rec_fd))
    return still_open


def test_rollback_closes_lane_tmp_fd_before_its_removal(
    tmp_path, capsys, monkeypatch
):
    """A lane-marker failure follows a successful lane-tmp creation, so the
    rollback removes a lane tmp whose descriptor exists. Preexisting round: the
    lane-tmp removal is explicit, and its recorded fd must be closed first."""
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    recorded, ordering_failures, removals, reopened = _install_marker_failure_probe(monkeypatch)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--lane",
        "cold", "--min-free-gb", "0",
    )
    assert rc == 1
    assert out == ""
    assert reopened[-2:] == ["r01", "cold"], reopened  # the rollback reopened the round, then the lane
    assert removals == [str(round_dir / "cold" / "tmp"), str(round_dir / "cold"), str(round_dir / "tmp")], removals
    assert round_dir.is_dir()
    assert not (round_dir / "tmp").exists()
    assert not (round_dir / "cold").exists()
    assert ordering_failures == [], (
        f"the lane-tmp directory was still open to its own inode at removal: "
        f"{ordering_failures}"
    )
    assert _still_open_recorded(recorded) == []


def test_rollback_closes_lane_tmp_fd_before_recursive_round_removal(
    tmp_path, capsys, monkeypatch
):
    """Created round: the rollback removes each directory it made, deepest first,
    so every child fd must already be closed when the round is removed (a leaked
    fd is observable after the run)."""
    root = make_root(tmp_path)
    recorded, ordering_failures, removals, reopened = _install_marker_failure_probe(monkeypatch)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r02", "--lane",
        "cold", "--min-free-gb", "0",
    )
    assert rc == 1
    assert out == ""
    r02 = root / "r02"
    assert removals == [str(r02 / "cold" / "tmp"), str(r02 / "cold"), str(r02 / "tmp"), str(r02)], removals
    assert not (root / "r02").exists()
    assert reopened[-2:] == ["r02", "cold"], reopened  # the rollback reopened the round, then the lane
    assert ordering_failures == []
    assert _still_open_recorded(recorded) == [], (
        "a created child descriptor leaked past the rollback"
    )


def test_rollback_does_not_report_a_lane_tmp_removed_with_its_lane(
    tmp_path, capsys, monkeypatch
):
    """A lane-tmp removal that reports a failure although the lane tmp is gone
    (removed meanwhile), followed by a successful lane removal, leaves no lane
    tmp, so the stale failure must not be reported as failed=."""
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    lane_tmp = round_dir / "cold" / "tmp"
    real_remove = review_scratch.rmdir_at
    calls = []

    def failing_lane_tmp_remove(parent_fd, name, display_path):
        calls.append(str(display_path))
        if str(display_path) == str(lane_tmp):
            assert real_remove(parent_fd, name, display_path) == []
            return [(lane_tmp, "PermissionError: simulated")]
        return real_remove(parent_fd, name, display_path)

    def failing_marker(round_dir_arg, lane, parent_fd=None):
        raise OSError(
            errno.EDQUOT,
            "Disk quota exceeded",
            os.path.join(
                round_dir_arg, review_scratch.LANE_MARKER_PREFIX + lane
            ),
        )

    monkeypatch.setattr(review_scratch, "rmdir_at", failing_lane_tmp_remove)
    monkeypatch.setattr(review_scratch, "write_lane_marker", failing_marker)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--lane",
        "cold", "--min-free-gb", "0",
    )
    assert rc == 1
    assert out == ""
    assert round_dir.is_dir()
    assert not (round_dir / "cold").exists()
    assert not (round_dir / "tmp").exists()
    assert calls == [str(lane_tmp), str(lane_tmp.parent), str(round_dir / "tmp")], calls
    assert f"failed={_q(lane_tmp)}" not in err and f"failed={lane_tmp}" not in err, (
        "the lane tmp is gone, so it is not a leftover"
    )
    assert "failed=" not in err
    assert str(
        round_dir / (review_scratch.LANE_MARKER_PREFIX + "cold")
    ) in err


def test_rollback_keeps_a_genuine_lane_tmp_failure(
    tmp_path, capsys, monkeypatch
):
    """The stale-leftover filter must not suppress a genuine leftover: when the
    lane removal also fails, the lane tmp survives and is reported as failed=."""
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    lane_dir = round_dir / "cold"
    lane_tmp = lane_dir / "tmp"
    real_remove = review_scratch.rmdir_at
    calls = []

    def failing_both(parent_fd, name, display_path):
        calls.append(str(display_path))
        if str(display_path) in (str(lane_tmp), str(lane_dir)):
            return [(display_path, "PermissionError: simulated")]
        return real_remove(parent_fd, name, display_path)

    def failing_marker(round_dir_arg, lane, parent_fd=None):
        raise OSError(
            errno.EDQUOT,
            "Disk quota exceeded",
            os.path.join(
                round_dir_arg, review_scratch.LANE_MARKER_PREFIX + lane
            ),
        )

    monkeypatch.setattr(review_scratch, "rmdir_at", failing_both)
    monkeypatch.setattr(review_scratch, "write_lane_marker", failing_marker)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--lane",
        "cold", "--min-free-gb", "0",
    )
    assert rc == 1
    assert out == ""
    assert calls == [str(lane_tmp), str(lane_dir), str(round_dir / "tmp")], calls
    assert round_dir.is_dir()
    assert lane_tmp.is_dir()
    assert f"failed={_q(lane_tmp)}" in err, (
        "a lane tmp that survived the rollback must still be reported"
    )


def test_rollback_names_a_failure_left_in_a_root_moved_aside_during_it(
    tmp_path, capsys, monkeypatch
):
    """The lane rollback fails and another session's sweep moves the root aside
    before the report: the lane tmp is still in the moved root, so the refusal
    names it in failed= rather than dropping it as gone."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    round_dir = make_round(root, "r01")
    lane_dir = round_dir / "cold"
    lane_tmp = lane_dir / "tmp"
    aside = tmp_path / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-0badc0de"
    real_remove = review_scratch.rmdir_at

    def failing_both_and_move_the_root(parent_fd, name, display_path):
        if str(display_path) in (str(lane_tmp), str(lane_dir)):
            if not aside.exists():
                os.rename(real, aside)
            return [(display_path, "PermissionError: simulated")]
        return real_remove(parent_fd, name, display_path)

    def failing_marker(round_dir_arg, lane, parent_fd=None):
        raise OSError(
            errno.EDQUOT, "Disk quota exceeded",
            os.path.join(round_dir_arg, review_scratch.LANE_MARKER_PREFIX + lane),
        )

    monkeypatch.setattr(review_scratch, "rmdir_at", failing_both_and_move_the_root)
    monkeypatch.setattr(review_scratch, "write_lane_marker", failing_marker)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--lane",
        "cold", "--min-free-gb", "0",
    )
    assert aside.exists(), "the injected move never ran"
    assert rc == 1 and out == "", err
    assert (aside / "r01" / "cold" / "tmp").is_dir()
    assert f"failed={_q(lane_tmp)}" in err, err


@pytest.mark.parametrize("lane", [None, "cold"], ids=["round", "lane"])
@pytest.mark.parametrize("other_begin", [True, False], ids=["other-begin-made-it", "this-begin-made-it"])
def test_a_failed_create_rolls_back_only_what_this_begin_made(tmp_path, capsys, clock, monkeypatch, lane, other_begin):
    """A same-label begin that creates the round and its tmp while this round-start
    begin's sweep runs (or, for a --lane begin, which runs no sweep, the round with
    the lane and its tmp just before this begin's first mkdir) keeps all of it,
    reviewer files included, when this begin's create then fails; what this begin
    made is rolled back."""
    monkeypatch.setattr(
        review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=50 * 1024 ** 3)
    )
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    round_dir = root / "r01"
    made = [round_dir, round_dir / "tmp"] + ([round_dir / lane, round_dir / lane / "tmp"] if lane else [])
    clone = made[-1] / "clone.txt"
    window, failed = [], []
    real_sweep, real_ensure = review_scratch.sweep_parent, review_scratch.ensure_private_child

    def another_begin_creates():
        window.append(None)
        if other_begin:
            for path in made:
                path.mkdir(mode=0o700)
            clone.write_text("a reviewer's clone", encoding="utf-8")

    def sweep_while_another_begin_creates(*args, **kwargs):
        result = real_sweep(*args, **kwargs)
        if lane is None:
            another_begin_creates()
        return result

    def failing_last_create(parent_fd, name, display_path):
        if lane is not None and not window:
            another_begin_creates()
        if str(display_path) == str(made[-1]):
            failed.append(None)
            raise OSError(errno.EIO, "I/O error", display_path)
        return real_ensure(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "sweep_parent", sweep_while_another_begin_creates)
    monkeypatch.setattr(review_scratch, "ensure_private_child", failing_last_create)
    argv = ["begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"]
    rc, out, err = run(capsys, *argv, *(["--lane", lane] if lane else []))
    assert window == [None] and failed == [None], (window, failed, err)  # the window and the failure both ran
    assert rc == review_scratch.USAGE and out == "", err
    assert _q(made[-1]) in err or str(made[-1]) in err, err
    if other_begin:
        assert [path for path in made if not path.is_dir()] == [], err
        assert clone.read_text(encoding="utf-8") == "a reviewer's clone"
        assert "; failed=" not in err, err  # no removal was even tried on what the other begin made
    else:
        assert not round_dir.exists(), sorted(root.iterdir())
        assert root.is_dir()


@pytest.mark.parametrize("written", ["round-tmp", "lane"])
def test_a_failed_begin_keeps_what_another_run_wrote_into_a_directory_it_made(tmp_path, capsys, monkeypatch, written):
    """The rollback removes each directory this begin made only while it is
    empty: another run's file inside one keeps it, and the refusal names it."""
    root = make_root(tmp_path)
    round_dir = root / "r01"
    lane_dir, lane_tmp = round_dir / "cold", round_dir / "cold" / "tmp"
    holder = round_dir / "tmp" if written == "round-tmp" else lane_dir
    clone = holder / "clone.txt"
    real_ensure = review_scratch.ensure_private_child
    failed = []

    def failing_lane_tmp(parent_fd, name, display_path):
        if str(display_path) == str(lane_tmp):
            clone.write_text("a reviewer's clone", encoding="utf-8")
            failed.append(None)
            raise OSError(errno.EIO, "I/O error", display_path)
        return real_ensure(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", failing_lane_tmp)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--lane", "cold", "--min-free-gb", "0"
    )
    assert failed == [None], err  # the injected failure fired
    assert rc == review_scratch.USAGE and out == "", err
    assert clone.read_text(encoding="utf-8") == "a reviewer's clone"
    assert round_dir.is_dir()
    emptied = lane_dir if written == "round-tmp" else round_dir / "tmp"
    assert not emptied.exists(), sorted(round_dir.iterdir())
    named = [x for x in err.split("; failed=")[1:] if x.startswith(_q(holder))]
    assert len(named) == 1 and "Directory not empty" in named[0], err


@pytest.mark.parametrize("existing", ["round", "round-and-tmp"])
def test_a_failed_begin_keeps_an_empty_directory_that_was_already_there(tmp_path, capsys, monkeypatch, existing):
    """A directory this begin did not make survives its rollback even when it
    is empty, and is not reported as a leftover."""
    root = make_root(tmp_path)
    round_dir = root / "r01"
    round_dir.mkdir(mode=0o700)
    if existing == "round-and-tmp":
        (round_dir / "tmp").mkdir(mode=0o700)
    lane_tmp = round_dir / "cold" / "tmp"
    real_ensure = review_scratch.ensure_private_child
    failed = []

    def failing_lane_tmp(parent_fd, name, display_path):
        if str(display_path) == str(lane_tmp):
            failed.append(None)
            raise OSError(errno.EIO, "I/O error", display_path)
        return real_ensure(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", failing_lane_tmp)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--lane", "cold", "--min-free-gb", "0"
    )
    assert failed == [None], err
    assert rc == review_scratch.USAGE and out == "", err
    assert round_dir.is_dir()
    assert (round_dir / "tmp").is_dir() is (existing == "round-and-tmp")
    assert not (round_dir / "cold").exists()
    assert "; failed=" not in err, err


@pytest.mark.parametrize("pinned", [True, False], ids=["parent-fd", "path"])
def test_a_lane_marker_whose_close_fails_is_removed(tmp_path, monkeypatch, pinned):
    """write_lane_marker removes a marker it created when closing it fails, so a
    failed begin leaves no lane marker of its own."""
    round_dir = tmp_path / "r01"
    round_dir.mkdir(mode=0o700)
    marker = round_dir / (review_scratch.LANE_MARKER_PREFIX + "cold")
    real_open, real_close = os.open, os.close
    opened, failed = [], []

    def recording_open(path, *args, **kwargs):
        fd = real_open(path, *args, **kwargs)
        if os.path.basename(str(path)) == marker.name:
            opened.append(fd)
        return fd

    def failing_close(fd):
        real_close(fd)
        if fd in opened and not failed:
            failed.append(fd)
            raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(review_scratch.os, "open", recording_open)
    monkeypatch.setattr(review_scratch.os, "close", failing_close)
    parent_fd = real_open(round_dir, os.O_RDONLY | os.O_DIRECTORY) if pinned else None
    try:
        with pytest.raises(review_scratch.UsageError) as raised:
            review_scratch.write_lane_marker(str(round_dir), "cold", parent_fd=parent_fd)
    finally:
        if parent_fd is not None:
            real_close(parent_fd)
    assert len(failed) == 1, opened  # the close of the marker it made failed
    assert str(raised.value).startswith(f"cannot write lane marker {_q(marker)}: "), str(raised.value)
    assert not os.path.lexists(marker), sorted(round_dir.iterdir())


@pytest.mark.parametrize("existed", [True, False], ids=["existing", "new"])
def test_ensure_private_child_removes_only_a_directory_it_made_when_its_open_fails(tmp_path, monkeypatch, existed):
    """When the chmod-and-open step fails, ensure_private_child removes the
    directory only if its own mkdir made it; one that was there stays, even empty."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    if existed:
        (parent / "child").mkdir(mode=0o700)

    def failing_open(*_args, **_kwargs):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(review_scratch, "_fchmod_private_dir", failing_open)
    parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(OSError) as raised:
            review_scratch.ensure_private_child(parent_fd, "child", str(parent / "child"))
    finally:
        os.close(parent_fd)
    assert raised.value.filename == str(parent / "child")
    assert (parent / "child").is_dir() is existed


def test_ensure_private_child_reports_whether_it_made_the_directory(tmp_path):
    """It returns (descriptor, created), created True only for its own mkdir."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        results = [review_scratch.ensure_private_child(parent_fd, "child", str(parent / "child")) for _ in range(2)]
    finally:
        os.close(parent_fd)
    for fd, _created in results:
        os.close(fd)
    assert [created for _fd, created in results] == [True, False]


# ---------------------------------------------------------------------------
# Dead-session sweep, heartbeat, private-root relaxation and whole-root removal.
# Smoke arms, one per new path; the exhaustive matrix lives elsewhere.
# ---------------------------------------------------------------------------

NOW = int(time.time()) + 365 * 24 * 3600  # a year past the real clock, so real ctimes read old on any date
HOUR = 3600


@pytest.fixture(autouse=True)
def _isolate_temp_dirs(tmp_path, monkeypatch):
    """No arm may reach the real temp directory: begin sweeps dirname(root)."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.delenv("PACT_REVIEW_ORPHAN_HOURS", raising=False)


@pytest.fixture(autouse=True)
def _umask_022():
    """Fixture trees are built with pathlib, whose mode reaches only the last
    directory; a group-writable umask would leave asides and rounds 0o775,
    which the sweep rightly skips. A test that needs another umask sets it."""
    old = os.umask(0o022)
    yield
    os.umask(old)


def sweep_parent_dir(tmp_path, name="parent"):
    parent = tmp_path / name
    parent.mkdir(mode=0o700)
    return parent


def make_session_root(parent, tag, age_hours=None, marker=True, files=("r01/lane/f.txt",)):
    """A hex-named root whose files and subdirectories are aged, since directory
    times count as evidence too; the root's own time is never evidence and is not aged."""
    root = parent / f"pact-review-{tag}"
    root.mkdir(mode=0o700)
    paths = []
    if marker:
        paths.append(root / review_scratch.SESSION_MARKER)
        paths[-1].write_text(tag + "\n", encoding="utf-8")
    for relative in files:
        target = root / relative
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")
        paths.append(target)
    if age_hours is not None:
        stamp = NOW - age_hours * HOUR
        # Subdirectory times are evidence too; the root's own time never is.
        for dirpath, _dirs, _files in os.walk(root):
            if dirpath != str(root):
                os.utime(dirpath, (stamp, stamp))
        for path in paths:
            os.utime(path, (stamp, stamp))
    return root


def _date_subdirs(root, stamp):
    """Set every directory below ROOT (never ROOT itself) to STAMP."""
    for dirpath, _dirs, _files in os.walk(root):
        if dirpath != str(root):
            os.utime(dirpath, (stamp, stamp))


AHEAD = 2 * HOUR  # past FUTURE_SLACK_SECONDS: a time this far ahead is ignored
FUTURE_REASON = "no-evidence: contents dated in the future"  # a no-evidence root that skipped entries dated ahead


def test_sweep_removes_stale_and_keeps_own_fresh_and_no_evidence(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    stale_unmarked = make_session_root(parent, "0a1b2c3e", age_hours=200, marker=False)
    own = make_session_root(parent, "11111111", age_hours=200)
    fresh = make_session_root(parent, "22222222", age_hours=1)
    no_evidence = make_session_root(parent, "33333333", marker=False, files=())
    (no_evidence / "r01" / "lane").mkdir(parents=True)
    _date_subdirs(no_evidence, NOW + AHEAD)  # every directory ahead: nothing it can date
    other_name = make_session_root(parent, "not-hex", age_hours=200)
    rc, out, err = run(
        capsys, "sweep", "--session", "11111111", "--parent", str(parent)
    )
    assert rc == 0, err
    payload = json.loads(out)
    assert sorted(payload["swept"]) == sorted([str(stale), str(stale_unmarked)])
    assert payload["dry_run"] is False
    assert not stale.exists() and not stale_unmarked.exists()
    assert own.is_dir() and fresh.is_dir() and no_evidence.is_dir() and other_name.is_dir()
    reasons = {os.path.basename(item["path"]): item["reason"] for item in payload["skipped"]}
    assert reasons["pact-review-11111111"] == "own session"
    assert reasons["pact-review-22222222"].startswith("live: ")
    assert reasons["pact-review-33333333"] == FUTURE_REASON  # its directories are dated ahead
    assert reasons["pact-review-not-hex"] == "name is not a session tag"
    assert not [name for name in os.listdir(parent) if name.startswith(".pact-review-sweeping-")]
    assert "review-scratch: sweep parent=" in err


def test_sweep_dry_run_and_zero_hours_delete_nothing(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    rc, out, _err = run(
        capsys, "sweep", "--session", "11111111", "--parent", str(parent), "--dry-run"
    )
    assert rc == 0
    assert json.loads(out)["swept"] == [str(stale)]
    assert stale.is_dir()
    rc, out, err = run(
        capsys, "sweep", "--session", "11111111", "--parent", str(parent),
        "--orphan-hours", "0",
    )
    assert rc == 0
    assert json.loads(out)["swept"] == []
    assert "(disabled)" in err
    assert stale.is_dir()


def test_sweep_without_parent_is_a_usage_error(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        review_scratch.main(["sweep", "--session", "11111111"])
    assert exc.value.code == review_scratch.USAGE


@pytest.mark.parametrize("command", ["sweep", "begin"])
@pytest.mark.parametrize("value", ["1e308", "1e300"])
def test_an_orphan_age_too_large_to_count_in_seconds_exits_1(tmp_path, capsys, monkeypatch, command, value):
    """--orphan-hours 1e308 is too large, since twice it in seconds is not finite: sweep and a round-start
    begin exit 1 with that error and remove nothing. 1e300 still counts, and is accepted."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    root = parent / f"pact-review-{OWN}"
    argv = {
        "sweep": ["sweep", "--session", OWN, "--parent", str(parent)],
        "begin": ["begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0"],
    }[command]
    rc, _out, err = run(capsys, *argv, "--orphan-hours", value)
    if value == "1e308":
        assert rc == review_scratch.USAGE, err
        assert err.splitlines() == [
            "review-scratch: error: orphan age is too large: twice it in seconds must be a finite number: 1e+308"
        ], err
        assert not os.path.lexists(root)
    else:
        assert rc == 0 and "error:" not in err and "too large" not in err, err
    assert stale.is_dir()


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("nan", "orphan age must be a finite number >= 0 hours: nan"),
        ("inf", "orphan age must be a finite number >= 0 hours: inf"),
        ("-1", "orphan age must be a finite number >= 0 hours: -1.0"),
        ("12", "orphan age must be 0 (disabled) or at least 24 hours: 12"),
        ("23.99999", "orphan age must be 0 (disabled) or at least 24 hours: 23.99999"),  # never rounded to 24
        ("1e308", "orphan age is too large: twice it in seconds must be a finite number: 1e+308"),
    ],
)
def test_a_bad_orphan_hours_env_costs_a_round_start_begin_only_its_sweep(
    tmp_path, capsys, monkeypatch, value, message
):
    """A bad PACT_REVIEW_ORPHAN_HOURS skips begin's sweep
    with a warning naming the variable; the round is created and begin's exit
    is its own. A stale sibling root is left alone."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", value)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert (
        f"review-scratch: warning: sweep skipped: {message} (from PACT_REVIEW_ORPHAN_HOURS)\n"
    ) in err
    assert json.loads(out)["swept"] == []
    assert stale.is_dir()
    assert (root / "r01" / "tmp").is_dir()


def test_a_non_numeric_orphan_hours_env_costs_a_round_start_begin_only_its_sweep(
    tmp_path, capsys, monkeypatch
):
    """For a parse error, the message already names the variable."""
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "abc")
    root = make_root(tmp_path, f"pact-review-{OWN}")
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert (
        "review-scratch: warning: sweep skipped: PACT_REVIEW_ORPHAN_HOURS is not a number: 'abc'\n"
    ) in err
    assert (root / "r01" / "tmp").is_dir()


@pytest.mark.parametrize("case", ["sweeps", "lane", "orphan-hours-invalid", "session-not-hex"])
def test_begin_builds_the_sweep_summary_only_when_it_sweeps(tmp_path, capsys, monkeypatch, case):
    """A begin whose sweep does not run (a --lane begin, an orphan age it cannot
    use, a session tag that is not 8 lowercase hex) never builds the sweep
    summary; a round-start begin that sweeps builds it once."""
    session = "not-hex" if case == "session-not-hex" else OWN
    root = make_root(tmp_path, f"pact-review-{session}")
    if case == "lane":
        rc, _out, err = run(
            capsys, "begin", "--root", str(root), "--session", session, "--label", "r01", "--min-free-gb", "0"
        )
        assert rc == 0, err
    if case == "orphan-hours-invalid":
        monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "abc")
    calls = []
    real = review_scratch.sweep_summary_line

    def counted(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "sweep_summary_line", counted)
    lane = ["--lane", "warm"] if case == "lane" else []
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", session, "--label", "r01", *lane,
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert len(calls) == (1 if case == "sweeps" else 0), calls

@pytest.mark.parametrize(
    ("command", "rc_expected"),
    [("begin-lane", 0), ("end", 0), ("prune", 0), ("sweep", review_scratch.USAGE)],
)
def test_only_the_commands_that_sweep_read_the_orphan_hours_variable(
    tmp_path, capsys, monkeypatch, command, rc_expected
):
    """A bogus PACT_REVIEW_ORPHAN_HOURS costs nothing to begin --lane, end and
    prune, which never read it, while the sweep command refuses it (exit 1)."""
    root = make_root(tmp_path, f"pact-review-{OWN}")
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "bogus")
    if command == "begin-lane":
        args = ["begin", "--root", str(root), "--session", OWN, "--label", "r01", "--lane", "warm",
                "--min-free-gb", "0"]
    elif command == "end":
        args = ["end", "--root", str(root), "--session", OWN, "--label", "r01"]
    elif command == "prune":
        args = ["prune", "--root", str(root), "--session", OWN, "--keep", "1"]
    else:
        args = ["sweep", "--session", OWN, "--parent", str(tmp_path)]
    rc, _out, err = run(capsys, *args)
    assert rc == rc_expected, err
    if rc_expected == 0:
        assert "PACT_REVIEW_ORPHAN_HOURS" not in err, err
    else:
        assert "PACT_REVIEW_ORPHAN_HOURS" in err, err

@pytest.mark.parametrize(
    ("command", "rc_expected"),
    [("begin", review_scratch.USAGE), ("begin-lane", review_scratch.USAGE), ("end", 0), ("prune", 0), ("sweep", 0)],
)
def test_only_begin_reads_the_min_free_gb_variable(tmp_path, capsys, monkeypatch, command, rc_expected):
    """A bogus PACT_REVIEW_MIN_FREE_GB is a usage error (exit 1) for begin, with
    or without --lane, when --min-free-gb is not given; end, prune and sweep
    never read it."""
    root = make_root(tmp_path, f"pact-review-{OWN}")
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    monkeypatch.setenv("PACT_REVIEW_MIN_FREE_GB", "bogus")
    if command == "begin":
        args = ["begin", "--root", str(root), "--session", OWN, "--label", "r02"]
    elif command == "begin-lane":
        args = ["begin", "--root", str(root), "--session", OWN, "--label", "r01", "--lane", "warm"]
    elif command == "end":
        args = ["end", "--root", str(root), "--session", OWN, "--label", "r01"]
    elif command == "prune":
        args = ["prune", "--root", str(root), "--session", OWN, "--keep", "1"]
    else:
        args = ["sweep", "--session", OWN, "--parent", str(tmp_path)]
    rc, _out, err = run(capsys, *args)
    assert rc == rc_expected, err
    assert ("PACT_REVIEW_MIN_FREE_GB" in err) is (rc_expected != 0), err


ABSENT_ASIDE_TAIL = (
    f"; a begin run after the aside has been unchanged for {review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h "
    "renames it back itself, unless a sweep has discarded it first"
)
SEVERAL_ABSENT_ASIDES_TAIL = (
    f"; a begin run after they have been unchanged for {review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h renames "
    "the most recently used one back itself, and a sweep can discard the others when it judges them idle"
)


def _restored_line(aside, root):
    """begin's warning for the aside of this session it renamed back to its absent root."""
    return (
        f"review-scratch: warning: begin renamed {_q(aside)}, an earlier root of this session that a sweep "
        f"moved aside, back to {_q(root)}"
    )


@pytest.mark.parametrize(
    "case", [
        "own-aside", "vanished-after-check", "other-marker", "other-marker-recent", "no-aside", "unsafe-mode",
        "symlink",
    ],
)
def test_a_prune_whose_root_is_absent_names_this_sessions_moved_aside(tmp_path, capsys, monkeypatch, case):
    """A prune that finds its root absent reports kept=- and exits 0; when a sweep
    moved the root aside (found absent at the start, or gone between the safety
    check and the open) and the aside's own marker names this session, a warning
    names the aside whatever its age. An aside whose marker names another session,
    one that fails the safety check although its marker names this session (group-
    writable, or a symlink to the moved root), or no aside leaves the line alone."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-424242-{LEFTOVER_SUFFIX}"
    if case == "no-aside":
        shutil.rmtree(root)
    elif case == "vanished-after-check":
        real_check = review_scratch.check_dir_safety

        def moved_after_check(path, *args, **kwargs):
            result = real_check(path, *args, **kwargs)
            if path == str(root) and root.exists():
                os.rename(root, aside)  # a sweep moves it between the check and the open
            return result

        monkeypatch.setattr(review_scratch, "check_dir_safety", moved_after_check)
    elif case == "symlink":
        elsewhere = tmp_path / "elsewhere"
        os.rename(root, elsewhere)
        aside.symlink_to(elsewhere, target_is_directory=True)
    else:
        os.rename(root, aside)
        if case in ("other-marker", "other-marker-recent"):
            (aside / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n", encoding="utf-8")
        elif case == "unsafe-mode":
            os.chmod(aside, 0o770)
    # Older than the hour a begin's refusal looks back: the prune names it at any age.
    later = time.time() + review_scratch.LEFTOVER_ACTIVE_SECONDS + HOUR
    if case != "other-marker-recent":  # that one stays recent, as a begin's refusal would see it
        monkeypatch.setattr(review_scratch, "_now", lambda: later)
    rc, out, err = run(capsys, "prune", "--root", str(root), "--session", OWN, "--keep", "1")
    assert rc == 0 and out == "", err
    lines = ["review-scratch: prune keep=1 kept=- pruned=- skipped=-"]
    if case in ("own-aside", "vanished-after-check"):
        lines.append(
            f"review-scratch: warning: root moved aside by a sweep: {_q(root)} is at {_q(aside)}; the sweep may still be "
            "running, or may have died or failed; once no sweep is running, rename it back to "
            f"{_q(root)} to keep this session's rounds{ABSENT_ASIDE_TAIL}"
        )
    assert err.splitlines() == lines, err


@pytest.mark.parametrize("case", [
    "own-aside", "vanished-after-check", "no-aside", "round-missing", "other-marker",
    "fresh-root-own-aside", "fresh-root-other-marker", "fresh-root-round-present",
])
def test_an_end_whose_root_is_absent_names_this_sessions_moved_aside(tmp_path, capsys, monkeypatch, case):
    """An end that finds its round absent reports absent= and exits 0; when a sweep
    moved the root aside (absent at the start, gone between the safety check and
    the open, or with a fresh root at its name) and the aside's own marker names
    this session, the warning prune gives names the aside whatever its age. No
    aside, an aside of another session, or a present root with the round missing
    and no aside gives no such warning, nor does an end that removes its round."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-424242-{LEFTOVER_SUFFIX}"
    if case == "no-aside":
        shutil.rmtree(root)
    elif case == "round-missing":
        shutil.rmtree(root / "r01")
    elif case == "vanished-after-check":
        real_check = review_scratch.check_dir_safety

        def moved_after_check(path, *args, **kwargs):
            result = real_check(path, *args, **kwargs)
            if path == str(root) and root.exists():
                os.rename(root, aside)  # a sweep moves it between the check and the open
            return result

        monkeypatch.setattr(review_scratch, "check_dir_safety", moved_after_check)
    else:
        os.rename(root, aside)
        if case in ("other-marker", "fresh-root-other-marker"):
            (aside / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n", encoding="utf-8")
        if case.startswith("fresh-root"):
            root.mkdir(mode=0o700)  # a later begin, or the user, made a fresh root at the name
            if case == "fresh-root-round-present":
                (root / "r01").mkdir(mode=0o700)
    # Older than the hour a begin's refusal looks back: end names it at any age.
    later = time.time() + review_scratch.LEFTOVER_ACTIVE_SECONDS + HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    rc, out, err = run(capsys, "end", "--root", str(root), "--session", OWN, "--label", "r01")
    assert rc == 0 and out == "", err
    status = "removed" if case == "fresh-root-round-present" else "absent"
    assert f"end r01 {status}={root / 'r01'}" in err, err
    expected = []
    if case == "fresh-root-own-aside":
        expected.append(
            f"review-scratch: warning: root moved aside by a sweep: an earlier root of this session is at {_q(aside)} "
            f"while {_q(root)} holds a newer root; the sweep may still be running, or may have died or failed; once no "
            f"sweep is running, copy what you need out of {_q(aside)} and never rename it over {_q(root)}, which would "
            "replace the newer root; once a begin runs after the aside has been unchanged for "
            f"{review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h, a sweep can discard it when it judges the aside idle"
        )
    if case in ("own-aside", "vanished-after-check"):
        expected.append(
            f"review-scratch: warning: root moved aside by a sweep: {_q(root)} is at {_q(aside)}; the sweep may still be "
            "running, or may have died or failed; once no sweep is running, rename it back to "
            f"{_q(root)} to keep this session's rounds{ABSENT_ASIDE_TAIL}"
        )
    assert [line for line in err.splitlines() if "root moved aside" in line] == expected, err


@pytest.mark.parametrize("case", [
    "end-absent", "end-present", "prune-absent", "end-one-own-among-others", "end-absent-recent",
])
def test_every_own_aside_is_named_when_a_session_has_several(tmp_path, capsys, monkeypatch, case):
    """With several asides of this session's root whose own marker names the
    session, end and prune name them all, in name order, on one line: rename the
    one needed back with the root absent, copy out of them with a newer root. An
    aside of another session's marker or with no marker is never named, so one
    own aside among those keeps the single-aside line."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    first = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-424242-{LEFTOVER_SUFFIX}"
    second = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-424243-00000001"
    os.rename(root, first)
    second.mkdir(mode=0o700)
    if case == "end-one-own-among-others":
        (second / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n", encoding="utf-8")
        (parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-424244-00000002").mkdir(mode=0o700)  # no marker
    else:
        (second / review_scratch.SESSION_MARKER).write_text(f"{OWN}\n", encoding="utf-8")
    if case == "end-present":
        root.mkdir(mode=0o700)  # a newer root at the name
    if case != "end-absent-recent":  # a recent aside, one a sweep may still be deleting, is named too
        later = time.time() + review_scratch.LEFTOVER_ACTIVE_SECONDS + HOUR
        monkeypatch.setattr(review_scratch, "_now", lambda: later)
    if case == "prune-absent":
        rc, out, err = run(capsys, "prune", "--root", str(root), "--session", OWN, "--keep", "1")
    else:
        rc, out, err = run(capsys, "end", "--root", str(root), "--session", OWN, "--label", "r01")
    assert rc == 0 and out == "", err
    tail = (
        f"once a begin runs after an aside has been unchanged for {review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h, a "
        "sweep can discard it when it judges that aside idle"
    )
    if case == "end-one-own-among-others":
        expected = (
            f"review-scratch: warning: root moved aside by a sweep: {_q(root)} is at {_q(first)}; the sweep may still be "
            "running, or may have died or failed; once no sweep is running, rename it back to "
            f"{_q(root)} to keep this session's rounds{ABSENT_ASIDE_TAIL}"
        )
    elif case == "end-present":
        expected = (
            f"review-scratch: warning: root moved aside by a sweep: earlier roots of this session are at {_q(first)}, "
            f"{_q(second)} while {_q(root)} holds a newer root; the sweeps may still be running, or may have died or "
            f"failed; once no sweep is running, copy what you need out of them and never rename one over {_q(root)}, "
            f"which would replace the newer root; {tail}"
        )
    else:
        expected = (
            f"review-scratch: warning: root moved aside by a sweep: earlier roots of this session are at {_q(first)}, "
            f"{_q(second)} while {_q(root)} is absent; the sweeps may still be running, or may have died or failed; once "
            f"no sweep is running, rename the one you need back to {_q(root)} to keep its rounds, copy what you need "
            f"out of the others and never rename one over {_q(root)} once it exists{SEVERAL_ABSENT_ASIDES_TAIL}"
        )
    assert [line for line in err.splitlines() if "root moved aside" in line] == [expected], err


@pytest.mark.parametrize(
    "root, kept",
    [
        (None, True),
        ("{parent}/pact-review-0a1b2c3d", True),
        ("{parent}x/pact-review-0a1b2c3d", False),
        ("{parent}/nested/pact-review-0a1b2c3d", False),
        ("{parent}/pact-review-0a1b2c3d\nreview-scratch: forged line", False),
        ("{parent}/.pact-review-sweeping-0a1b2c3d-1-0badc0de", False),
        ("{parent}/pact-review-0a1b2c3", False),
        (7, False),
    ],
    ids=["no-root", "root-under-parent", "other-parent", "nested", "newline", "aside-name", "short-tag", "not-a-string"],
)
def test_the_cache_reader_drops_a_record_whose_session_root_is_not_under_the_parent(tmp_path, root, kept):
    """A record naming a session root keeps only one that is a pact-review-TAG name
    directly under the sweep parent; any other (a tampered record) is dropped
    whole, never raising, so its root is never printed."""
    record = _cache_record()
    if root is not None:
        record["root"] = root.format(parent=tmp_path) if isinstance(root, str) else root
    read = _read_cache_with(tmp_path, {"pact-review-0a1b2c3d": record})
    assert ("pact-review-0a1b2c3d" in read) is kept, read


@pytest.mark.parametrize(
    "case, kept",
    [
        ("real", True), ("link", True), ("dotdot", True), ("other-real-dir", False),
        ("newline-dir-link", False), ("del-dir-link", False), ("relative", False), ("held-link", True),
        ("held-other-real-dir", False), ("same-inode-other-device", False), ("same-inode-same-device", True),
    ],
)
def test_the_cache_reader_matches_the_parent_by_identity_not_spelling(tmp_path, monkeypatch, case, kept):
    """A recorded session root is checked against the sweep parent as a directory:
    any absolute spelling of that directory (a symlink to it, a '..' detour) keeps
    the record and names its root under the parent as this run spells it; a root
    in another real directory, one whose directory name holds a control character
    (even through a symlink to the parent) or a relative one is dropped, and so is
    one whose directory has the parent's inode on another device. A held record is
    checked the same way; dropping it keeps its live record."""
    link = tmp_path / "link"
    link.symlink_to(tmp_path, target_is_directory=True)
    other = tmp_path / "other"
    other.mkdir()
    newline_dir = tmp_path / "nl\nx"
    newline_dir.symlink_to(tmp_path, target_is_directory=True)
    del_dir = tmp_path / "d\x7fx"
    del_dir.symlink_to(tmp_path, target_is_directory=True)
    if case.startswith("same-inode-"):
        parent_st = os.stat(tmp_path)
        real_stat = os.stat
        dev = parent_st.st_dev + (1 if case == "same-inode-other-device" else 0)

        def faked(path, *args, **kwargs):
            st = real_stat(path, *args, **kwargs)
            if kwargs.get("dir_fd") is None and os.fspath(path) == str(other):
                return _fake_stat(st, st_ino=parent_st.st_ino, st_dev=dev)
            return st

        monkeypatch.setattr(review_scratch.os, "stat", faked)
    monkeypatch.chdir(tmp_path)
    name = "pact-review-0a1b2c3d"
    spelled = {
        "real": tmp_path / name, "link": link / name, "dotdot": other / ".." / name,
        "other-real-dir": other / name, "newline-dir-link": newline_dir / name, "del-dir-link": del_dir / name,
        "same-inode-other-device": other / name, "same-inode-same-device": other / name,
        "relative": f"./{name}", "held-link": link / name, "held-other-real-dir": other / name,
    }
    root = str(spelled[case])
    if case.startswith("held-"):
        held = _cache_record(root=root)
        outer = {**_cache_record(), "reason": review_scratch.LIVE_REASON, "held": held}
        record = _read_cache_with(tmp_path, {name: outer})[name]
        assert record["reason"] == review_scratch.LIVE_REASON, record
        assert ("held" in record) is kept, record
        if kept:
            assert record["held"]["root"] == str(tmp_path / name), record
        return
    read = _read_cache_with(tmp_path, {name: _cache_record(root=root)})
    assert (name in read) is kept, read
    if kept:
        assert read[name]["root"] == str(tmp_path / name), read


def test_the_cache_reader_reads_nothing_when_the_parent_cannot_be_stated(tmp_path, monkeypatch):
    """When the sweep parent's identity cannot be read through the own root, the
    reader keeps no record, not even one that names no session root."""
    real_stat = os.stat

    def failing(path, *args, **kwargs):
        if os.fspath(path) == ".." and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", "..")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "stat", failing)
    records = {
        "pact-review-0a1b2c3d": _cache_record(),
        "pact-review-0b1b2c3d": _cache_record(root=str(tmp_path / "pact-review-0b1b2c3d")),
    }
    assert _read_cache_with(tmp_path, records) == {}


@pytest.mark.parametrize("recorded_in", ["this-parent", "other-parent"])
def test_a_record_for_a_root_in_another_parent_never_keeps_a_same_named_root(tmp_path, capsys, clock, recorded_in):
    """A cannot-delete record that names a root in directory A, read by a sweep of
    directory B (an own root copied or moved from A), never keeps B's root of the
    same name: B's stale root is judged and swept. The same record naming B's own
    root keeps it with the cached line."""
    parent_a = tmp_path / "a"
    parent_a.mkdir(mode=0o700)
    parent_b = sweep_parent_dir(tmp_path)
    name = "pact-review-0a1b2c3d"
    (parent_a / name).mkdir(mode=0o700)
    root = make_session_root(parent_b, "0a1b2c3d", age_hours=200)
    recorded = (parent_b if recorded_in == "this-parent" else parent_a) / name
    record = {**_stamps(root, f"{review_scratch.CANNOT_DELETE_REASON}: EACCES", NOW), "root": str(recorded)}
    _write_own_cache(parent_b, {name: record})
    rc, out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent_b))
    assert rc == 0, err
    if recorded_in == "this-parent":
        assert root.is_dir() and "although it is stale" in err, err
    else:
        assert not root.exists() and "although it is stale" not in err, err
        assert (parent_a / name).is_dir()


@pytest.mark.parametrize("held_root", ["under-parent", "other-parent"])
def test_a_held_record_naming_a_foreign_session_root_is_dropped(tmp_path, held_root):
    """A held record inside a live record is checked the same way: one whose
    session root is not under the parent is dropped and the live record kept."""
    held = _cache_record(root=str(tmp_path / "pact-review-0a1b2c3d"))
    if held_root == "other-parent":
        held["root"] = str(tmp_path / "elsewhere" / "pact-review-0a1b2c3d")
    outer = {**_cache_record(), "reason": review_scratch.LIVE_REASON, "held": held}
    record = _read_cache_with(tmp_path, {"pact-review-0a1b2c3d": outer})["pact-review-0a1b2c3d"]
    assert record["reason"] == review_scratch.LIVE_REASON, record
    assert ("held" in record) is (held_root == "under-parent"), record


def test_the_undeletable_line_quotes_the_recorded_root_and_reason():
    """The root and reason come from the record file, so the line JSON-quotes both
    and a newline in either cannot start a line of its own."""
    reason = 'cannot delete: "x"\nforged (cached)'
    line = review_scratch.undeletable_warning(
        "/p/.pact-review-sweeping-0a1b2c3d-1-0badc0de", reason, "/p/pact-review-0a1b2c3d"
    )
    assert "\n" not in line, line
    assert f"(the session root it came from: {_q('/p/pact-review-0a1b2c3d')}) although it is stale: " in line, line
    assert f"although it is stale: {_q(reason)};" in line, line


def test_a_round_outside_the_root_is_skipped_and_quoted(tmp_path, capsys, monkeypatch):
    """A round whose real path leaves the root is skipped by begin's scan with a
    warning that quotes its path. (prune lists the root it opened, whose entries
    are inside it by construction.)"""
    root = make_root(tmp_path)
    make_round(root, "r0", mtime=3_000)
    outside = make_round(root, "r1", mtime=2_000)
    real_in_root = review_scratch.in_root
    monkeypatch.setattr(
        review_scratch, "in_root", lambda path, root_real: path != str(outside) and real_in_root(path, root_real)
    )
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r2", "--keep", "5")
    assert rc == 0, err
    assert f"review-scratch: warning: skipped {_q(outside)}: outside the root" in err, err


@pytest.mark.parametrize("lane", [True, False], ids=["lane", "round-start"])
@pytest.mark.parametrize(
    "case",
    [
        "own-tag", "no-aside", "other-tag", "own-tag-stale", "own-tag-unsafe", "parent-unlistable",
        "own-tag-other-device", "own-tag-lstat-fails", "own-tag-suffixed", "own-tag-symlink",
        "own-tag-future-within-slack", "own-tag-future-beyond-slack", "own-tag-future-at-slack",
        "own-tag-just-under-the-hour", "own-tag-just-over-the-hour", "own-tag-old-mtime-fresh-ctime",
    ],
)
def test_a_begin_whose_root_sits_aside_refuses_as_root_moved(tmp_path, capsys, monkeypatch, lane, case):
    """A begin that finds its root gone while a sweep aside of its own tag,
    changed within the last hour and safe to judge, sits in the parent refuses
    with 'root moved aside' (exit 2), names the aside and creates nothing. One
    changed longer ago or dated more than the slack ahead is renamed back to the
    root, its rounds kept. With no aside, an aside of another tag, one that is
    group-writable, on another device or that it cannot lstat, a symlink, a
    name that only starts like an aside, or a parent it cannot list, it creates
    the root as before. One dated less than the slack ahead still refuses, and
    so does one whose mtime is old but whose ctime is within the hour."""
    # The other tag shares all but its last character with this session's.
    aside_tag = None if case == "no-aside" else OWN[:-1] + "0" if case == "other-tag" else OWN
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    (root / "r01" / "work.txt").write_text("x", encoding="utf-8")
    aside = None
    if aside_tag is None:
        shutil.rmtree(root)
    else:
        aside = parent / f"{review_scratch.SWEEPING_PREFIX}{aside_tag}-424242-{LEFTOVER_SUFFIX}"
        if case == "own-tag-suffixed":
            aside = aside.with_name(aside.name + "-extra")
        if case == "own-tag-symlink":
            # The aside name is a symlink to the moved root, which sits outside the parent.
            elsewhere = tmp_path / "elsewhere"
            os.rename(root, elsewhere)
            aside.symlink_to(elsewhere, target_is_directory=True)
        else:
            os.rename(root, aside)
    if case == "own-tag-future-at-slack":
        # Dated exactly the slack ahead, on whole seconds so the boundary is exact.
        assert aside is not None
        stamp = int(time.time()) + 10
        os.utime(aside, (stamp, stamp), follow_symlinks=False)
        monkeypatch.setattr(review_scratch, "_now", lambda: stamp - review_scratch.FUTURE_SLACK_SECONDS)
    elif case.startswith("own-tag-future-"):
        # ctime cannot be set ahead, so the clock goes back: the aside's real change
        # time then reads as that far in the future.
        ahead = HOUR / 2 if case == "own-tag-future-within-slack" else 3 * HOUR
        earlier = time.time() - ahead
        monkeypatch.setattr(review_scratch, "_now", lambda: earlier)
    elif case == "own-tag-stale":
        later = time.time() + review_scratch.LEFTOVER_ACTIVE_SECONDS + HOUR
        monkeypatch.setattr(review_scratch, "_now", lambda: later)
    elif case in ("own-tag-just-under-the-hour", "own-tag-just-over-the-hour"):
        # A minute either side of the hour since the aside last changed.
        assert aside is not None
        ast = os.lstat(aside)
        edge = max(ast.st_mtime, ast.st_ctime) + review_scratch.LEFTOVER_ACTIVE_SECONDS
        edge += -60 if case == "own-tag-just-under-the-hour" else 60
        monkeypatch.setattr(review_scratch, "_now", lambda: edge)
    elif case == "own-tag-old-mtime-fresh-ctime":
        assert aside is not None
        old = time.time() - 3 * HOUR
        os.utime(aside, (old, old), follow_symlinks=False)  # sets ctime to now
    elif case == "own-tag-unsafe":
        assert aside is not None
        os.chmod(aside, 0o770)
    elif case == "parent-unlistable":
        real_scandir = os.scandir

        def unlistable(path=".", *args, **kwargs):
            if isinstance(path, (str, bytes, os.PathLike)) and os.fspath(path) == str(parent):
                raise PermissionError(errno.EACCES, "Permission denied", str(parent))
            return real_scandir(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch.os, "scandir", unlistable)
    elif case in ("own-tag-other-device", "own-tag-lstat-fails"):
        real_lstat = os.lstat

        class OtherDevice:
            def __init__(self, st):
                self._st = st

            def __getattr__(self, name):
                return self._st.st_dev + 1 if name == "st_dev" else getattr(self._st, name)

        def aside_lstat(path, *args, **kwargs):
            if isinstance(path, (str, bytes, os.PathLike)) and os.fspath(path) == str(aside):
                if case == "own-tag-lstat-fails":
                    raise PermissionError(errno.EACCES, "Permission denied", str(aside))
                return OtherDevice(real_lstat(path, *args, **kwargs))
            return real_lstat(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch.os, "lstat", aside_lstat)
    extra = ["--lane", "warm"] if lane else []
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", *extra, "--min-free-gb", "0"
    )
    if case in (
        "own-tag", "own-tag-future-within-slack", "own-tag-future-at-slack", "own-tag-just-under-the-hour",
        "own-tag-old-mtime-fresh-ctime",
    ):
        assert rc == review_scratch.REFUSED, err
        hours = f"{review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g}"
        assert (
            f"root moved aside by a sweep: {_q(root)} is at {_q(aside)}; the sweep may still be running, or may have died "
            f"or failed; re-run begin once that path is gone or has been unchanged for {hours} h, when begin "
            f"renames it back to {_q(root)} to keep this session's rounds unless a sweep has discarded it first, or, "
            f"if no sweep is running, rename it back to {_q(root)} yourself"
        ) in err, err
        assert not root.exists()
    elif case in ("own-tag-stale", "own-tag-future-beyond-slack", "own-tag-just-over-the-hour"):
        assert rc == 0 and aside is not None, err
        assert _restored_line(aside, root) in err.splitlines(), err
        assert "root moved" not in err and "recreated it empty" not in err, err
        assert (root / "r01" / "work.txt").is_file() and not os.path.lexists(aside)
        return
    else:
        assert rc == 0, err
        assert (root / "r01").is_dir()
        assert "root moved" not in err and "begin renamed" not in err, err
    if aside is not None:
        assert (aside / "r01" / "work.txt").is_file()


def _own_aside_line(aside, root):
    """begin's warning for one aside of its own session left beside a new root."""
    return (
        f"review-scratch: warning: root moved aside by a sweep: an earlier root of this session is at {_q(aside)} "
        f"while {_q(root)} holds a newer root; the sweep may still be running, or may have died or failed; once no "
        f"sweep is running, copy what you need out of {_q(aside)} and never rename it over {_q(root)}, which would "
        "replace the newer root; once a begin runs after the aside has been unchanged for 1 h, a sweep can "
        "discard it when it judges the aside idle"
    )


def _own_aside(tmp_path, capsys):
    """A parent holding this session's root moved aside (with its marker and a
    round), and the root's path now empty."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700, exist_ok=True)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    (root / "r01" / "work.txt").write_text("x", encoding="utf-8")
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-424242-{LEFTOVER_SUFFIX}"
    os.rename(root, aside)
    return parent, root, aside


def _own_aside_copies(parent, source, *pids):
    """Copies of an own aside under other aside names, each changed after the one before."""
    copies = []
    for pid in pids:
        copy = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-{pid}-0badc0df"
        shutil.copytree(source, copy, symlinks=True)
        (copy / "r01" / "work.txt").write_text(pid, encoding="utf-8")  # which copy came back
        copies.append(copy)
    return copies


def test_begin_renames_the_newest_own_aside_back_and_names_every_other(tmp_path, capsys, monkeypatch):
    """With three asides of this session unchanged past the hour, begin renames the
    most recently used one back to the root, keeping its rounds, and names the
    other two on one line as earlier roots beside it, after the line that says
    which one it renamed back."""
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
    parent, root, first = _own_aside(tmp_path, capsys)
    second, third = _own_aside_copies(parent, first, "434343", "444444")
    later = time.time() + review_scratch.LEFTOVER_ACTIVE_SECONDS + HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert _restored_line(third, root) in err.splitlines(), err
    assert (root / "r01" / "work.txt").read_text(encoding="utf-8") == "444444" and (root / "r02").is_dir()
    assert not os.path.lexists(third) and first.is_dir() and second.is_dir()
    a, b = first, second
    lines = [line for line in err.splitlines() if "root moved aside by a sweep" in line]
    expected = [
        f"review-scratch: warning: root moved aside by a sweep: earlier roots of this session are at {_q(a)}, {_q(b)} "
        f"while {_q(root)} holds a newer root; the sweeps may still be running, or may have died or failed; once no "
        f"sweep is running, copy what you need out of them and never rename one over {_q(root)}, which would replace "
        "the newer root; once a begin runs after an aside has been unchanged for 1 h, a sweep can discard it "
        "when it judges that aside idle"
        for a, b in ((a, b), (b, a))
    ]
    assert len(lines) == 1 and lines[0] in expected, err
    assert err.splitlines().index(_restored_line(third, root)) < err.splitlines().index(lines[0]), err
    assert lines[0].startswith(f"review-scratch: warning: {_peer_review_trigger('root moved aside by a sweep')}: "), err
    assert f"while {_q(root)} {_peer_review_trigger('holds a newer root')};" in lines[0], err


@pytest.mark.parametrize("order", ["listed-first", "listed-last"])
@pytest.mark.parametrize("arm", ["its-marker-decides", "a-marker-tie-goes-to-the-newer-directory"])
def test_begin_renames_back_the_aside_whose_marker_it_refreshed_last(tmp_path, capsys, monkeypatch, arm, order):
    """Two asides of this session, unchanged past the hour: begin renames back the one
    whose marker it refreshed last, even when a sweeper taking over the other stamped
    that directory newer; with the two markers equally old, the aside's own times
    decide. The other aside is named as an earlier root beside the newer one. The
    aside listing is forced to put the one renamed back first, then last, so the
    order asides are listed in never decides."""
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
    parent, root, first = _own_aside(tmp_path, capsys)
    (second,) = _own_aside_copies(parent, first, "434343")
    now = time.time()
    if arm == "its-marker-decides":
        # first: its marker 3 d old, its directory stamped newest (a takeover's rename and stamp)
        times = {first: (now - 3 * 86400, now + HOUR), second: (now - 86400, now - HOUR)}
        back, other = second, first
    else:
        # equal markers; second's directory is newer
        times = {first: (now - 86400, now - 2 * HOUR), second: (now - 86400, now + HOUR)}
        back, other = second, first
    real_listing, listings = review_scratch._own_tag_asides, []

    def listing(root_real, session):
        asides = sorted(
            real_listing(root_real, session),
            key=lambda item: (os.path.basename(item[0]) == back.name) is (order == "listed-last"),
        )
        listings.append([os.path.basename(aside) for aside, _ in asides])
        return asides

    monkeypatch.setattr(review_scratch, "_own_tag_asides", listing)
    for aside, (marker_time, dir_time) in times.items():
        os.utime(aside / review_scratch.SESSION_MARKER, (marker_time, marker_time))
        os.utime(aside, (dir_time, dir_time))
    later = now + 3 * HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02", "--min-free-gb", "0"
    )
    assert rc == 0, err
    forced = [back.name, other.name] if order == "listed-first" else [other.name, back.name]
    assert forced in listings, listings
    assert _restored_line(back, root) in err.splitlines(), err
    assert (root / "r01" / "work.txt").read_text(encoding="utf-8") == "434343", err
    assert not os.path.lexists(back) and other.is_dir()
    held = [line for line in err.splitlines() if "holds a newer root" in line]
    assert len(held) == 1 and f"{_q(other)} while {_q(root)}" in held[0], err


def test_begin_whose_root_was_there_names_no_old_own_aside(tmp_path, capsys, monkeypatch):
    """A begin that finds its root in place says nothing about an old aside of
    its session beside it."""
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
    parent, root, aside = _own_aside(tmp_path, capsys)
    (newer,) = _own_aside_copies(parent, aside, "434343")
    later = time.time() + review_scratch.LEFTOVER_ACTIVE_SECONDS + HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err  # this begin renames the newer aside back and warns; the next one finds it in place
    assert _restored_line(newer, root) in err.splitlines(), err
    assert _own_aside_line(aside, root) in err.splitlines(), err
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert aside.is_dir()
    assert "root moved" not in err, err


def test_begin_names_no_own_aside_its_own_sweep_deleted(tmp_path, capsys, monkeypatch):
    """A round-start begin renames this session's newest aside back before its
    sweep runs; an older aside the sweep then deletes (idle past the orphan age)
    is not named beside the root."""
    parent, root, aside = _own_aside(tmp_path, capsys)
    (newer,) = _own_aside_copies(parent, aside, "434343")
    later = time.time() + (review_scratch.DEFAULT_ORPHAN_HOURS + 4) * HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert json.loads(out)["swept"] == [str(aside)], out
    assert not os.path.lexists(aside) and not os.path.lexists(newer)
    assert _restored_line(newer, root) in err.splitlines(), err
    assert (root / "r01" / "work.txt").read_text(encoding="utf-8") == "434343"
    assert "root moved" not in err, err


@pytest.mark.parametrize("lane", [False, True], ids=["round-start", "lane"])
def test_a_begin_renames_an_inactive_own_aside_back_and_keeps_its_rounds(tmp_path, capsys, monkeypatch, lane):
    """A begin that finds its root absent and this session's aside unchanged past
    the hour renames the aside back to the root and goes on there: the earlier
    rounds stay, the new round is made beside them, and no fresh root is made."""
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
    parent, root, aside = _own_aside(tmp_path, capsys)
    make_round(aside, "r05", files=("notes.txt",))
    later = time.time() + review_scratch.LEFTOVER_ACTIVE_SECONDS + HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    extra = ["--lane", "warm"] if lane else []
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r06", *extra, "--keep", "3",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert [line for line in err.splitlines() if "begin renamed" in line or "root moved" in line] == [
        _restored_line(aside, root)
    ], err
    assert json.loads(out)["root"] == str(root), out
    assert not os.path.lexists(aside)
    assert (root / "r01" / "work.txt").is_file() and (root / "r05" / "notes.txt").is_file()
    assert (root / "r06").is_dir()
    assert (root / review_scratch.SESSION_MARKER).read_text(encoding="utf-8").strip() == OWN


@pytest.mark.parametrize("lane", [False, True], ids=["round-start", "lane"])
@pytest.mark.parametrize("case", ["other-marker", "rename-fails", "name-taken-after-check"])
def test_a_begin_makes_a_fresh_root_when_no_own_aside_goes_back(tmp_path, capsys, monkeypatch, case, lane):
    """An aside whose own marker names another session is never renamed back, and
    an own aside whose rename fails stays where it is, as does one whose root name
    is taken after begin found it free where no native no-replace rename exists:
    each time begin makes a fresh root as before, and names an own aside left
    beside it, before a lane begin's 'recreated it empty' warning."""
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
    parent, root, aside = _own_aside(tmp_path, capsys)
    if case == "other-marker":
        (aside / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n", encoding="utf-8")
    else:
        def refuse(src, dst, dir_fd):
            raise PermissionError(errno.EACCES, "Permission denied", dst)

        def taken_after_the_check(src, dst, dir_fd):
            os.mkdir(dst, 0o700, dir_fd=dir_fd)  # another begin takes the name
            return False  # no native no-replace rename here

        monkeypatch.setattr(
            review_scratch, "_rename_noreplace_at", refuse if case == "rename-fails" else taken_after_the_check
        )
    later = time.time() + review_scratch.LEFTOVER_ACTIVE_SECONDS + HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    extra = ["--lane", "warm"] if lane else []
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02", *extra, "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert "begin renamed" not in err, err
    expected = [] if case == "other-marker" else [_own_aside_line(aside, root)]
    assert [line for line in err.splitlines() if "root moved" in line] == expected, err
    if lane and expected:
        recreated = next(line for line in err.splitlines() if "recreated it empty" in line)
        assert err.index(expected[0]) < err.index(recreated), err
    assert sorted(p.name for p in root.iterdir() if p.is_dir()) == ["r02"]
    assert (aside / "r01" / "work.txt").is_file()


def test_a_begin_refuses_when_a_sweep_takes_the_aside_it_was_renaming_back(tmp_path, capsys, monkeypatch):
    """An own aside unchanged past the hour that a sweep moves to its own aside name,
    and stamps, just as begin renames it back makes that rename fail: begin then
    refuses as for any recent aside, naming the sweep's aside, and makes no root."""
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
    parent, root, aside = _own_aside(tmp_path, capsys)
    later = time.time() + review_scratch.LEFTOVER_ACTIVE_SECONDS + HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    taken = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-434343-0badc0df"

    def taken_by_a_sweep(src, dst, dir_fd):
        os.rename(src, taken.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        os.utime(taken, (later, later))  # that sweep stamps its aside
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), src)

    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", taken_by_a_sweep)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02", "--min-free-gb", "0"
    )
    assert rc == review_scratch.REFUSED and out == "", err
    assert err.splitlines() == [
        f"review-scratch: refused: root moved aside by a sweep: {_q(root)} is at {_q(taken)}; the sweep may "
        "still be running, or may have died or failed; re-run begin once that path is gone or has been unchanged "
        f"for {review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h, when begin renames it back to {_q(root)} to keep "
        f"this session's rounds unless a sweep has discarded it first, or, if no sweep is running, rename it back "
        f"to {_q(root)} yourself"
    ], err
    assert not os.path.lexists(root)
    assert (taken / "r01" / "work.txt").is_file()


def test_begin_sweeps_a_stale_sibling_and_reports_it(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    root = parent / "pact-review-11111111"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert json.loads(out)["swept"] == [str(stale)]
    assert not stale.exists()
    assert (root / "r01" / "tmp").is_dir()


def test_begin_exit_is_unchanged_by_a_sweep_failure(tmp_path, capsys, monkeypatch):
    def failing_sweep(*_args, **_kwargs):
        return {
            "swept": [],
            "skipped": [],
            "failed": [{"path": "/x/pact-review-0a1b2c3d", "error": "boom"}],
        }

    monkeypatch.setattr(review_scratch, "sweep_parent", failing_sweep)
    root = make_root(tmp_path, "pact-review-11111111")  # 8 hex: begin skips the sweep for any other tag
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert json.loads(out)["swept"] == []
    assert 'sweep failed "/x/pact-review-0a1b2c3d": "boom"' in err
    assert (root / "r01" / "tmp").is_dir()

    def raising_sweep(*_args, **_kwargs):
        raise review_scratch.Refusal("parent gate")

    monkeypatch.setattr(review_scratch, "sweep_parent", raising_sweep)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r02", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert "sweep stopped: parent gate" in err
    assert (root / "r02" / "tmp").is_dir()


@pytest.mark.parametrize("command", ["begin", "end", "prune"])
def test_heartbeat_refreshes_the_marker(tmp_path, capsys, monkeypatch, command):
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    root = make_root(tmp_path)
    marker = root / review_scratch.SESSION_MARKER
    marker.write_text("test\n", encoding="utf-8")
    os.utime(marker, (1_000, 1_000))
    argv = {
        "begin": ("begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"),
        "end": ("end", "--root", str(root), "--label", "r01"),
        "prune": ("prune", "--root", str(root), "--keep", "1"),
    }[command]
    rc, _out, err = run(capsys, *argv)
    assert rc == 0, err
    assert marker.stat().st_mtime == NOW


def test_symlinked_marker_is_refused_by_the_heartbeat(tmp_path, capsys):
    root = make_root(tmp_path)
    target = tmp_path / "elsewhere"
    target.write_text("test\n", encoding="utf-8")
    os.utime(target, (1_000, 1_000))
    (root / review_scratch.SESSION_MARKER).symlink_to(target)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == review_scratch.REFUSED
    assert target.stat().st_mtime == 1_000


@pytest.mark.parametrize("command", ["end", "prune"])
def test_group_writable_round_is_deleted_inside_a_private_root(tmp_path, capsys, command):
    root = make_root(tmp_path)
    agent_round = make_round(root, "r01", files=("clone/f.txt",))
    os.chmod(agent_round, 0o775)
    argv = {
        "end": ("end", "--root", str(root), "--label", "r01"),
        "prune": ("prune", "--root", str(root), "--keep", "0"),
    }[command]
    rc, _out, err = run(capsys, *argv)
    assert rc == 0, err
    assert not agent_round.exists()


def test_keep_zero_keeps_a_marked_root_with_strays_and_removes_its_rounds(tmp_path, capsys):
    """A marked root is kept when it holds entries the tool does not make; its
    rounds still go, and so does its marker, so a later sweep keeps the root."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    make_round(root, "r01", files=("x.txt",))
    stray = root / "c7"
    stray.mkdir(mode=0o775)
    (stray / "y.txt").write_text("y", encoding="utf-8")
    (root / "loose.txt").write_text("z", encoding="utf-8")
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    assert err.splitlines() == [
        "review-scratch: prune keep=0 kept=- pruned=r01 skipped=- root=left",
        _prune_kept_root_line(real, "c7", "loose.txt"),
    ], err
    assert sorted(p.name for p in root.iterdir()) == ["c7", "loose.txt"]
    assert (stray / "y.txt").read_text(encoding="utf-8") == "y"


PRUNE_UNMARKED_TAIL = (
    "; it removed the session marker, so a later sweep keeps the root until this session marks it again (begin, end "
    "and a prune with --keep above 0 re-create the marker); remove it by hand once those entries are no longer needed"
)


def _prune_kept_root_line(real, *names, unmarked=True):
    """The warning prune --keep 0 prints for a root it keeps for entries it does not make;
    unmarked when nothing else kept the root, so prune removed its marker."""
    return (
        f"review-scratch: warning: prune kept root {_q(real)}: it holds entries that are not rounds or "
        f"review-scratch files: {', '.join(_q(os.path.join(real, name)) for name in names)}"
        + (PRUNE_UNMARKED_TAIL if unmarked else "")
    )


def test_keep_zero_keeps_an_unmarked_root_with_hand_made_entries(tmp_path, capsys):
    """A root with no session marker that holds a hand-made file and directory loses
    its rounds and the marker prune wrote, which it does not report as recreated:
    the root and the other entries stay, with root=left and one warning naming
    them; a re-run reports the same. A name
    that only starts like a round (r01-notes, r2.bak) is hand-made too."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    make_round(root, "r01", files=("x.txt",))
    (root / "notes").mkdir(mode=0o700)
    (root / "notes" / "a.txt").write_text("a", encoding="utf-8")
    (root / "b.md").write_text("b", encoding="utf-8")
    (root / "r01-notes").write_text("n", encoding="utf-8")
    (root / "r2.bak").mkdir(mode=0o700)
    (root / "r2.bak" / "keep.txt").write_text("k", encoding="utf-8")
    (root / review_scratch.SWEEP_CACHE).write_text("{}", encoding="utf-8")
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    assert err.splitlines() == [
        "review-scratch: prune keep=0 kept=- pruned=r01 skipped=- root=left",
        _prune_kept_root_line(real, "b.md", "notes", "r01-notes", "r2.bak"),
    ], err
    assert sorted(p.name for p in root.iterdir()) == ["b.md", "notes", "r01-notes", "r2.bak"]
    assert (root / "notes" / "a.txt").read_text(encoding="utf-8") == "a"
    assert (root / "b.md").read_text(encoding="utf-8") == "b"
    assert (root / "r01-notes").read_text(encoding="utf-8") == "n"
    assert (root / "r2.bak" / "keep.txt").read_text(encoding="utf-8") == "k"
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    assert err.splitlines() == [
        "review-scratch: prune keep=0 kept=- pruned=- skipped=- root=left",
        _prune_kept_root_line(real, "b.md", "notes", "r01-notes", "r2.bak"),
    ], err
    assert sorted(p.name for p in root.iterdir()) == ["b.md", "notes", "r01-notes", "r2.bak"]


def test_keep_zero_removes_a_root_holding_only_what_the_tool_makes(tmp_path, capsys):
    """A root holding only rounds, its marker, the sweep record file and its
    temporary file, and in a private root a file named like a round, is removed whole."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    make_round(root, "r01", files=("x.txt",))
    (root / review_scratch.SWEEP_CACHE).write_text("{}", encoding="utf-8")
    (root / f"{review_scratch.SWEEP_CACHE}.4242.tmp").write_text("{", encoding="utf-8")
    (root / "r05").write_text("stray", encoding="utf-8")
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    assert err.splitlines() == [
        "review-scratch: prune keep=0 kept=- pruned=r01 skipped=- root=removed",
        f"review-scratch: prune removed {_q(os.path.join(real, 'r05'))} (not a round)",
    ], err
    assert not root.exists()


@pytest.mark.parametrize("taken", ["name-gone", "other-directory"])
def test_keep_zero_reports_the_root_it_could_not_remove_truthfully(tmp_path, capsys, monkeypatch, taken):
    """prune --keep 0 reports root=removed only for the root it opened. When
    another session's sweep moved that root aside after prune emptied it, the
    name is gone: root=gone, exit 0, a warning, and the emptied directory left
    aside for that sweep. Another directory at the name is left alone:
    root=left, exit 4, 'root changed before removal'."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    make_round(root, "r01", files=("x.txt",))
    aside = tmp_path / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-0badc0de"
    real_rmdir_root = review_scratch.rmdir_root

    def swept_first(root_real, root_st):
        os.rename(root_real, aside)
        if taken == "other-directory":
            os.mkdir(root_real, 0o700)
        return real_rmdir_root(root_real, root_st)

    monkeypatch.setattr(review_scratch, "rmdir_root", swept_first)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    lines = err.splitlines()
    assert "root=removed" not in err, err
    assert aside.is_dir() and list(aside.iterdir()) == [], "prune touched the emptied aside"
    if taken == "name-gone":
        assert rc == 0, err
        assert lines == [
            "review-scratch: prune keep=0 kept=- pruned=r01 skipped=- root=gone",
            f"review-scratch: warning: root {_q(real)} was moved aside during the prune (another session's sweep); "
            "its emptied directory is left for that sweep to remove",
        ], err
    else:
        assert rc == review_scratch.DELETE_FAILED, err
        assert lines[0] == (
            "review-scratch: prune keep=0 kept=- pruned=r01 skipped=- root=left; "
            f"failed={_q(real)}: {_q('root changed before removal')}"
        ), err
        trigger = _peer_review_trigger('failed="<path>": "<error>"', path=str(real), error="root changed before removal")
        assert lines[0].endswith(f"; {trigger}"), err
        assert os.path.isdir(real) and os.listdir(real) == [], "prune removed or filled the other directory"


def test_keep_zero_leaves_out_the_marker_clause_for_a_kept_root_a_sweep_moved_aside(tmp_path, capsys, monkeypatch):
    """A root kept for a hand-made entry that another session's sweep moves aside
    during the prune reports root=gone: its 'prune kept root' warning ends at the
    path list, without the marker clause, and the moved-aside line follows."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    make_round(root, "r01", files=("x.txt",))
    (root / "notes.txt").write_text("n", encoding="utf-8")
    aside = tmp_path / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-0badc0de"
    real_remove = review_scratch.safe_remove_at

    def remove_then_move_the_root(parent_fd, name, display_path, warnings):
        failures = real_remove(parent_fd, name, display_path, warnings)
        if name == "r01":
            os.rename(real, aside)
        return failures

    monkeypatch.setattr(review_scratch, "safe_remove_at", remove_then_move_the_root)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    assert err.splitlines() == [
        "review-scratch: prune keep=0 kept=- pruned=r01 skipped=- root=gone",
        _prune_kept_root_line(real, "notes.txt", unmarked=False),
        f"review-scratch: warning: root {_q(real)} was moved aside during the prune (another session's sweep) "
        "with what this prune left in it; that sweep judges it",
    ], err
    assert sorted(os.listdir(aside)) == ["notes.txt"]


def test_the_sweep_deletes_an_aside_emptied_before_its_re_check(tmp_path, capsys, monkeypatch):
    """A root the sweep moved aside as stale and that its own session emptied
    before the re-check (its prune --keep 0 ran meanwhile) is deleted, not
    renamed back and kept for good."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt",))
    real_judge = review_scratch.judge_liveness_fd

    def judge(fd, display, *args, **kwargs):
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX):
            for child in os.listdir(display):  # its session's prune empties it meanwhile
                path = os.path.join(display, child)
                if os.path.isdir(path):
                    shutil.rmtree(path)
                else:
                    os.unlink(path)
        return real_judge(fd, display, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(stale)], payload
    assert sorted(p.name for p in parent.iterdir()) == [], "the emptied aside was kept or renamed back"


def test_an_error_checking_an_emptied_aside_keeps_the_root(tmp_path, capsys, monkeypatch):
    """An error while the re-check asks whether an emptied aside is empty keeps the
    root: it is renamed back, reported as a re-check error and judged again by a
    later sweep, never deleted on a guess."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt",))
    real_judge = review_scratch.judge_liveness_fd

    def judge(fd, display, *args, **kwargs):
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX):
            shutil.rmtree(os.path.join(display, "r01"))  # its session's prune empties it meanwhile
            os.unlink(os.path.join(display, review_scratch.SESSION_MARKER))
        return real_judge(fd, display, *args, **kwargs)

    def is_empty_fails(fd):
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    monkeypatch.setattr(review_scratch, "_is_empty_dir", is_empty_fails)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [], payload
    assert sorted(p.name for p in parent.iterdir()) == [stale.name], "the aside was not renamed back"
    reason = _reasons(payload)[stale.name]
    assert reason.startswith("cannot judge after rename: "), payload
    assert reason.endswith(": [Errno 24] Too many open files"), payload
    assert [line for line in err.splitlines() if "Too many open files" in line] == [
        f"review-scratch: sweep parent={_q(parent)} orphan_hours=96 dry_run=no swept=- "
        f"skipped={json.dumps(stale.name)}({json.dumps(reason, ensure_ascii=False)}) failed=-",
        _again_line(stale, reason),
    ], err


def test_a_begin_holding_a_root_the_sweep_deleted_as_an_empty_aside_refuses(tmp_path, capsys, monkeypatch):
    """A begin that opened its root before a sweep moved it aside, found it
    empty and deleted it refuses as root moved and writes no round anywhere."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    root.mkdir(mode=0o700)
    real = os.path.realpath(root)
    real_check = review_scratch.check_dir_safety_fd

    def deleted_after_the_open(fd, role, display_path):
        real_check(fd, role, display_path)
        if os.fspath(display_path) == real and os.path.isdir(real):
            aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-424242-0badc0de"
            os.rename(real, aside)  # another session's sweep moves it, finds it empty and deletes it
            for child in os.listdir(aside):
                os.unlink(aside / child)
            os.rmdir(aside)

    monkeypatch.setattr(review_scratch, "check_dir_safety_fd", deleted_after_the_open)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert (rc, out) == (review_scratch.REFUSED, ""), err
    assert "root moved" in err, err
    assert sorted(p.name for p in parent.iterdir()) == [], "begin made a round or a root after its root was deleted"


def test_keep_zero_names_each_non_round_entry_it_removes(tmp_path, capsys):
    """prune --keep 0 names each entry it removes that is not a round (a file named
    like a round in a private root), by its full path, after the summary line; the
    rounds, the sweep cache and a sweep's leftover cache temporary file
    (SWEEP_CACHE.<pid>.tmp) are removed with no such line. Every other entry,
    another name of the sweep cache's shape ending in .tmp included, is kept with
    the root, and named in one warning in name order; the marker goes."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    make_round(root, "r01", files=("x.txt",))
    stray = root / "c7"
    stray.mkdir(mode=0o700)
    (stray / "y.txt").write_text("y", encoding="utf-8")
    (root / "loose.txt").write_text("z", encoding="utf-8")
    (root / "r7").write_text("stray", encoding="utf-8")  # named like a round, but a file
    (root / review_scratch.SWEEP_CACHE).write_text("{}", encoding="utf-8")  # the helper's own file
    # A sweep killed while writing the cache leaves its temporary file: the helper's own too.
    (root / f"{review_scratch.SWEEP_CACHE}.4242.tmp").write_text("{", encoding="utf-8")
    # Only the sweep's own SWEEP_CACHE.<pid>.tmp name is its file; others of that shape are not.
    lookalikes = sorted(
        f"{review_scratch.SWEEP_CACHE}.{middle}.tmp" for middle in ("notes", "12a", "", "4242.x", "4242.tmp.old")
    )
    for name in lookalikes:
        (root / name).write_text("{", encoding="utf-8")
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    kept = sorted([*lookalikes, "c7", "loose.txt"])
    assert err.splitlines() == [
        "review-scratch: prune keep=0 kept=- pruned=r01 skipped=- root=left",
        f"review-scratch: prune removed {_q(os.path.join(real, 'r7'))} (not a round)",
        _prune_kept_root_line(real, *kept),
    ]
    assert sorted(p.name for p in root.iterdir()) == kept


def test_keep_zero_names_removed_entries_before_its_warnings(tmp_path, capsys):
    """The removed-entry lines come right after the summary line, before any warning."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / "r7").write_text("stray", encoding="utf-8")  # named like a round, removed in a private root
    (root / "loose.txt").write_text("z", encoding="utf-8")  # a hand-made entry: kept, with a warning
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    lines = err.splitlines()
    assert lines[0].startswith("review-scratch: prune keep=0 ") and "root=left" in lines[0], err
    assert lines[1] == f"review-scratch: prune removed {_q(os.path.join(real, 'r7'))} (not a round)", err
    assert len(lines) > 2 and "prune removed" not in " ".join(lines[2:]), err
    assert lines[-1] == _prune_kept_root_line(real, "loose.txt"), err


TOOL_FILE_NAMES = pytest.mark.parametrize(
    "name", [review_scratch.SWEEP_CACHE, f"{review_scratch.SWEEP_CACHE}.77.tmp"], ids=["record", "record-tmp"]
)


@TOOL_FILE_NAMES
def test_keep_zero_keeps_a_non_empty_directory_at_a_tool_file_name(tmp_path, capsys, name):
    """The tool makes only files at its record names, so a non-empty directory there
    is hand-made: it is kept, named in the kept-root warning, and keeps the root."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    make_round(root, "r01", files=("x.txt",))
    (root / name).mkdir(mode=0o700)
    (root / name / "keep.txt").write_text("k", encoding="utf-8")
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    assert err.splitlines() == [
        "review-scratch: prune keep=0 kept=- pruned=r01 skipped=- root=left",
        _prune_kept_root_line(real, name),
    ], err
    assert sorted(p.name for p in root.iterdir()) == [name]
    assert (root / name / "keep.txt").read_text(encoding="utf-8") == "k"


@TOOL_FILE_NAMES
def test_keep_zero_removes_an_empty_directory_at_a_tool_file_name(tmp_path, capsys, name):
    """An empty directory at a record name holds nothing to keep: it goes with the
    rounds and the marker, and so does the root. (A file at those names goes too:
    test_keep_zero_removes_a_root_holding_only_what_the_tool_makes.)"""
    root = make_root(tmp_path)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    make_round(root, "r01", files=("x.txt",))
    (root / name).mkdir(mode=0o700)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    assert err.splitlines() == ["review-scratch: prune keep=0 kept=- pruned=r01 skipped=- root=removed"], err
    assert not root.exists()


def test_keep_zero_names_an_empty_tool_named_directory_it_failed_to_remove(tmp_path, capsys, monkeypatch):
    """An rmdir at a record name that fails for any reason but the directory holding
    something is a failure: named in failed=, keeping the root and its marker."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    (root / review_scratch.SWEEP_CACHE).mkdir(mode=0o700)
    real_rmdir = os.rmdir
    tried = []

    def rmdir(path, *args, **kwargs):
        if path == review_scratch.SWEEP_CACHE and kwargs.get("dir_fd") is not None:
            tried.append(path)
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "rmdir", rmdir)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert tried, "the injected failure never ran"
    assert rc == review_scratch.DELETE_FAILED, err
    assert f"failed={_q(os.path.join(real, review_scratch.SWEEP_CACHE))}" in err and " root=left" in err, err
    assert "prune kept root" not in err and "Directory not empty" not in err, err
    assert (root / review_scratch.SESSION_MARKER).is_file() and (root / review_scratch.SWEEP_CACHE).is_dir()


def test_keep_zero_unmarks_a_root_kept_for_hand_made_entries_so_a_later_sweep_keeps_it(
    tmp_path, capsys, clock
):
    """A root prune keeps only for hand-made entries loses its marker, so another
    session's sweep run past the orphan age keeps it as no-marker instead of
    deleting it whole."""
    parent = sweep_parent_dir(tmp_path)
    tag = "0a1b2c3d"
    root = make_session_root(parent, tag, age_hours=200, files=("r01/lane/f.txt", "notes/a.txt"))
    real = os.path.realpath(root)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--session", tag, "--keep", "0")
    assert rc == 0, err
    assert err.splitlines() == [
        "review-scratch: prune keep=0 kept=- pruned=r01 skipped=- root=left",
        _prune_kept_root_line(real, "notes"),
    ], err
    assert sorted(p.name for p in root.iterdir()) == ["notes"]
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [], err
    assert _reasons(payload)[root.name] == "no-marker", payload
    assert (root / "notes" / "a.txt").read_text(encoding="utf-8") == "x"


def test_keep_zero_keeps_the_marker_when_an_unsafe_child_keeps_the_root(tmp_path, capsys):
    """A child prune will not remove keeps the root and its marker, so the warning
    for the hand-made entries beside it says nothing about the marker."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    (root / "r09").write_text("stray", encoding="utf-8")  # a file named like a round
    (root / "b.md").write_text("b", encoding="utf-8")
    os.chmod(root, 0o755)  # not private: the round-named file is left with a warning
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    lines = err.splitlines()
    assert lines[0] == "review-scratch: prune keep=0 kept=- pruned=- skipped=r09 root=left", err
    assert _prune_kept_root_line(real, "b.md", unmarked=False) in lines, err
    assert sorted(p.name for p in root.iterdir()) == [review_scratch.SESSION_MARKER, "b.md", "r09"]


def test_keep_zero_keeps_the_marker_when_a_failure_keeps_the_root(tmp_path, capsys, monkeypatch):
    """A deletion that fails keeps the root and its marker, so the warning for the
    hand-made entries beside it says nothing about the marker."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    (root / "r7").write_text("stray", encoding="utf-8")  # removed in a private root, here it fails
    (root / "b.md").write_text("b", encoding="utf-8")
    real_unlink = os.unlink

    def unlink(path, *args, **kwargs):
        if path == "r7":
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", unlink)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == review_scratch.DELETE_FAILED, err
    assert f"failed={_q(os.path.join(real, 'r7'))}" in err, err
    assert _prune_kept_root_line(real, "b.md", unmarked=False) in err.splitlines(), err
    assert sorted(p.name for p in root.iterdir()) == [review_scratch.SESSION_MARKER, "b.md", "r7"]

@pytest.mark.parametrize("failing", ["r7", "r8"], ids=["first", "last"])
def test_keep_zero_names_no_entry_it_failed_to_remove(tmp_path, capsys, monkeypatch, failing):
    """An entry whose removal fails is reported as a failure, never as removed;
    the other entries are still named. Only a file named like a round in a private
    root is named as removed, so both are such files."""
    root = make_root(tmp_path)
    real = os.path.realpath(root)
    (root / "r7").write_text("y", encoding="utf-8")
    (root / "r8").write_text("z", encoding="utf-8")
    real_unlink = os.unlink

    def unlink(path, *args, **kwargs):
        if path == failing:
            raise PermissionError(13, "Permission denied", path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", unlink)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == review_scratch.DELETE_FAILED, err
    other = "r8" if failing == "r7" else "r7"
    named = [line for line in err.splitlines() if "prune removed" in line]
    assert named == [f"review-scratch: prune removed {_q(os.path.join(real, other))} (not a round)"], err
    assert (root / failing).exists()


@pytest.mark.parametrize("fresh", ["readable", pytest.param("unreadable", marks=needs_non_root)])
def test_prune_lists_the_root_it_opened_when_the_root_is_swapped_before_its_listing(
    tmp_path, capsys, monkeypatch, fresh
):
    """A root moved aside and replaced by a fresh one between prune's open and its
    listing: prune lists, checks and prunes the directory it opened, so the fresh
    root's rounds are all kept and none of its names is removed inside the moved
    root; a fresh root that cannot be read (mode 000) changes nothing, since no
    check reads a round through the root's path."""
    root = make_root(tmp_path)
    make_round(root, "r02", mtime=2_000)
    make_round(root, "r03", mtime=3_000)
    moved = tmp_path / "moved-aside"
    real_private, swapped = review_scratch.root_is_private, []

    def swapping_private(root_fd):
        # After prune's open and before its listing, whichever way the listing reads.
        if not swapped:
            swapped.append(root_fd)
            os.rename(root, moved)  # a sweep moves the root aside
            root.mkdir(mode=0o700)  # and its session's begin makes a fresh one
            for label, mtime in (("r07", 7_000), ("r08", 8_000), ("r09", 9_000)):
                make_round(root, label, mtime=mtime)
            if fresh == "unreadable":
                os.chmod(root, 0o000)
        return real_private(root_fd)

    monkeypatch.setattr(review_scratch, "root_is_private", swapping_private)
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    os.chmod(root, 0o700)
    assert swapped, "prune never checked whether the root it opened is private"
    assert rc == 0, err
    rounds = [name for name in sorted(os.listdir(moved)) if name != review_scratch.SESSION_MARKER]
    assert rounds == ["r03"], rounds
    assert sorted(os.listdir(root)) == ["r07", "r08", "r09"], sorted(os.listdir(root))
    assert "kept=r03 pruned=r02" in out + err, (out, err)


def test_prune_keep_0_keeps_an_unsafe_round_made_after_its_scan_when_the_root_is_swapped(
    tmp_path, capsys, monkeypatch
):
    """A round open to group/other that appears in the opened root after prune's scan,
    with the root's path swapped for a fresh directory before the children pass: the
    pass checks the round through the root it opened, so the round is kept with the
    unsafe warning rather than read as vanished and removed with its contents."""
    root = make_root(tmp_path)
    os.chmod(root, 0o755)  # not private, so a group/other-writable round is unsafe
    moved = tmp_path / "moved-aside"
    shown = _q(os.path.join(os.path.realpath(root), "r07"))
    real_children, swapped = review_scratch.prune_root_children, []

    def swapping_children(root_fd, *args, **kwargs):
        if not swapped:
            swapped.append(root_fd)
            late = root / "r07"
            late.mkdir()
            os.chmod(late, 0o777)
            (late / "other-users-file").write_text("x")
            os.rename(root, moved)  # a sweep moves the root aside
            root.mkdir(mode=0o700)  # and its session's begin makes a fresh one
        return real_children(root_fd, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "prune_root_children", swapping_children)
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert swapped, "prune --keep 0 never ran its children pass"
    assert (moved / "r07" / "other-users-file").exists(), (rc, out, err)
    assert (
        f"review-scratch: warning: skipped {shown}: "
        "not owned by the current user or group/other-writable"
    ) in err, err
    assert "(not a round)" not in err, err
    assert os.listdir(root) == [], os.listdir(root)


def _swap_root_away_and_back(monkeypatch, root, away, at):
    """Rename root to away on the first call to the review_scratch function named at,
    and back when begin next checks that its path still names the root it opened."""
    moved = []
    real_at, real_ensure = getattr(review_scratch, at), review_scratch.ensure_root_at_path

    def swapping(*args, **kwargs):
        if not moved:
            moved.append(at)
            os.rename(root, away)
        return real_at(*args, **kwargs)

    def ensure(*args, **kwargs):
        if moved and not root.exists():
            os.rename(away, root)
        return real_ensure(*args, **kwargs)

    monkeypatch.setattr(review_scratch, at, swapping)
    monkeypatch.setattr(review_scratch, "ensure_root_at_path", ensure)
    return moved


def test_begin_keeps_an_unsafe_older_round_when_the_root_is_moved_aside_and_back_during_its_checks(
    tmp_path, capsys, monkeypatch
):
    """An older round open to group/other, with the root moved aside while begin
    judges it and back before begin checks its path: the round is judged in the
    root begin holds open, so it is skipped with the unsafe warning, not read as
    vanished and pruned with its contents."""
    root = make_root(tmp_path)
    for label in ("r01", "r02"):
        rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", label, "--min-free-gb", "0")
        assert rc == 0, err
    os.chmod(root, 0o755)  # not private, so a group/other-writable round is unsafe
    loose = root / "r01"
    os.chmod(loose, 0o777)
    (loose / "keep.txt").write_text("x")
    older = os.stat(root / "r02").st_mtime - 100
    os.utime(loose, (older, older))
    moved = _swap_root_away_and_back(monkeypatch, root, tmp_path / "away", "dir_unsafe_reason")
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r03", "--min-free-gb", "0")
    assert moved, "begin never judged a round other than its target"
    assert rc == 0, err
    assert (loose / "keep.txt").exists(), err
    assert (
        f"review-scratch: warning: skipped {_q(os.path.join(os.path.realpath(root), 'r01'))}: "
        "not owned by the current user or group/other-writable"
    ) in err, err


def test_begin_refuses_an_unsafe_target_round_when_the_root_is_moved_aside_and_back_during_its_checks(
    tmp_path, capsys, monkeypatch
):
    """The target round open to group/other, with the root moved aside while begin
    reads it and back before begin checks its path: begin reads and checks the
    round in the root it holds open, so it refuses (exit 2) and leaves the round's
    mode alone, rather than reading it as absent and repairing it."""
    root = make_root(tmp_path)
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r03", "--min-free-gb", "0")
    assert rc == 0, err
    os.chmod(root, 0o755)  # not private, so a group/other-writable round is unsafe
    os.chmod(root / "r03", 0o777)
    (root / "r03" / "keep.txt").write_text("x")
    away = tmp_path / "away"
    moved = []
    real_state, real_state_at = review_scratch.path_state, review_scratch.path_state_at
    real_ensure = review_scratch.ensure_root_at_path

    def reading(name, call, *args):
        if name == "r03" and not moved:
            moved.append(name)
            os.rename(root, away)
        return call(*args)

    monkeypatch.setattr(review_scratch, "path_state", lambda path: reading(os.path.basename(path), real_state, path))
    monkeypatch.setattr(
        review_scratch, "path_state_at", lambda fd, name, shown: reading(name, real_state_at, fd, name, shown)
    )

    def ensure(*args, **kwargs):
        if moved and not root.exists():
            os.rename(away, root)
        return real_ensure(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "ensure_root_at_path", ensure)
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r03", "--min-free-gb", "0")
    assert moved, "begin never read its target round"
    assert rc == 2, err
    shown = _q(os.path.join(os.path.realpath(root), "r03"))
    assert f"round must be owned by the current user with no group/other write bit: {shown}" in err, err
    held = away if away.exists() else root
    assert stat.S_IMODE(os.stat(held / "r03").st_mode) == 0o777, err
    assert (held / "r03" / "keep.txt").exists(), err


def test_end_refuses_an_unsafe_round_when_the_root_is_moved_aside_after_reading_it(tmp_path, capsys, monkeypatch):
    """The ended round open to group/other, with the root moved aside right after end
    reads the round: end checks the round in the root it holds open, so it refuses
    (exit 2) and keeps it, rather than reading it as gone and removing it."""
    root = make_root(tmp_path)
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0")
    assert rc == 0, err
    os.chmod(root, 0o755)  # not private, so a group/other-writable round is unsafe
    os.chmod(root / "r01", 0o777)
    (root / "r01" / "keep.txt").write_text("x")
    away = tmp_path / "away"
    real_state_at, moved = review_scratch.path_state_at, []

    def reading(fd, name, shown):
        state = real_state_at(fd, name, shown)
        if name == "r01" and not moved:
            moved.append(name)
            os.rename(root, away)
        return state

    monkeypatch.setattr(review_scratch, "path_state_at", reading)
    rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r01")
    assert moved, "end never read its round"
    assert rc == 2, err
    shown = _q(os.path.join(os.path.realpath(root), "r01"))
    assert f"round must be owned by the current user with no group/other write bit: {shown}" in err, err
    assert (away / "r01" / "keep.txt").exists(), err


def test_keep_zero_names_a_round_made_after_its_scan_it_failed_to_remove(tmp_path, capsys, monkeypatch):
    """A round made after prune's scan reaches the children pass, not the rounds
    loop; a failure to remove it is named in failed= and keeps the root and its
    marker, never reported as the root's 'Directory not empty'."""
    real_remove, real_scan = review_scratch.safe_remove_at, review_scratch.scan_rounds
    root = make_root(tmp_path)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    late = root / "r09"

    def scan_rounds(*args, **kwargs):
        found = real_scan(*args, **kwargs)
        make_round(root, "r09", files=("x.txt",))  # a begin made it after the scan
        return found

    def safe_remove_at(parent_fd, name, path, warnings):
        if name == "r09":
            return [(path, "PermissionError: [Errno 13] Permission denied")]
        return real_remove(parent_fd, name, path, warnings)

    monkeypatch.setattr(review_scratch, "scan_rounds", scan_rounds)
    monkeypatch.setattr(review_scratch, "safe_remove_at", safe_remove_at)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    real = os.path.realpath(root)
    assert rc == review_scratch.DELETE_FAILED, err
    assert f"failed={_q(os.path.join(real, 'r09'))}" in err and " root=left" in err, err
    assert "Directory not empty" not in err, err
    assert (late / "x.txt").exists() and (root / review_scratch.SESSION_MARKER).is_file()


def test_keep_zero_never_names_a_round_its_retry_removed(tmp_path, capsys, monkeypatch):
    """A round the main loop failed to remove and the children pass then
    removed is a round, so it gets no 'prune removed' line."""
    root = make_root(tmp_path)
    make_round(root, "r01", files=("x.txt",))
    (root / "r7").write_text("z", encoding="utf-8")  # named like a round in a private root: removed and named
    real_remove = review_scratch.safe_remove_at
    calls = []

    def safe_remove_at(parent_fd, name, path, warnings):
        calls.append(name)
        if calls.count("r01") == 1 and name == "r01":
            return [(path, "PermissionError: [Errno 13] Permission denied")]
        return real_remove(parent_fd, name, path, warnings)

    monkeypatch.setattr(review_scratch, "safe_remove_at", safe_remove_at)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert calls.count("r01") == 2, calls  # failed once, then retried
    assert rc == review_scratch.OK, err
    assert not root.exists()
    real = os.path.realpath(root)
    assert [line for line in err.splitlines() if "prune removed" in line] == [
        f"review-scratch: prune removed {_q(os.path.join(real, 'r7'))} (not a round)"
    ], err


def test_keep_one_names_no_entry_as_removed(tmp_path, capsys):
    """Only --keep 0 removes entries that are not rounds, so only it names them."""
    root = make_root(tmp_path)
    make_round(root, "r01", mtime=1_000)
    make_round(root, "r02", mtime=2_000)
    (root / "loose.txt").write_text("z", encoding="utf-8")
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 0, err
    assert "prune removed" not in err, err
    assert (root / "loose.txt").is_file()


def test_keep_zero_leaves_a_root_holding_an_unsafe_child(tmp_path, capsys):
    root = make_root(tmp_path)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (root / "r5").symlink_to(foreign, target_is_directory=True)
    os.chmod(root, 0o755)  # not private: a round-named non-directory is left alone
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0
    assert "root=left" in err
    assert (root / "r5").is_symlink()
    assert (root / review_scratch.SESSION_MARKER).is_file()


def test_recreated_marker_survives_a_failed_time_update(tmp_path, capsys, monkeypatch):
    """A utime failure after a full write warns and keeps the new marker."""
    root = make_root(tmp_path)

    def failing_utime(*_args, **_kwargs):
        raise OSError(errno.EROFS, "read-only")

    monkeypatch.setattr(review_scratch.os, "utime", failing_utime)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 0, err
    assert "cannot refresh session marker" in err
    marker = root / review_scratch.SESSION_MARKER
    assert marker.read_text(encoding="utf-8").strip() == "test"


def test_sweep_example_keeps_the_tmpdir_expansion(capsys):
    """The pasteable sweep example must expand TMPDIR; without the dollar sign
    the parent is a relative path and the pasted command exits 2."""
    assert '--parent "${TMPDIR:-/tmp}"' in review_scratch.EXAMPLES["sweep"]
    with pytest.raises(SystemExit) as exc:
        review_scratch.main(["sweep", "--help"])
    assert exc.value.code == 0
    assert '"${TMPDIR:-/tmp}"' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        review_scratch.main(["sweep", "--session", "3f2a9c1e"])
    assert '--parent "${TMPDIR:-/tmp}"' in capsys.readouterr().err


def test_exit3_begin_always_reports_the_sweep(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    fresh = make_session_root(parent, "22222222", age_hours=1)
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(free=5 * 1024 ** 3),
    )
    root = parent / "pact-review-11111111"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "15"
    )
    assert rc == 3
    assert out == ""
    assert "review-scratch: sweep parent=" in err
    assert '"pact-review-22222222"("live: ' in err
    assert fresh.is_dir()


def test_sweep_ignores_hardlinked_entries_when_judging(tmp_path, capsys, monkeypatch):
    """A git clone's objects share an inode with the source repo, whose use keeps
    freshening it; a hardlinked entry must never make a dead root look live."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    outside = tmp_path / "source-object"
    outside.write_text("shared object", encoding="utf-8")
    linked = stale / "r01" / "lane" / "clone-object"
    os.link(outside, linked)
    os.utime(outside, (NOW, NOW))  # fresh, and the same inode as the linked entry
    rc, out, err = run(capsys, "sweep", "--session", "11111111", "--parent", str(parent))
    assert rc == 0, err
    assert json.loads(out)["swept"] == [str(stale)]
    assert not stale.exists()
    assert outside.read_text(encoding="utf-8") == "shared object"
    assert outside.stat().st_nlink == 1


# ---------------------------------------------------------------------------
# Test-phase sweep arms: the liveness rule, the candidate and parent gates,
# the rename/re-check/rename-back sequence, leftovers, begin ordering, mode
# relaxation and isolation. Every arm asserts which paths exist afterwards,
# and every refusal arm has a stale root removed in the same run as its
# positive control, so "nothing was deleted" cannot pass for "the gate held".
# ---------------------------------------------------------------------------

OWN = "11111111"


def _sweep(capsys, parent, *extra, session=OWN):
    rc, out, err = run(
        capsys, "sweep", "--session", session, "--parent", str(parent), *extra
    )
    # No JSON (a refusal or usage error) reads as an empty payload.
    payload = json.loads(out) if out.strip() else {}
    return rc, payload, err


def _reasons(payload):
    return {os.path.basename(item["path"]): item["reason"] for item in payload["skipped"]}


def _age(path, hours):
    stamp = NOW - hours * HOUR
    os.utime(path, (stamp, stamp), follow_symlinks=False)


def _tree(parent):
    """Every path under parent with its lstat mtime, for unchanged-tree checks."""
    listing = []
    for dirpath, dirnames, filenames in os.walk(parent):
        for name in sorted(dirnames + filenames):
            path = os.path.join(dirpath, name)
            listing.append((os.path.relpath(path, parent), os.lstat(path).st_mtime))
    return sorted(listing)


def _fake_stat(st, **overrides):
    fields = {
        name: getattr(st, name)
        for name in (
            "st_mode", "st_ino", "st_dev", "st_uid", "st_gid", "st_size", "st_mtime", "st_ctime",
            "st_mtime_ns", "st_ctime_ns",
        )
    }
    fields.update(overrides)
    return types.SimpleNamespace(**fields)


def _patch_stat_for_name(monkeypatch, name, **overrides):
    """Report overridden fields for one dir_fd-relative name, where the code reads them."""
    real_stat = os.stat

    def patched(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if kwargs.get("dir_fd") is not None and os.fspath(path) == name:
            return _fake_stat(st, **overrides)
        return st

    monkeypatch.setattr(review_scratch.os, "stat", patched)


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)


def test_isolation_fixture_points_temp_at_tmp_path(tmp_path):
    """Criterion 5: no arm can reach the real temp directory by default."""
    assert os.environ["TMPDIR"] == str(tmp_path)
    assert tempfile.gettempdir() == str(tmp_path)
    assert "PACT_REVIEW_ORPHAN_HOURS" not in os.environ


def test_sweep_without_parent_touches_nothing(tmp_path, capsys, clock):
    """A missing --parent never falls back to TMPDIR: the stale root planted in
    TMPDIR (tmp_path here) survives the usage error."""
    stale = make_session_root(tmp_path, "0a1b2c3d", age_hours=200)
    with pytest.raises(SystemExit) as exc:
        review_scratch.main(["sweep", "--session", OWN])
    assert exc.value.code == review_scratch.USAGE
    assert stale.is_dir()


def test_sweep_keeps_a_stale_root_with_one_fresh_file_deep_in_a_lane(
    tmp_path, capsys, clock
):
    parent = sweep_parent_dir(tmp_path)
    deep = make_session_root(
        parent, "0a1b2c3d", age_hours=200,
        files=("r01/lane/a/b/c/old.txt", "r01/lane/a/b/c/d/new.txt"),
    )
    _age(deep / "r01/lane/a/b/c/d/new.txt", 1)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert deep.is_dir() and (deep / "r01/lane/a/b/c/d/new.txt").is_file()
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>").startswith("live: ")
    assert payload["swept"] == [str(control)]
    assert not control.exists()


@pytest.mark.parametrize(
    "age_seconds, kept",
    [
        (96 * HOUR - 1, True),
        (96 * HOUR, True),
        (96 * HOUR + 1, False),
    ],
)
def test_sweep_threshold_boundary(tmp_path, capsys, clock, age_seconds, kept):
    """An entry exactly at the orphan age still counts as live (mtime >= now - age)."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d")
    stamp = NOW - age_seconds
    for path in (root / review_scratch.SESSION_MARKER, root / "r01/lane/f.txt"):
        os.utime(path, (stamp, stamp))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert root.is_dir() is kept
    assert (payload["swept"] == []) is kept


def test_sweep_skips_a_symlinked_root_and_never_touches_its_target(
    tmp_path, capsys, clock
):
    parent = sweep_parent_dir(tmp_path)
    target = make_session_root(tmp_path, "0a1b2c3d", age_hours=200)
    link = parent / "pact-review-0a1b2c3d"
    link.symlink_to(target, target_is_directory=True)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>") == "symlink"
    assert link.is_symlink()
    assert (target / "r01/lane/f.txt").is_file()
    assert not control.exists()


def test_sweep_skips_a_foreign_owned_root(tmp_path, capsys, clock, monkeypatch):
    """The owner is read from the candidate's lstat; it is reported as another uid there."""
    parent = sweep_parent_dir(tmp_path)
    foreign = make_session_root(parent, "0a1b2c3d", age_hours=200)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    _patch_stat_for_name(monkeypatch, foreign.name, st_uid=os.geteuid() + 1)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>") == "foreign owner"
    assert (foreign / "r01/lane/f.txt").is_file()
    assert not control.exists()


def test_sweep_skips_a_foreign_owned_root_seen_only_after_open(
    tmp_path, capsys, clock, monkeypatch
):
    """The gate is re-applied to the pinned descriptor's fstat, not only to the lstat."""
    parent = sweep_parent_dir(tmp_path)
    foreign = make_session_root(parent, "0a1b2c3d", age_hours=200)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    foreign_ino = os.lstat(foreign).st_ino
    real_fstat = os.fstat

    def patched_fstat(fd):
        st = real_fstat(fd)
        if st.st_ino == foreign_ino:
            return _fake_stat(st, st_uid=os.geteuid() + 1)
        return st

    monkeypatch.setattr(review_scratch.os, "fstat", patched_fstat)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>") == "foreign owner"
    assert (foreign / "r01/lane/f.txt").is_file()
    assert not control.exists()


def test_an_fstat_error_on_a_candidate_keeps_it_unjudged_and_uncached(tmp_path, capsys, clock, monkeypatch):
    """An OSError from fstat on a candidate the sweep has just opened
    keeps that root with a "sweep kept ... without judging it" line, exit 0, not
    a traceback; it is not cached, so the next sweep judges the root again."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_open, real_fstat = os.open, os.fstat
    opened = []

    def recording_open(path, *args, **kwargs):
        fd = real_open(path, *args, **kwargs)
        if path == root.name and kwargs.get("dir_fd") is not None:
            opened.append(fd)
        return fd

    def failing_fstat(fd):
        if fd in opened:
            raise OSError(errno.EIO, "Input/output error")
        return real_fstat(fd)

    monkeypatch.setattr(review_scratch.os, "open", recording_open)
    monkeypatch.setattr(review_scratch.os, "fstat", failing_fstat)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    reason = f"cannot judge: {_q(root)}: [Errno 5] Input/output error"
    assert _reasons(payload)[root.name] == reason
    assert _kept_line(root, reason) in err, err
    assert root.is_dir()
    monkeypatch.setattr(review_scratch.os, "fstat", real_fstat)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)], "a transient fstat error was cached"


def _again_line(path, reason):
    """The line the sweep writes for a root kept for a one-off error, which it does not record."""
    return (
        f"review-scratch: warning: sweep kept {_q(path)} without judging it: {reason}; "
        "not recorded, so a later sweep judges it again"
    )


def _kept_line(path, reason):
    """The line the sweep writes for a root it keeps without a verdict."""
    return (
        f"review-scratch: warning: sweep kept {_q(path)} without judging it: {reason}; "
        "remove it by hand once its session is dead\n"
    )


def _mismatch_kept_line(path, reason, marker):
    """The line for a root kept because its marker names another session, which it names."""
    return (
        f"review-scratch: warning: sweep kept {_q(path)} without judging it: {reason}; "
        f"its marker names session {_q(marker)}; remove it by hand once that session is dead\n"
    )


def test_sweep_skips_a_group_writable_root(tmp_path, capsys, clock):
    parent = sweep_parent_dir(tmp_path)
    loose = make_session_root(parent, "0a1b2c3d", age_hours=200)
    os.chmod(loose, 0o770)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>") == "group/other-writable"
    assert _kept_line(loose, "group/other-writable") in err, err  # a root of yours is reported
    assert (loose / "r01/lane/f.txt").is_file()
    assert not control.exists()


def test_sweep_skips_a_root_on_another_device(tmp_path, capsys, clock, monkeypatch):
    """tmp_path sits on one device, so the other device is a patched st_dev."""
    parent = sweep_parent_dir(tmp_path)
    mounted = make_session_root(parent, "0a1b2c3d", age_hours=200)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    _patch_stat_for_name(monkeypatch, mounted.name, st_dev=os.lstat(mounted).st_dev + 1)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>") == "other device"
    assert _kept_line(mounted, "other device") in err, err
    assert (mounted / "r01/lane/f.txt").is_file()
    assert not control.exists()


def test_sweep_keeps_a_root_holding_a_mount_point(tmp_path, capsys, clock, monkeypatch):
    """A directory on another device inside a candidate is a mount point: judging
    stops and the root is kept. The device is a patched st_dev."""
    parent = sweep_parent_dir(tmp_path)
    holder = make_session_root(
        parent, "0a1b2c3d", age_hours=200, files=("r01/lane/f.txt", "r01/mnt/g.txt")
    )
    _age(holder / "r01/mnt/g.txt", 200)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    _patch_stat_for_name(monkeypatch, "mnt", st_dev=os.lstat(holder).st_dev + 1)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    reason = _reasons(payload).get("pact-review-0a1b2c3d", "<absent>")
    assert reason.startswith("cannot judge: mount point at ")
    assert (holder / "r01/mnt/g.txt").is_file()
    assert not control.exists()


def test_sweep_skips_a_marker_mismatch(tmp_path, capsys, clock):
    parent = sweep_parent_dir(tmp_path)
    mismatched = make_session_root(parent, "0a1b2c3d", age_hours=200)
    marker = mismatched / review_scratch.SESSION_MARKER
    marker.write_text("deadbeef\n", encoding="utf-8")
    _age(marker, 200)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>") == "marker mismatch"
    assert _mismatch_kept_line(mismatched, "marker mismatch", "deadbeef") in err, err
    assert "marker mismatch; remove it by hand once its session is dead" not in err, err
    assert "the session with that tag is dead" not in err, err  # the wording before the session was named
    assert (mismatched / "r01/lane/f.txt").is_file()
    assert not control.exists()


@pytest.mark.parametrize(
    "name",
    [
        "pact-review-realprobe",
        "pact-review-smbg_no_",
        "pact-review-kxkh9kys",
        "pact-review-r2-real",
        "pact-review-0A1B2C3D",
        "pact-review-0a1b2c3d0",
        "pact-review-0a1b2c3",
        "pact-review-",
    ],
)
def test_sweep_skips_names_that_are_not_session_tags(tmp_path, capsys, clock, name):
    parent = sweep_parent_dir(tmp_path)
    odd = parent / name
    odd.mkdir(mode=0o700)
    (odd / "f.txt").write_text("x", encoding="utf-8")
    _age(odd / "f.txt", 200)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload).get(name, "<absent>") == "name is not a session tag"
    assert (odd / "f.txt").is_file()
    assert not control.exists()


def test_sweep_skips_a_plain_file_with_a_session_name(tmp_path, capsys, clock):
    parent = sweep_parent_dir(tmp_path)
    plain = parent / "pact-review-0a1b2c3d"
    plain.write_text("x", encoding="utf-8")
    _age(plain, 200)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>") == "not a directory"
    assert plain.is_file()
    assert not control.exists()


def test_sweep_refuses_a_world_writable_non_sticky_parent(tmp_path, capsys, clock):
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    os.chmod(parent, 0o777)
    try:
        rc, payload, err = _sweep(capsys, parent)
    finally:
        os.chmod(parent, 0o700)
    assert rc == review_scratch.REFUSED
    assert payload == {}
    assert "sweep parent must be owned by root or the current user" in err
    assert (stale / "r01/lane/f.txt").is_file()


@pytest.mark.parametrize(("owner", "refused"), [("foreign", True), ("root", False), ("self", False)])
def test_sweep_refuses_a_private_parent_another_user_owns(tmp_path, capsys, clock, monkeypatch, owner, refused):
    """The parent's owner is checked apart from its mode. A
    0o755 parent (not sticky, not group/other-writable) owned by another non-root
    user is refused; the same parent owned by root or by the current user is swept."""
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    parent_ino = os.stat(parent).st_ino
    uid = {"foreign": os.geteuid() + 1000, "root": 0, "self": os.geteuid()}[owner]
    assert owner != "foreign" or uid not in (0, os.geteuid())
    real_fstat = os.fstat

    class ParentStat:
        def __init__(self, st):
            self._st = st
            self.st_uid = uid
            self.st_mode = stat.S_IFDIR | 0o755

        def __getattr__(self, name):
            return getattr(self._st, name)

    def fstat(fd):
        st = real_fstat(fd)
        return ParentStat(st) if st.st_ino == parent_ino else st

    monkeypatch.setattr(review_scratch.os, "fstat", fstat)
    rc, payload, err = _sweep(capsys, parent)
    monkeypatch.setattr(review_scratch.os, "fstat", real_fstat)
    if refused:
        assert rc == review_scratch.REFUSED, err
        assert payload == {}
        assert err == (
            "review-scratch: refused: sweep parent must be owned by root or the current user and be "
            f"sticky or not group/other-writable: {_q(parent)}\n"
        ), err
        assert (stale / "r01/lane/f.txt").is_file()
    else:
        assert rc == 0, err
        assert payload["swept"] == [str(stale)] and not stale.exists()


def test_sweep_accepts_a_sticky_world_writable_parent(tmp_path, capsys, clock):
    """Positive control for the parent gate: /tmp's own shape (1777) is swept."""
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    os.chmod(parent, 0o1777)
    try:
        rc, payload, err = _sweep(capsys, parent)
    finally:
        os.chmod(parent, 0o700)
    assert rc == 0, err
    assert payload["swept"] == [str(stale)]
    assert not stale.exists()


def test_sweep_fails_closed_on_an_inode_swap_between_lstat_and_open(
    tmp_path, capsys, clock, monkeypatch
):
    parent = sweep_parent_dir(tmp_path)
    victim = make_session_root(parent, "0a1b2c3d", age_hours=200)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    real_open = os.open
    swapped = {"done": False}

    def swapping_open(path, flags, *args, **kwargs):
        if (
            not swapped["done"]
            and kwargs.get("dir_fd") is not None
            and os.fspath(path) == victim.name
        ):
            swapped["done"] = True
            os.rename(victim, parent / "moved-away")
            victim.mkdir(mode=0o700)
            (victim / "impostor.txt").write_text("i", encoding="utf-8")
            _age(victim / "impostor.txt", 200)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "open", swapping_open)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert swapped["done"]
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>") == "changed during check"
    assert (parent / "moved-away" / "r01/lane/f.txt").is_file()
    assert (victim / "impostor.txt").is_file()
    assert not control.exists()


def test_sweep_dry_run_leaves_the_whole_tree_unchanged(tmp_path, capsys, clock):
    """The dry run reports the same judgement a real run acts on and changes no
    path or mtime anywhere under the parent."""
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    stale_unmarked = make_session_root(parent, "0a1b2c3e", age_hours=200, marker=False)
    make_session_root(parent, "22222222", age_hours=1)
    make_session_root(parent, OWN, age_hours=200)
    leftover = parent / ".pact-review-sweeping-0a1b2c3f-999999-0badc0de"
    leftover.mkdir(mode=0o700)
    (leftover / "r01").mkdir(mode=0o700)
    (leftover / "r01" / "f.txt").write_text("x", encoding="utf-8")
    _age(leftover / "r01" / "f.txt", 200)
    before = _tree(parent)
    rc, dry, err = _sweep(capsys, parent, "--dry-run")
    assert rc == 0, err
    assert dry["dry_run"] is True
    assert _tree(parent) == before
    expected = sorted([str(stale), str(stale_unmarked), str(leftover)])
    assert sorted(dry["swept"]) == expected
    rc, real, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert sorted(real["swept"]) == expected
    assert _reasons(dry) == _reasons(real)


@pytest.mark.parametrize("value", ["-1", "nan", "inf", "-inf", "soon"])
def test_sweep_rejects_a_bad_orphan_hours_flag(tmp_path, capsys, clock, value):
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    argv = ["sweep", "--session", OWN, "--parent", str(parent), f"--orphan-hours={value}"]
    if value == "soon":
        with pytest.raises(SystemExit) as exc:
            review_scratch.main(argv)
        rc = exc.value.code
    else:
        rc = review_scratch.main(argv)
    assert rc == review_scratch.USAGE
    assert stale.is_dir()


@pytest.mark.parametrize("value", ["-1", "nan", "inf"])
def test_sweep_rejects_a_bad_orphan_hours_environment(
    tmp_path, capsys, clock, monkeypatch, value
):
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", value)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    rc, payload, _err = _sweep(capsys, parent)
    assert rc == review_scratch.USAGE
    assert payload == {}
    assert stale.is_dir()


def test_sweep_orphan_hours_from_the_environment_is_the_deciding_value(
    tmp_path, capsys, clock, monkeypatch
):
    """A root idle 50 h survives the 96 h default and is swept at 48 h."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=50)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert root.is_dir()
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "48")
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)]
    assert not root.exists()


def _make_leftover(parent, tag, pid, age_hours):
    leftover = parent / f"{review_scratch.SWEEPING_PREFIX}{tag}-{pid}-0badc0de"
    leftover.mkdir(mode=0o700)
    (leftover / "r01").mkdir(mode=0o700)
    (leftover / "r01" / "f.txt").write_text("x", encoding="utf-8")
    _age(leftover / "r01" / "f.txt", age_hours)
    return leftover


def test_sweep_leftovers_follow_the_liveness_rule(tmp_path, capsys, clock, monkeypatch):
    """A stale leftover of a dead sweeper is removed and a fresh one is kept,
    even though its sweeper is dead; one with no counted file is removed."""
    parent = sweep_parent_dir(tmp_path)
    stale = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    fresh = _make_leftover(parent, "0a1b2c3e", 424243, 1)
    empty = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3f-424244-0badc0de"
    (empty / "r01").mkdir(mode=0o700, parents=True)
    os.chmod(empty, 0o700)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert sorted(payload["swept"]) == sorted([str(stale), str(empty)])
    assert not stale.exists() and not empty.exists()
    assert (fresh / "r01" / "f.txt").is_file()
    reasons = _reasons(payload)
    assert reasons[fresh.name].startswith("live: ")


def test_sweep_skips_a_leftover_whose_sweeper_is_alive(tmp_path, capsys, clock):
    """os.getpid() is alive by definition, so its stale leftover changed within the
    last hour is not touched."""
    parent = sweep_parent_dir(tmp_path)
    running = _make_leftover(parent, "0a1b2c3d", os.getpid(), 200)
    _age(running, 0.5)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload).get(running.name, "<absent>") == "sweeper running"
    assert (running / "r01" / "f.txt").is_file()
    assert not control.exists()


def _touch_after_rename(monkeypatch, parent, make_name_taken=False):
    """On the post-rename re-check, write a fresh file into the renamed root
    (and optionally recreate the original name, as a resumed begin would)."""
    real_judge = review_scratch.judge_liveness_fd
    calls = {"n": 0}

    def judging(root_fd, display, now, threshold_s, deadline, **kwargs):
        calls["n"] += 1
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX):
            late = Path(display) / "late.txt"
            late.write_text("late", encoding="utf-8")
            os.utime(late, (NOW, NOW))
            if make_name_taken:
                original = parent / ("pact-review-" + os.path.basename(display).split("-")[3])
                original.mkdir(mode=0o700)
        return real_judge(root_fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judging)
    return calls


def test_sweep_renames_back_a_root_that_turned_live_after_the_rename(
    tmp_path, capsys, clock, monkeypatch
):
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    calls = _touch_after_rename(monkeypatch, parent)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert calls["n"] == 2
    assert (root / "late.txt").is_file()
    assert (root / "r01/lane/f.txt").is_file()
    assert _reasons(payload).get(root.name, "<absent>").startswith("live after rename: ")
    assert payload["swept"] == []
    assert not [n for n in os.listdir(parent) if n.startswith(review_scratch.SWEEPING_PREFIX)]


def test_sweep_leaves_a_revived_root_aside_when_its_name_was_retaken(
    tmp_path, capsys, clock, monkeypatch
):
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _touch_after_rename(monkeypatch, parent, make_name_taken=True)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    aside = [n for n in os.listdir(parent) if n.startswith(review_scratch.SWEEPING_PREFIX)]
    assert len(aside) == 1
    assert re.fullmatch(
        re.escape(f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{os.getpid()}-") + "[0-9a-f]{8}",
        aside[0],
    )
    assert (parent / aside[0] / "r01/lane/f.txt").is_file()
    assert (parent / aside[0] / "late.txt").is_file()
    assert root.is_dir() and list(root.iterdir()) == []
    assert "because pact-review-0a1b2c3d exists" in _reasons(payload).get(root.name, "<absent>")
    assert "live after rename; left as" in err


def test_sweep_moves_back_a_directory_swapped_in_at_the_aside_name(
    tmp_path, capsys, clock, monkeypatch
):
    """Something else under our sweeping name after the rename is moved back to
    the root's name: nothing is deleted, nothing is left aside."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_rename = os.rename
    asides = []

    def hijacking_rename(src, dst, *args, **kwargs):
        real_rename(src, dst, *args, **kwargs)
        if os.fspath(dst).startswith(review_scratch.SWEEPING_PREFIX):
            asides.append(os.fspath(dst))
            real_rename(parent / dst, parent / "displaced")
            (parent / dst).mkdir(mode=0o700)
            (parent / dst / "impostor.txt").write_text("i", encoding="utf-8")

    monkeypatch.setattr(review_scratch, "_native_noreplace", lambda: None)  # forward rename via os.rename
    monkeypatch.setattr(review_scratch.os, "rename", hijacking_rename)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [] and payload["failed"] == []
    assert len(asides) == 1
    assert not (parent / asides[0]).exists()
    assert (root / "impostor.txt").is_file()
    assert (parent / "displaced" / "r01/lane/f.txt").is_file()


def test_sweep_with_the_real_clock(tmp_path, capsys):
    """No patched _now: a tree whose modification times were all set back is still
    live by its change times, which a write or a back-dating leaves at the real
    time; only a clock past the orphan age makes it stale."""
    parent = sweep_parent_dir(tmp_path)
    backdated = make_session_root(parent, "0a1b2c3d")
    old = time.time() - 200 * HOUR
    for path in (backdated / review_scratch.SESSION_MARKER, backdated / "r01/lane/f.txt"):
        os.utime(path, (old, old))
    _date_subdirs(backdated, old)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [] and backdated.is_dir(), payload
    assert _reasons(payload)[backdated.name].startswith(f"live: {backdated}"), payload
    assert not [n for n in os.listdir(parent) if n.startswith(review_scratch.SWEEPING_PREFIX)]


def test_sweep_keeps_a_future_only_root_as_no_evidence(tmp_path, capsys, clock):
    parent = sweep_parent_dir(tmp_path)
    future = make_session_root(parent, "0a1b2c3d", age_hours=-2)
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>") == FUTURE_REASON
    assert (
        f"review-scratch: warning: sweep kept {_q(future)} without judging it: no-evidence: contents dated in the "
        "future; remove it by hand once its session is dead, or a later sweep removes it once those dates plus "
        "the orphan age pass\n"
    ) in err, err
    assert (future / "r01/lane/f.txt").is_file()
    assert not control.exists()


@pytest.mark.parametrize("ahead_minutes, live", [(59, True), (61, False)])
def test_sweep_future_slack_boundary(tmp_path, capsys, clock, ahead_minutes, live):
    """A stale file plus one file ahead of now: within the 1 h slack the future
    file is live evidence; past it, the root is kept unjudged as dated in the
    future, never swept on the stale file."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(
        parent, "0a1b2c3d", age_hours=200, marker=False,
        files=("r01/old.txt", "r01/ahead.txt"),
    )
    ahead = NOW + ahead_minutes * 60
    os.utime(root / "r01/ahead.txt", (ahead, ahead))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert root.is_dir() and payload["swept"] == [], payload
    if live:
        assert _reasons(payload).get(root.name, "<absent>").startswith("live: ")
    else:
        assert _reasons(payload).get(root.name) == FUTURE_REASON, payload


def test_sweep_judges_a_symlink_by_its_own_time(tmp_path, capsys, clock):
    """A fresh link to an old file keeps its root; an old link to a fresh file
    does not, and removing that root leaves the fresh target in place."""
    parent = sweep_parent_dir(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    old_target = outside / "old.txt"
    old_target.write_text("o", encoding="utf-8")
    _age(old_target, 200)
    fresh_target = outside / "fresh.txt"
    fresh_target.write_text("f", encoding="utf-8")
    _age(fresh_target, 0)

    fresh_link_root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    fresh_link = fresh_link_root / "r01" / "link"
    fresh_link.symlink_to(old_target)
    _age(fresh_link, 1)

    old_link_root = make_session_root(parent, "0a1b2c3e", age_hours=200)
    old_link = old_link_root / "r01" / "link"
    old_link.symlink_to(fresh_target)
    _age(old_link, 200)

    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert fresh_link_root.is_dir()
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>").startswith("live: ")
    assert payload["swept"] == [str(old_link_root)]
    assert not old_link_root.exists()
    assert fresh_target.read_text(encoding="utf-8") == "f"
    assert old_target.is_file()


def test_sweep_keeps_old_files_under_freshly_touched_directories(
    tmp_path, capsys, clock
):
    """A subdirectory's time is evidence,
    so a root whose directories were touched within the orphan age is live even
    when every file in it is days old (a round begin has just created holds
    only directories)."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(
        parent, "0a1b2c3d", age_hours=200, marker=False,
        files=("r01/a/f.txt", "r02/b/c/g.txt", "r03/target-wt/debug/h.bin"),
    )
    _date_subdirs(root, NOW)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == []
    assert _reasons(payload)[root.name].startswith(f"live: {root}{os.sep}r0")
    assert (root / "r01" / "a" / "f.txt").is_file()


@pytest.mark.parametrize("fresh_dir", ["r01", "r01/lane"])
def test_a_round_created_moments_ago_keeps_an_otherwise_dead_root(tmp_path, capsys, clock, fresh_dir):
    """A session that has just created a round holds only fresh
    directories while its marker and every file are past the orphan age; a
    subdirectory's own time keeps the root live."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    os.utime(root / fresh_dir, (NOW, NOW))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == []
    assert _reasons(payload)[root.name] == f"live: {root / fresh_dir}"


def test_a_root_whose_directories_are_all_old_is_swept(tmp_path, capsys, clock):
    """Control: the same tree with every directory aged is
    stale and swept, through the re-check after the rename; a root holding only
    old directories is stale too, not kept as no-evidence."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    dirs_only = make_session_root(parent, "0b1b2c3d", marker=False, files=())
    (dirs_only / "r01" / "lane").mkdir(mode=0o700, parents=True)
    _date_subdirs(dirs_only, NOW - 200 * HOUR)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert sorted(payload["swept"]) == [str(root), str(dirs_only)]
    assert not root.exists() and not dirs_only.exists()
    assert " without judging it: " not in err


def test_the_recheck_after_the_rename_reads_directory_times(tmp_path, capsys, clock, monkeypatch):
    """A round created between the rename and the re-check makes the
    re-check find the root live, so the sweep renames it back."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def judge(fd, display, now, threshold_s, deadline, **kwargs):
        calls.append(display)
        if len(calls) == 2:
            os.mkdir(os.path.join(display, "r02"), 0o700)  # fresh: created now
            os.utime(os.path.join(display, "r02"), (NOW, NOW))
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert len(calls) == 2
    assert payload["swept"] == []
    assert [s["path"] for s in payload["skipped"]] == [str(root)], payload
    # Back under its name, so the detail names the round there, not in the aside.
    assert payload["skipped"][0]["reason"] == f"live after rename: {root / 'r02'}", payload
    assert (root / "r02").is_dir() and (root / "r01" / "lane" / "f.txt").is_file()
    assert [name for name in os.listdir(parent) if name.startswith(review_scratch.SWEEPING_PREFIX)] == []


def _fresh_dir_leftover(parent, marker=True):
    """An aside a killed sweeper left holding a live root whose only recent
    sign is a fresh directory of old files, as a git-archive copy makes."""
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-{LEFTOVER_SUFFIX}"
    copy = aside / "r05" / "copy"
    copy.mkdir(mode=0o700, parents=True)
    if marker:
        (aside / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n", encoding="utf-8")
        _age(aside / review_scratch.SESSION_MARKER, 200)
    (copy / "a.py").write_text("x", encoding="utf-8")
    _age(copy / "a.py", 720)
    _age(copy, 2)
    _age(aside / "r05", 200)
    _age(aside, 2)  # past the leftover's active window
    return aside


@pytest.mark.parametrize("case", ["name-free", "name-taken"])
def test_a_leftover_aside_is_kept_live_by_a_fresh_directory(tmp_path, capsys, clock, monkeypatch, case):
    """A sweeper killed before its rename back left a live root aside whose
    only recent sign is a fresh directory: the takeover counts directory times
    like the root walk, so it renames the root back when the name is free and
    otherwise keeps the aside, never deleting it."""
    parent = sweep_parent_dir(tmp_path)
    aside = _fresh_dir_leftover(parent)
    root = parent / "pact-review-0a1b2c3d"
    if case == "name-taken":
        make_session_root(parent, "0a1b2c3d", age_hours=0, files=("r01/mine.txt",))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [], payload
    if case == "name-free":
        assert (root / "r05" / "copy" / "a.py").is_file() and not aside.exists()
        assert f"review-scratch: warning: sweep found {_q(aside)} live and renamed it back to {_q(root)}\n" in err
    else:
        assert (aside / "r05" / "copy" / "a.py").is_file()
        assert (root / "r01" / "mine.txt").is_file()
        assert _reasons(payload)[aside.name] == f"live: {aside / 'r05' / 'copy'}", payload


@pytest.mark.parametrize(("hours_later", "kept"), [(0, True), (94, True), (97, False)])
def test_a_partial_delete_is_kept_until_its_directories_pass_the_orphan_age(
    tmp_path, capsys, monkeypatch, hours_later, kept
):
    """A sweeper killed mid-delete left directories it emptied, dated by that
    delete: a later sweep keeps the aside until those times are older than the
    orphan age (96 h), then removes it."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW + hours_later * HOUR)
    parent = sweep_parent_dir(tmp_path)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-{LEFTOVER_SUFFIX}"
    (aside / "r01" / "emptied").mkdir(mode=0o700, parents=True)
    (aside / "r02").mkdir(mode=0o700)
    (aside / "r02" / "old.txt").write_text("x", encoding="utf-8")
    _age(aside / "r02" / "old.txt", 200)
    _age(aside / "r02", 200)
    _age(aside / "r01" / "emptied", 2)  # the killed delete emptied it 2 h before NOW
    _age(aside / "r01", 2)
    _age(aside, 2)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    if kept:
        assert payload["swept"] == [] and (aside / "r02" / "old.txt").is_file(), payload
        assert _reasons(payload)[aside.name].startswith("live: "), payload
    else:
        assert payload["swept"] == [str(aside)] and not aside.exists(), payload


@needs_non_root
def test_a_leftover_aside_is_kept_by_a_fresh_unreadable_subdirectory(tmp_path, capsys, clock, monkeypatch):
    """In an aside a dead sweeper left, directory times do not count,
    except a subdirectory the walk cannot read: one changed within the orphan age
    keeps the aside, so its old files are not deleted."""
    parent = sweep_parent_dir(tmp_path)
    leftover = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-{LEFTOVER_SUFFIX}"
    locked = leftover / "r01" / "locked"
    locked.mkdir(mode=0o700, parents=True)
    (leftover / "r01" / "old.txt").write_text("x", encoding="utf-8")
    _age(leftover / "r01" / "old.txt", 200)
    _age(leftover / "r01", 200)
    os.utime(locked, (NOW, NOW))
    _age(leftover, 2)  # past the leftover's active window
    os.chmod(locked, 0o000)
    try:
        rc, payload, err = _sweep(capsys, parent)
    finally:
        if locked.exists():
            os.chmod(locked, 0o700)
    assert rc == 0, err
    assert payload["swept"] == [], payload
    assert _reasons(payload)[leftover.name] == f"live: {locked}", payload
    assert (leftover / "r01" / "old.txt").is_file()


def _record_for(path, reason, **extra):
    st = os.stat(path)
    return {
        "dev": st.st_dev, "ino": st.st_ino, "mtime_ns": st.st_mtime_ns, "ctime_ns": st.st_ctime_ns,
        "reason": reason, "when": NOW - HOUR, **extra,  # an hour back, so a carry that re-dates it shows
    }


def _write_own_cache(parent, records):
    own = parent / f"pact-review-{OWN}"
    own.mkdir(mode=0o700, exist_ok=True)
    (own / review_scratch.SWEEP_CACHE).write_text(json.dumps(records), encoding="utf-8")


# Every reason a record can carry, seeded on a live root by test_no_record_moves_or_deletes_a_live_root.
# Reasons the sweep compares exactly or by prefix each get their own entry; any other reason a walk
# records ("walk-limit", "cannot judge: ...", "... after rename") is read the same generic way.
_RECORD_KINDS = {
    "budget": review_scratch.BUDGET_REASON,
    "found-live": review_scratch.LIVE_REASON,
    "found-live-holding": review_scratch.LIVE_REASON,
    "cannot-delete": f"{review_scratch.CANNOT_DELETE_REASON}: PermissionError: [Errno 13] Permission denied: 'f.txt'",
    "cannot-delete-entry": f"{review_scratch.CANNOT_DELETE_REASON}: PermissionError: [Errno 13] Permission denied: 'f.txt'",
    "group-other-writable": "group/other-writable",
    "other-device": "other device",
    "marker-refused": f"{review_scratch.MARKER_REFUSED_PREFIX}not a regular file",
    "marker-mismatch": review_scratch.MARKER_MISMATCH_REASON,
    "no-marker": review_scratch.NO_MARKER_REASON,
    "no-marker-future": review_scratch.NO_MARKER_FUTURE_REASON,
    "no-evidence": review_scratch.NO_EVIDENCE_REASON,
    "no-evidence-future": f"{review_scratch.NO_EVIDENCE_REASON}: {review_scratch.FUTURE_DETAIL}",
    "no-evidence-after-rename": f"{review_scratch.NO_EVIDENCE_REASON} after rename",
    "entry-limit": review_scratch.ENTRY_LIMIT_REASON,
    "walk-limit": "walk-limit",
    "cannot-judge": "cannot judge: unreadable directory",
    "cannot-judge-after-rename": "cannot judge after rename: unreadable directory",
}


# The record kinds of the table above review_scratch._now: one per row, and one per
# reason where a row names several. Each has a round trip in _ROUND_TRIPS.
_TABLE_KINDS = (
    "budget", "found-live", "cannot-delete-entry", "cannot-delete", "held", "from-root",
    "no-marker", "no-marker-future", "marker-mismatch", "marker-refused",
    "group-other-writable", "other-device",
    "entry-limit", "walk-limit", "cannot-judge", "no-evidence",
)


def _kept_from_its_record(capsys, monkeypatch, parent, entry, reason, *extra):
    """A sweep records entry with reason (or with a reason that starts with it); the next
    sweep keeps entry from that record without walking it, and leaves the record as the
    first sweep wrote it."""
    rc, _payload, err = _sweep(capsys, parent, *extra)
    record = _own_cache(parent).get(entry.name)
    assert record is not None and record["reason"].startswith(reason), (rc, record, err)
    walks = _walked(monkeypatch)
    rc, payload, err = _sweep(capsys, parent, *extra)
    assert _reasons(payload).get(entry.name) == f"{record['reason']} (cached)", (rc, payload, err)
    assert entry.name not in walks, walks
    assert _own_cache(parent).get(entry.name) == record
    assert entry.is_dir()


def _parent_with_own_root(tmp_path):
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)  # the sweep cache lives in this session's own root
    return parent


def _round_trip_unsafe(tmp_path, capsys, monkeypatch, reason):
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = _parent_with_own_root(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    if reason == "group/other-writable":
        os.chmod(root, 0o770)
    else:
        _patch_stat_for_name(monkeypatch, root.name, st_dev=os.lstat(root).st_dev + 1)
    _kept_from_its_record(capsys, monkeypatch, parent, root, reason)


def _round_trip_marker(tmp_path, capsys, monkeypatch, reason):
    if reason == review_scratch.NO_MARKER_FUTURE_REASON:
        # The clock set back: the root's real change time reads more than 1 h ahead.
        now = time.time() - 2 * HOUR
        monkeypatch.setattr(review_scratch, "_now", lambda: now)
    else:
        monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = _parent_with_own_root(tmp_path)
    if reason in (review_scratch.NO_MARKER_REASON, review_scratch.NO_MARKER_FUTURE_REASON):
        root = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("work/f.txt",))
    else:
        root = make_session_root(parent, "0a1b2c3d", age_hours=200)
        marker = root / review_scratch.SESSION_MARKER
        if reason == review_scratch.MARKER_MISMATCH_REASON:
            marker.write_text("0a1b2c3e\n", encoding="utf-8")
        else:
            marker.unlink()
            marker.mkdir()
    _kept_from_its_record(capsys, monkeypatch, parent, root, reason)


def _round_trip_walk_keep(tmp_path, capsys, monkeypatch, reason):
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = _parent_with_own_root(tmp_path)
    if reason == review_scratch.NO_EVIDENCE_REASON:
        root = make_session_root(parent, "0a1b2c3d", files=())
        os.link(root / review_scratch.SESSION_MARKER, tmp_path / "marker-link")  # a linked file never counts
        _kept_from_its_record(capsys, monkeypatch, parent, root, reason)
        return
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/a/f.txt",))
    if reason == "walk-limit":
        monkeypatch.setattr(review_scratch, "WALK_DEPTH_LIMIT", 1)
        _kept_from_its_record(capsys, monkeypatch, parent, root, reason)
        return
    if reason == "cannot judge":
        os.chmod(root / "r01", 0o100)  # searchable, not readable
        try:
            _kept_from_its_record(capsys, monkeypatch, parent, root, reason)
        finally:
            os.chmod(root / "r01", 0o700)
        return
    # entry-limit: only a round-start begin caps a walk's entries, and only a
    # round-start begin keeps a root from that record (the sweep command judges it).
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    rc, _out, err = _begin_own(capsys, parent)
    record = _own_cache(parent).get(root.name)
    assert rc == 0 and record is not None and record["reason"] == reason, (rc, record, err)
    walks = _walked(monkeypatch)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} without judging it: {reason} (cached)" in err, err
    assert root.name not in walks, walks
    assert _own_cache(parent).get(root.name) == record


def _round_trip_budget(tmp_path, capsys, monkeypatch):
    """A round-start begin whose budget ran out in a root's walk records it; the next
    begin skips that root without walking it and names it among the overruns."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = _parent_with_own_root(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _spend_budget_on_walk(monkeypatch, clock, 1)
    rc, _out, err = _begin_own(capsys, parent)
    record = _own_cache(parent).get(root.name)
    assert rc == 0 and record is not None and record["reason"] == review_scratch.BUDGET_REASON, (rc, record, err)
    clock[0] = 0.0
    monkeypatch.setattr(review_scratch, "judge_liveness_fd", _REAL_JUDGE)
    walks = _walked(monkeypatch)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert _overrun_line(root) in err, err
    assert root.name not in walks, walks
    assert _own_cache(parent).get(root.name) == record


def _round_trip_found_live(tmp_path, capsys, monkeypatch):
    """The sweep command records a root it found live past the entry limit; the next
    round-start begin neither walks it nor names it."""
    _now_box(monkeypatch)
    parent, big, record = _record_live_big_root(tmp_path, capsys, monkeypatch)
    assert record["reason"] == review_scratch.LIVE_REASON, record
    walks = _walked(monkeypatch)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert big.name not in walks and _q(big) not in err, (walks, err)
    assert _own_cache(parent).get(big.name) == record


def _round_trip_cannot_delete(tmp_path, capsys, monkeypatch, stuck_entry):
    """A sweep that cannot delete a stale root (no marker, so its aside stays) records
    the aside; the next sweep keeps the aside from that record with the remove-by-hand
    line, without walking it or trying the delete again."""
    box = _now_box(monkeypatch)
    parent = _parent_with_own_root(tmp_path)
    make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))
    attempts = []

    def fails(parent_fd, name, fd, display, warnings, touch=None):
        attempts.append(name)
        os.close(fd)
        return [(os.path.join(display, "r01", "f.txt") if stuck_entry else display, PROBE_ERROR)]

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", fails)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED and len(attempts) == 1, err
    aside = parent / attempts[0]
    record = _own_cache(parent).get(aside.name)
    assert record is not None and record["reason"] == f"{review_scratch.CANNOT_DELETE_REASON}: {PROBE_ERROR}", record
    assert ("entry" in record) is stuck_entry, record
    attempts.clear()
    box[0] = NOW + 2 * HOUR  # past the aside's active window, inside the orphan age
    walks = _walked(monkeypatch)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and attempts == [] and aside.name not in walks, (attempts, walks, err)
    assert _reasons(payload).get(aside.name) == f"{record['reason']} (cached)", payload
    assert "an earlier sweep could not delete it, so remove" in err, err
    assert _own_cache(parent).get(aside.name) == record


def _round_trip_held(tmp_path, capsys, monkeypatch):
    """A root an earlier sweep could not delete that the sweep command then finds live
    past the entry limit keeps that record inside its live record; once the root is
    stale again the next sweep keeps it from the record inside, with the remove-by-hand
    line and no delete attempt."""
    parent, root, offset, attempts = _held_root_in_real_time(tmp_path, monkeypatch, capsys)
    offset[0] = (HELD_START_HOURS + 1) * HOUR
    fresh = root / "r02"
    fresh.mkdir()
    (fresh / "w.txt").write_text("x", encoding="utf-8")
    now = review_scratch._now()
    os.utime(fresh / "w.txt", (now, now))  # written at the clock's now
    limit = review_scratch.WALK_LIMIT
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    rc, payload, err = _sweep_at(capsys, parent, offset, 2)
    assert rc == 0 and _reasons(payload)[root.name].startswith("live: "), err
    record = _own_cache(parent)[root.name]
    assert record["reason"] == review_scratch.LIVE_REASON, record
    assert record["held"]["reason"].startswith(review_scratch.CANNOT_DELETE_REASON), record
    os.unlink(fresh / "w.txt")
    os.rmdir(fresh)  # the owner's evidence is gone, so only what the delete re-dated is left
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", limit)
    rc, payload, err = _sweep_at(capsys, parent, offset, 3)
    assert rc == 0 and payload["failed"] == [] and attempts == [], err
    assert _held_line(root) in err.splitlines(), err
    assert root.is_dir()


def _round_trip_from_root(tmp_path, capsys, monkeypatch):
    """A sweep that matches an aside to a cannot-delete record kept inside a live record
    writes that record under the aside's name marked from_root; a sweep 1.5 orphan ages
    later still holds the aside by that mark (two orphan ages), with no delete attempt."""
    _parent, aside, own, attempts, first, second = _from_root_sweeps(tmp_path, monkeypatch, "stale")
    for result, warnings in (first, second):
        assert result["failed"] == [], result
        assert any(f"sweep kept {_q(aside)}" in w and "so remove" in w for w in warnings), warnings
    assert attempts == [], attempts
    cache = json.loads((own / review_scratch.SWEEP_CACHE).read_text(encoding="utf-8"))
    assert aside.is_dir() and cache[aside.name].get("from_root") is True, cache


# kind: (the reason its record carries, or that reason's start; its round trip)
_ROUND_TRIPS = {
    "budget": (review_scratch.BUDGET_REASON, _round_trip_budget),
    "found-live": (review_scratch.LIVE_REASON, _round_trip_found_live),
    "cannot-delete-entry": (
        review_scratch.CANNOT_DELETE_REASON,
        functools.partial(_round_trip_cannot_delete, stuck_entry=True),
    ),
    "cannot-delete": (
        review_scratch.CANNOT_DELETE_REASON,
        functools.partial(_round_trip_cannot_delete, stuck_entry=False),
    ),
    "held": (review_scratch.CANNOT_DELETE_REASON, _round_trip_held),
    "from-root": (review_scratch.CANNOT_DELETE_REASON, _round_trip_from_root),
    "no-marker": (
        review_scratch.NO_MARKER_REASON,
        functools.partial(_round_trip_marker, reason=review_scratch.NO_MARKER_REASON),
    ),
    "no-marker-future": (
        review_scratch.NO_MARKER_FUTURE_REASON,
        functools.partial(_round_trip_marker, reason=review_scratch.NO_MARKER_FUTURE_REASON),
    ),
    "marker-mismatch": (
        review_scratch.MARKER_MISMATCH_REASON,
        functools.partial(_round_trip_marker, reason=review_scratch.MARKER_MISMATCH_REASON),
    ),
    "marker-refused": (
        review_scratch.MARKER_REFUSED_PREFIX,
        functools.partial(_round_trip_marker, reason=review_scratch.MARKER_REFUSED_PREFIX),
    ),
    "group-other-writable": (
        "group/other-writable", functools.partial(_round_trip_unsafe, reason="group/other-writable"),
    ),
    "other-device": ("other device", functools.partial(_round_trip_unsafe, reason="other device")),
    "entry-limit": (
        review_scratch.ENTRY_LIMIT_REASON,
        functools.partial(_round_trip_walk_keep, reason=review_scratch.ENTRY_LIMIT_REASON),
    ),
    "walk-limit": ("walk-limit", functools.partial(_round_trip_walk_keep, reason="walk-limit")),
    "cannot-judge": ("cannot judge", functools.partial(_round_trip_walk_keep, reason="cannot judge")),
    "no-evidence": (
        review_scratch.NO_EVIDENCE_REASON,
        functools.partial(_round_trip_walk_keep, reason=review_scratch.NO_EVIDENCE_REASON),
    ),
}


@needs_non_root
@pytest.mark.parametrize("kind", _TABLE_KINDS)
def test_a_record_one_run_writes_is_honoured_by_the_next(tmp_path, capsys, monkeypatch, kind):
    """Each record kind round-trips: one sweep or round-start begin writes it to this
    session's sweep cache, and the next run reads it and keeps the entry it names as
    that kind's rule says."""
    _ROUND_TRIPS[kind][1](tmp_path, capsys, monkeypatch)


def test_every_record_kind_has_a_round_trip():
    """Each kind of the record-kind table has a round trip, and each reason constant
    but NEW_ROOT_REASON and REFILLED_REASON (keeps that are never recorded) is the
    reason of one, so a new kind or a new recorded reason fails here until its round
    trip is added."""
    assert sorted(_ROUND_TRIPS) == sorted(_TABLE_KINDS)
    constants = {
        name for name in vars(review_scratch)
        if name.endswith("_REASON") or name == "MARKER_REFUSED_PREFIX"
    }
    covered = {
        name for name in constants
        if getattr(review_scratch, name) in {reason for reason, _ in _ROUND_TRIPS.values()}
    }
    assert constants - covered == {"NEW_ROOT_REASON", "REFILLED_REASON"}


# The functions that take a record's reason as their reason parameter and compare it.
_REASON_PARAMETER_FUNCTIONS = ("kept_unsafe", "kept_unvouched", "recorded")


def _is_record_reason(node):
    """x["reason"] or x.get("reason")."""
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and node.slice.value == "reason"
    return (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
        and bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == "reason"
    )


def _match_pattern_values(pattern):
    """The values a match/case pattern compares its subject with; a pattern that is
    not a value, an alternative of values or a capture of one is returned itself."""
    if isinstance(pattern, ast.MatchValue):
        return [pattern.value]
    if isinstance(pattern, ast.MatchOr):
        return [value for alternative in pattern.patterns for value in _match_pattern_values(alternative)]
    if isinstance(pattern, ast.MatchAs):
        return [] if pattern.pattern is None else _match_pattern_values(pattern.pattern)
    return [pattern]


def _reason_comparands(function):
    """Each value a record's reason is compared with in function: with ==, !=, in or
    not in, as a match/case pattern, or as an argument of a str method called on it
    (x["reason"].endswith(...)) or given it first (str.endswith(x["reason"], ...)).
    A name bound to a record's reason in function (by =, :=, or one position of a
    tuple unpacking), and an and/or with a reason among its operands, count as that
    reason."""
    aliases = set()

    def bind(target, value):
        if isinstance(target, ast.Name) and _is_record_reason(value):
            aliases.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)):
            for each_target, each_value in zip(target.elts, value.elts, strict=False):
                bind(each_target, each_value)

    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bind(target, node.value)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            bind(node.target, node.value)

    def is_reason(node):
        if isinstance(node, ast.NamedExpr):
            return _is_record_reason(node.value)
        if isinstance(node, ast.BoolOp):  # (x.get("reason") or "") is that reason or a default
            return any(is_reason(value) for value in node.values)
        return _is_record_reason(node) or (isinstance(node, ast.Name) and node.id in aliases)

    found = []
    for node in ast.walk(function):
        if isinstance(node, ast.Compare):
            sides = [node.left, *node.comparators]
            if any(is_reason(side) for side in sides):
                for side in sides:
                    if not is_reason(side):
                        found.extend(side.elts if isinstance(side, (ast.Tuple, ast.List, ast.Set)) else [side])
        elif isinstance(node, ast.Match) and is_reason(node.subject):
            for case in node.cases:
                found.extend(_match_pattern_values(case.pattern))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if is_reason(node.func.value):
                found.extend(node.args)
            elif (
                isinstance(node.func.value, ast.Name) and node.func.value.id == "str"
                and node.args and is_reason(node.args[0])
            ):
                found.extend(node.args[1:])
    return found


def test_every_reason_a_record_is_compared_with_is_a_census_constant():
    """No reader compares a record's reason with a value the census does not seed:
    each comparand is a reason constant, the reason parameter of a function in
    _REASON_PARAMETER_FUNCTIONS (whose every call passes a constant, an f-string led
    by one, or its own reason parameter; kept_unsafe's literals are checked by the
    census), or OVERRUN_SKIP, which a sweep result's skip item carries, not a record."""
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    constants = {
        name for name in vars(review_scratch)
        if name.endswith("_REASON") or name == "MARKER_REFUSED_PREFIX"
    }
    functions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    outside = [node for node in tree.body if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    stray = []
    for scope in [*functions, *outside]:
        nested = {id(n) for f in ast.walk(scope) if f is not scope and isinstance(f, ast.FunctionDef) for n in ast.walk(f)}
        for value in _reason_comparands(scope):
            if id(value) in nested:
                continue  # judged in its own function
            if isinstance(value, ast.Name) and value.id in constants | {"OVERRUN_SKIP"}:
                continue
            if (
                isinstance(value, ast.Name) and value.id == "reason"
                and getattr(scope, "name", None) in _REASON_PARAMETER_FUNCTIONS
            ):
                continue
            stray.append(f"{value.lineno}: {ast.unparse(value)}")
    assert stray == []
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr in _REASON_PARAMETER_FUNCTIONS
    ]
    assert len(calls) >= 4, "the reason-parameter calls were not found"
    unknown = []
    for call in calls:
        arg = call.args[0]
        led_by_constant = (
            isinstance(arg, ast.JoinedStr) and isinstance(arg.values[0], ast.FormattedValue)
            and isinstance(arg.values[0].value, ast.Name) and arg.values[0].value.id in constants
        )
        if not (isinstance(arg, ast.Name) and arg.id in constants | {"reason"}) and not led_by_constant:
            unknown.append(f"{call.lineno}: {ast.unparse(call)}")
    assert unknown == []


@pytest.mark.parametrize("run_as", ["sweep", "begin"])
@pytest.mark.parametrize("kind", sorted(_RECORD_KINDS))
def test_no_record_moves_or_deletes_a_live_root(tmp_path, capsys, monkeypatch, kind, run_as):
    """A record of any kind under a live root's name, matching it, never makes the
    sweep or a round-start begin move or delete that root or anything in it: a
    record only keeps, skips, orders or holds."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    live = make_session_root(parent, "0a1b2c3d", age_hours=1, files=("r01/lane/f.txt",))
    stuck = live / "r01" / "lane" / "f.txt"
    extra = {}
    if kind == "found-live-holding":
        extra["held"] = _record_for(live, _RECORD_KINDS["cannot-delete"], root=str(live))
    if kind.startswith("cannot-delete"):
        extra["root"] = str(live)
    if kind == "cannot-delete-entry":
        st = os.stat(stuck)
        extra["entry"] = {"path": "r01/lane/f.txt", "dev": st.st_dev, "ino": st.st_ino}
    before_ino = os.stat(live).st_ino
    before = sorted(str(p.relative_to(live)) for p in live.rglob("*"))
    _write_own_cache(parent, {live.name: _record_for(live, _RECORD_KINDS[kind], **extra)})
    renames = []
    real_rename = os.rename
    real_noreplace = review_scratch._rename_noreplace_at

    def spy_rename(src, dst, *args, **kwargs):
        renames.append((src, dst))
        return real_rename(src, dst, *args, **kwargs)

    def spy_noreplace(src, dst, dir_fd):
        renames.append((src, dst))
        return real_noreplace(src, dst, dir_fd)

    monkeypatch.setattr(review_scratch.os, "rename", spy_rename)
    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", spy_noreplace)
    if run_as == "sweep":
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0 and payload["swept"] == [] and payload["failed"] == [], (payload, err)
    else:
        rc, _out, err = _begin_own(capsys, parent)
        assert rc == 0, err
    assert [pair for pair in renames if live.name in map(os.fsdecode, pair)] == [], (renames, err)
    assert os.stat(live).st_ino == before_ino, err
    assert sorted(str(p.relative_to(live)) for p in live.rglob("*")) == before, err
    assert stuck.read_text(encoding="utf-8") == "x"


@pytest.mark.parametrize("first, second", [("real", "link"), ("link", "real")])
def test_a_cannot_delete_record_holds_whichever_way_the_parent_is_spelled(
    tmp_path, capsys, monkeypatch, first, second
):
    """A round-start begin sweeps the real parent and wrap-up sweeps the temp
    directory as spelled, which may be a symlink to it: a cannot-delete record
    written by either run keeps the root quietly in the other (exit 0, the cached
    line), never a second failed delete."""
    box = [NOW]
    monkeypatch.setattr(review_scratch, "_now", lambda: box[0])
    parent = sweep_parent_dir(tmp_path)
    link = tmp_path / "tmp-link"
    link.symlink_to(parent, target_is_directory=True)
    spelled = {"real": parent, "link": link}
    make_session_root(parent, OWN, files=("r01/live.txt",), age_hours=0)
    make_session_root(parent, "0a1b2c3d", files=("r01/f.txt",))
    real_unlink = os.unlink

    def undeletable(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", "f.txt")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", undeletable)
    rc, _out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(spelled[first]))
    assert rc == review_scratch.DELETE_FAILED, err
    box[0] = NOW + 2 * HOUR
    rc, _out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(spelled[second]))
    assert rc == 0, err
    kept = spelled[second] / "pact-review-0a1b2c3d"
    assert (
        f"review-scratch: warning: sweep kept {_q(kept)} although it is stale: "
        f"{_q('cannot delete: PermissionError: [Errno 13] Permission denied: ' + repr('f.txt') + ' (cached)')};"
    ) in err, err
    assert "sweep failed" not in err, err


@pytest.mark.parametrize("reason", ["walk-limit", review_scratch.NO_EVIDENCE_REASON, "cannot judge: mount point"])
def test_a_kept_record_wins_over_a_spent_budget(tmp_path, clock, monkeypatch, reason):
    """A round-start sweep whose budget is already spent still keeps a root its
    record keeps: the record's reason is reported, and the root is not left for
    the next sweep as one the budget never reached."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _write_own_cache(parent, {root.name: _stamps(root, reason, NOW)})
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: 1000.0)
    warnings, left = [], []
    result = review_scratch.sweep_parent(
        str(parent), OWN, 96, False, warnings, deadline=999.0, left=left
    )
    assert {"path": str(root), "reason": f"{reason} (cached)"} in result["skipped"], result
    assert left == [] and root.is_dir(), (left, result)


@pytest.mark.parametrize("begin", [False, True], ids=["sweep", "begin-deadline"])
@pytest.mark.parametrize(
    "reason", [review_scratch.NO_MARKER_REASON, review_scratch.NO_MARKER_FUTURE_REASON], ids=["no-marker", "future"]
)
def test_a_no_marker_record_does_not_keep_a_root_that_now_has_a_marker(tmp_path, capsys, clock, reason, begin):
    """A no-marker record, plain or future-dated, only quiets the no-marker
    branch. A root that now has its marker and a round is judged by its walk,
    even while the record's stamps still match, so a stale root is swept, never
    kept with advice to remove a live root by hand; a begin's sweep, with its
    deadline, judges it too."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _write_own_cache(parent, {root.name: _record_for(root, reason)})
    if begin:
        warnings = []
        payload = review_scratch.sweep_parent(
            str(parent), OWN, 96, False, warnings, deadline=review_scratch._monotonic() + 10 ** 6
        )
        err = "\n".join(warnings)
    else:
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
    assert payload["swept"] == [str(root)], payload
    assert "no-marker" not in err, err


@pytest.mark.parametrize("recorded", [True, False])
def test_a_recorded_no_marker_root_is_not_listed_again(tmp_path, capsys, clock, monkeypatch, recorded):
    """A no-marker root whose record still matches is kept from the record
    without listing its top level; once its times differ from the record (an
    entry was added), it is listed again."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", marker=False, files=("loose.txt",))
    record = _record_for(root, review_scratch.NO_MARKER_REASON)
    if not recorded:
        record["mtime_ns"] += 1
    _write_own_cache(parent, {root.name: record})
    real = review_scratch._has_round_dir
    listed = []

    def counted(fd):
        listed.append(fd)
        return real(fd)

    monkeypatch.setattr(review_scratch, "_has_round_dir", counted)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == ("no-marker (cached)" if recorded else "no-marker"), payload
    assert len(listed) == (0 if recorded else 1), listed


def _cannot_delete_record(aside):
    return _record_for(
        aside, review_scratch.CANNOT_DELETE_REASON, root=str(aside.parent / "pact-review-0a1b2c3d"),
    )


@pytest.mark.parametrize(
    "case",
    [
        "recorded", "no-record", "lapsed", "other-reason", "from-root-past-one-age", "past-one-age", "from-root-lapsed",
        "held-past-one-age", "held-lapsed",
    ],
)
def test_a_cannot_delete_record_survives_a_sweeper_running_skip(tmp_path, capsys, clock, case):
    """An aside changed within the active window gets no new verdict, so its record is
    carried forward and the next sweep does not retry a delete that already failed.
    One this session's own cannot-delete record matches is labelled by that record,
    not as a running sweeper; with no record, a lapsed one or one of another reason,
    it reads 'sweeper running'. A record that came from the root (from_root) holds
    for two orphan ages, the window that found it, so one aged between one and two
    ages still labels the aside; a plain record of that age, or a from_root one past
    two ages, does not."""
    parent = sweep_parent_dir(tmp_path)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{os.getpid()}-{LEFTOVER_SUFFIX}"
    (aside / "r01").mkdir(mode=0o700, parents=True)
    os.utime(aside, (NOW, NOW))  # changed within the active window, and this PID is alive
    record = _cannot_delete_record(aside)
    if case == "lapsed":
        record["when"] = NOW - 97 * HOUR  # past the 96 h orphan age
    elif case == "other-reason":
        record["reason"] = review_scratch.NO_MARKER_REASON
    elif case in ("from-root-past-one-age", "past-one-age"):
        record["when"] = NOW - 150 * HOUR  # between one and two 96 h orphan ages
        if case == "from-root-past-one-age":
            record["from_root"] = True
    elif case == "from-root-lapsed":
        record["when"] = NOW - 193 * HOUR  # past two orphan ages
        record["from_root"] = True
    if case.startswith("held-"):
        # Held inside a live record under another root's name: found by device and
        # inode, and from_root because it came from a root.
        record["when"] = NOW - (150 if case == "held-past-one-age" else 193) * HOUR
        (parent / f"pact-review-{OWN}").mkdir(mode=0o700, exist_ok=True)
        outer = _stamps(parent / f"pact-review-{OWN}", review_scratch.LIVE_REASON, NOW - HOUR)
        _write_own_cache(parent, {"pact-review-0a1b2c3e": {**outer, "held": record}})
    else:
        _write_own_cache(parent, {} if case == "no-record" else {aside.name: record})
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    cached = case in ("recorded", "from-root-past-one-age", "held-past-one-age")
    expected = f"{record['reason']} (cached)" if cached else "sweeper running"
    assert _reasons(payload)[aside.name] == expected, payload
    if cached and not case.startswith("held-"):
        assert _own_cache(parent)[aside.name] == record


@pytest.mark.parametrize("case", ["lapsed", "times-changed", "named-holds"])
def test_a_named_record_that_no_longer_holds_does_not_hide_a_dev_ino_one(tmp_path, capsys, clock, case):
    """An active aside's record under its own name that has lapsed, or whose times no
    longer match, does not hide a valid cannot-delete record for the same directory
    under an earlier aside name: the aside is labelled by that record, not as a running
    sweeper. A named record that still holds wins over the other one."""
    parent = sweep_parent_dir(tmp_path)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{os.getpid()}-{LEFTOVER_SUFFIX}"
    (aside / "r01").mkdir(mode=0o700, parents=True)
    os.utime(aside, (NOW, NOW))  # changed within the active window, and this PID is alive
    named = _cannot_delete_record(aside)
    named["reason"] = f"{review_scratch.CANNOT_DELETE_REASON}: named"
    if case == "lapsed":
        named["when"] = NOW - 2 * 96 * HOUR
    elif case == "times-changed":
        named["mtime_ns"] += 10 ** 9
    other = {**_cannot_delete_record(aside), "reason": f"{review_scratch.CANNOT_DELETE_REASON}: busy"}
    earlier = f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-4141-cafebabe"
    _write_own_cache(parent, {aside.name: named, earlier: other})
    st = os.stat(aside)
    record = review_scratch._cached_record({aside.name: named, earlier: other}, aside.name, "leftover", st, 96 * HOUR)
    expected = named["reason"] if case == "named-holds" else other["reason"]
    assert record is not None and record["reason"] == expected, record
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[aside.name] == f"{expected} (cached)", payload

def _stuck_entry_case(tmp_path):
    """An aside whose cannot-delete record under its own name holds by its stamps and
    window, but whose stuck entry r01/stuck.txt is gone; a stamp-only cannot-delete
    record for the same directory sits under an earlier aside name."""
    parent = sweep_parent_dir(tmp_path)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-4242-{LEFTOVER_SUFFIX}"
    (aside / "r01").mkdir(mode=0o700, parents=True)
    (aside / "r01" / "stuck.txt").write_text("x", encoding="utf-8")
    named = _leftover_record(aside, f"{review_scratch.CANNOT_DELETE_REASON}: named", NOW - HOUR, "r01/stuck.txt")
    (aside / "r01" / "stuck.txt").unlink()
    st = os.stat(aside)
    named.update(mtime_ns=st.st_mtime_ns, ctime_ns=st.st_ctime_ns)  # still a hit by its stamps
    other = _stamps(aside, f"{review_scratch.CANNOT_DELETE_REASON}: other", NOW - 2 * HOUR)
    return aside, st, named, other


def test_a_named_record_whose_stuck_entry_is_gone_does_not_hide_a_dev_ino_one(tmp_path, clock):
    """A named record that holds by its stamps and window but whose stuck entry is gone
    does not decide: the valid record found by device and inode does."""
    aside, st, named, other = _stuck_entry_case(tmp_path)
    cache = {aside.name: named, f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-4141-cafebabe": other}
    fd = os.open(aside, os.O_RDONLY | os.O_DIRECTORY)
    try:
        record = review_scratch._cached_record(cache, aside.name, "leftover", st, 96 * HOUR, fd=fd)
    finally:
        os.close(fd)
    assert record is not None and record["reason"] == other["reason"], record


@pytest.mark.parametrize("case", ["lapsed", "stuck-entry-gone"])
def test_a_named_record_that_misses_is_returned_when_no_dev_ino_one_hits(tmp_path, clock, case):
    """With no other record for the directory, a leftover's named record that no longer
    holds is still returned as it is, so the caller can carry it forward."""
    aside, st, named, _other = _stuck_entry_case(tmp_path)
    if case == "lapsed":
        named["when"] = NOW - 2 * 96 * HOUR
    fd = os.open(aside, os.O_RDONLY | os.O_DIRECTORY)
    try:
        record = review_scratch._cached_record({aside.name: named}, aside.name, "leftover", st, 96 * HOUR, fd=fd)
    finally:
        os.close(fd)
    assert record == named, record


@pytest.mark.parametrize("case", ["name-free", "name-taken", "no-marker"])
def test_a_leftover_found_live_on_the_recheck_goes_back_to_its_root_name(tmp_path, capsys, clock, monkeypatch, case):
    """A leftover aside judged stale on the first walk and live on the re-check after
    the sweep's rename goes back to its session root's name, with the warning, when
    its marker names that session and the name is free, as on the first walk. With
    the name taken, or no marker naming the session, it goes back to its aside name."""
    parent = sweep_parent_dir(tmp_path)
    aside = _make_leftover(parent, "0a1b2c3d", 4242, 200)
    if case != "no-marker":
        (aside / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n", encoding="utf-8")
        _age(aside / review_scratch.SESSION_MARKER, 200)
    _age(aside / "r01", 200)
    _age(aside, 200)
    root = parent / "pact-review-0a1b2c3d"
    if case == "name-taken":
        make_session_root(parent, "0a1b2c3d", age_hours=0, files=("r01/mine.txt",))
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def judge(fd, display, *args, **kwargs):
        if not os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX):
            return real_judge(fd, display, *args, **kwargs)
        calls.append(display)
        return ("stale", "") if len(calls) == 1 else ("fresh", f"{display}/r01/new.txt")

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["swept"] == [], err
    assert len(calls) == 2, calls
    reason = _reasons(payload)[aside.name]
    # The detail names the entry where the root now is: under the restored name, or the aside's own.
    if case == "name-free":
        assert reason == f"live after rename: {root}/r01/new.txt; restored to {root}", reason
    else:
        assert reason == f"live after rename: {aside}/r01/new.txt", reason
    if case == "name-free":
        assert reason.endswith(f"; restored to {root}"), reason
        assert not aside.exists() and (root / "r01" / "f.txt").is_file(), sorted(parent.iterdir())
        assert f"review-scratch: warning: sweep found {_q(aside)} live and renamed it back to {_q(root)}\n" in err, err
    else:
        assert "restored to" not in reason, reason
        assert (aside / "r01" / "f.txt").is_file(), sorted(parent.iterdir())
        assert "renamed it back" not in err, err
        if case == "name-taken":
            assert (root / "r01" / "mine.txt").is_file()
        else:
            assert not root.exists()

@pytest.mark.parametrize("verdict", ["budget", "walk-limit", "error"])
def test_a_leftover_not_found_live_on_the_recheck_keeps_its_aside_name(tmp_path, capsys, clock, monkeypatch, verdict):
    """Only a re-check that finds the leftover live sends it back to its session
    root's name: one whose re-check runs out of time, stops at its walk limit or
    fails goes back under its aside name, though its own marker names the session and the name is
    free, with no 'renamed it back' warning."""
    parent = sweep_parent_dir(tmp_path)
    aside = _make_leftover(parent, "0a1b2c3d", 4242, 200)
    (aside / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n", encoding="utf-8")
    _age(aside / review_scratch.SESSION_MARKER, 200)
    _age(aside / "r01", 200)
    _age(aside, 200)
    root = parent / "pact-review-0a1b2c3d"
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def judge(fd, display, *args, **kwargs):
        if not os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX):
            return real_judge(fd, display, *args, **kwargs)
        calls.append(display)
        return ("stale", "") if len(calls) == 1 else (verdict, "boom" if verdict == "error" else "")

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["swept"] == [], err
    assert len(calls) == 2, calls
    reason = _reasons(payload)[aside.name]
    assert "restored to" not in reason and not reason.startswith("live"), reason
    assert (aside / "r01" / "f.txt").is_file() and not root.exists(), sorted(parent.iterdir())
    assert "renamed it back" not in err, err


@pytest.mark.parametrize("ahead", ["beyond-slack", "within-slack", "at-slack"])
def test_an_aside_dated_past_the_slack_ahead_is_judged_with_a_warning(tmp_path, capsys, monkeypatch, ahead):
    """An aside whose own time is more than the slack ahead of the clock (a clock
    set back) is not taken for a running sweeper's: it is judged, with a warning
    naming it, and deleted when its contents are stale. One dated within the slack
    ahead, or exactly the slack ahead, is still skipped as a running sweeper's,
    without the warning."""
    now = float(int(time.time()) + 300 * HOUR + 10)  # past every real change time; whole seconds for at-slack
    monkeypatch.setattr(review_scratch, "_now", lambda: now)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    moved = make_session_root(parent, "0a1b2c3d", files=("r01/work.txt",))
    old = now - 300 * HOUR  # the contents' ordinary times: long idle
    for path in (moved / "r01" / "work.txt", moved / "r01", moved / review_scratch.SESSION_MARKER):
        os.utime(path, (old, old))
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-{LEFTOVER_SUFFIX}"
    os.rename(moved, aside)
    ahead_s = {
        "beyond-slack": 30 * 24 * HOUR, "within-slack": HOUR / 2, "at-slack": review_scratch.FUTURE_SLACK_SECONDS,
    }[ahead]
    os.utime(aside, (now + ahead_s, now + ahead_s))  # the aside's own time only
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == 0 and payload["failed"] == [], err
    if ahead == "beyond-slack":
        assert _future_aside_line(aside) in err.splitlines(), err
        assert not any(p.name.startswith(review_scratch.SWEEPING_PREFIX) for p in parent.iterdir()), payload
        assert not (parent / "pact-review-0a1b2c3d").exists(), payload
    else:
        assert _reasons(payload)[aside.name] == "sweeper running", payload
        assert "dated more than" not in err and aside.is_dir(), err


def _future_aside_line(aside):
    return (
        f"review-scratch: warning: sweep found {_q(aside)} dated more than "
        f"{review_scratch.FUTURE_SLACK_SECONDS / 3600:g} h ahead, so it is judged instead of being taken for a "
        "running sweeper's"
    )


def test_the_future_dated_aside_warning_repeats_on_every_sweep(tmp_path, capsys, monkeypatch):
    """An aside dated past the slack ahead that a sweep judges live but cannot rename
    back (its session made a fresh root at the name) stays aside, still dated
    ahead, so the next sweep warns about it again."""
    now = time.time()
    monkeypatch.setattr(review_scratch, "_now", lambda: now)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    moved = make_session_root(parent, "0a1b2c3d", files=("r01/work.txt",))  # contents written now: live
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-{LEFTOVER_SUFFIX}"
    os.rename(moved, aside)
    (parent / "pact-review-0a1b2c3d").mkdir(mode=0o700)  # the name is taken, so it stays aside
    stamp = now + 30 * 24 * HOUR
    os.utime(aside, (stamp, stamp))
    for sweep in (1, 2):
        rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
        assert rc == 0 and _reasons(payload)[aside.name].startswith("live: "), (sweep, payload)
        assert err.splitlines().count(_future_aside_line(aside)) == 1, (sweep, err)
        assert aside.is_dir()


@needs_non_root
def test_a_cannot_delete_record_survives_an_aside_that_cannot_be_opened(tmp_path, capsys, clock, monkeypatch):
    """An aside the sweep cannot open is kept without a verdict,
    so its cannot-delete record is carried forward too."""
    parent = sweep_parent_dir(tmp_path)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-{LEFTOVER_SUFFIX}"
    (aside / "r01").mkdir(mode=0o700, parents=True)
    _age(aside, 2)  # past the leftover's active window
    os.chmod(aside, 0o000)
    try:
        record = _cannot_delete_record(aside)
        _write_own_cache(parent, {aside.name: record})
        rc, payload, err = _sweep(capsys, parent)
    finally:
        os.chmod(aside, 0o700)
    assert rc == 0, err
    assert _reasons(payload)[aside.name].startswith("cannot open: "), payload
    assert _own_cache(parent)[aside.name] == record


def _stale_root_with_record(parent, marker=True, reason="walk-limit"):
    """A stale root and a matching record in the sweeper's own cache, dated an
    hour back, so a carry that re-dates it shows."""
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=marker)
    record = _record_for(root, reason)
    _write_own_cache(parent, {root.name: record})
    return root, record


def test_a_record_survives_a_root_whose_stat_fails(tmp_path, capsys, clock, monkeypatch):
    """A root whose stat fails gets no verdict, so its record is carried unchanged."""
    parent = sweep_parent_dir(tmp_path)
    root, record = _stale_root_with_record(parent)
    real_stat = os.stat

    def failing_stat(path, *args, **kwargs):
        if path == root.name and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "denied", path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "stat", failing_stat)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name].startswith("unreadable: "), payload
    assert _own_cache(parent)[root.name] == record
    assert root.is_dir()


def _fail_fstat_of(monkeypatch, name):
    """Make the fstat of the descriptor the sweep opens for NAME fail, once."""
    real_open, real_fstat = os.open, os.fstat
    opened = set()

    def recording_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if path == name and kwargs.get("dir_fd") is not None:
            opened.add(fd)
        return fd

    def failing_fstat(fd):
        if fd in opened:
            opened.discard(fd)
            raise OSError(errno.EIO, "I/O error")
        return real_fstat(fd)

    monkeypatch.setattr(review_scratch.os, "open", recording_open)
    monkeypatch.setattr(review_scratch.os, "fstat", failing_fstat)


def test_a_memory_error_in_the_walk_keeps_that_root_unjudged_and_the_sweep_goes_on(tmp_path, capsys, monkeypatch):
    """Running out of memory while walking one root is a walk error like any other: that
    root is kept without judging it, unrecorded, with a warning, and the sweep goes on
    to delete the next stale root."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    short = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt",))
    other = make_session_root(parent, "0b1b2c3d", age_hours=200, files=("r01/f.txt",))
    target = os.stat(short / "r01")
    real_scandir = os.scandir

    def short_of_memory(path=".", *args, **kwargs):
        if isinstance(path, int):
            st = os.fstat(path)
            if (st.st_dev, st.st_ino) == (target.st_dev, target.st_ino):
                raise MemoryError
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "scandir", short_of_memory)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(other)], payload
    assert short.is_dir() and not _recorded(own), err
    reason = f"cannot judge: {_q(short / 'r01')}: MemoryError: out of memory"
    assert _reasons(payload)[short.name] == reason, payload
    warning = (
        f"{review_scratch.UNJUDGED_PREFIX}{_q(short)}{review_scratch.UNJUDGED_MARK}{reason}; "
        "not recorded, so a later sweep judges it again"
    )
    assert warning in err.splitlines(), err


def test_a_record_survives_a_root_whose_fstat_fails(tmp_path, capsys, clock, monkeypatch):
    """A root whose descriptor cannot be stat'ed gets no verdict, so its record is carried."""
    parent = sweep_parent_dir(tmp_path)
    root, record = _stale_root_with_record(parent)
    _fail_fstat_of(monkeypatch, root.name)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == f"cannot judge: {_q(root)}: [Errno {errno.EIO}] I/O error", payload
    assert _own_cache(parent)[root.name] == record
    assert root.is_dir()


def test_a_record_survives_a_round_check_that_fails(tmp_path, capsys, clock, monkeypatch):
    """A root with no marker whose round check fails gets no verdict, so its record is carried."""
    parent = sweep_parent_dir(tmp_path)
    root, record = _stale_root_with_record(parent, marker=False)

    def failing_check(fd):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(review_scratch, "_has_round_dir", failing_check)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == f"cannot judge: {_q(root)}: [Errno {errno.EIO}] I/O error", payload
    assert _own_cache(parent)[root.name] == record
    assert root.is_dir()


def test_a_record_is_dropped_for_a_root_replaced_during_the_check(tmp_path, capsys, clock, monkeypatch):
    """A root replaced between the stat and the open is another
    directory, so the old one's record is not carried."""
    parent = sweep_parent_dir(tmp_path)
    root, _record = _stale_root_with_record(parent)
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    real_open = os.open

    def swapping_open(path, flags, *args, **kwargs):
        if path == root.name and kwargs.get("dir_fd") is not None:
            return real_open(str(other), flags)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "open", swapping_open)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == "changed during check", payload
    assert root.name not in _own_cache(parent)
    assert root.is_dir()


def test_a_record_is_dropped_for_a_root_whose_marker_names_another_session(tmp_path, capsys, clock):
    """A marker mismatch is a verdict of its own, so an earlier record is not carried."""
    parent = sweep_parent_dir(tmp_path)
    root, _record = _stale_root_with_record(parent)
    marker = root / review_scratch.SESSION_MARKER
    stamp = os.stat(marker).st_mtime
    marker.write_text("0a1b2c3e\n", encoding="utf-8")
    os.utime(marker, (stamp, stamp))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == "marker mismatch", payload
    assert _own_cache(parent)[root.name]["reason"] == "marker mismatch"
    assert root.is_dir()


def test_a_record_is_replaced_for_a_root_the_safety_gate_keeps(tmp_path, capsys, clock):
    """A group-writable root is kept by the safety gate, so its earlier record
    is not carried: the unsafe keep is recorded in its place."""
    parent = sweep_parent_dir(tmp_path)
    root, _record = _stale_root_with_record(parent)
    os.chmod(root, 0o770)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == "group/other-writable", payload
    assert _own_cache(parent)[root.name]["reason"] == "group/other-writable"
    assert root.is_dir()


def test_a_record_is_dropped_for_a_root_whose_marker_is_refused(tmp_path, capsys, clock, monkeypatch):
    """A marker the sweep refuses to read is a verdict of its own, so the record is not carried."""
    parent = sweep_parent_dir(tmp_path)
    root, _record = _stale_root_with_record(parent)
    real_read = review_scratch.read_session_marker_at

    def refusing_read(fd, display, **kwargs):
        if display.endswith(root.name):
            raise review_scratch.Refusal("unreadable marker")
        return real_read(fd, display, **kwargs)

    monkeypatch.setattr(review_scratch, "read_session_marker_at", refusing_read)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == "marker: unreadable marker", payload
    assert _own_cache(parent)[root.name]["reason"] == "marker: unreadable marker"
    assert root.is_dir()


def test_a_file_that_vanishes_before_its_unlink_counts_as_gone(tmp_path, monkeypatch):
    """A file whose directory open failed (ENOTDIR) and which
    another process removed before the unlink is already gone, not a failure."""
    victim = tmp_path / "victim"
    victim.mkdir(mode=0o700)
    (victim / "f.txt").write_text("x", encoding="utf-8")
    real_open = review_scratch.open_dir_at

    def open_then_lose(dir_fd, name):
        try:
            return real_open(dir_fd, name)
        except NotADirectoryError:
            os.unlink(name, dir_fd=dir_fd)  # another process removes it now
            raise

    monkeypatch.setattr(review_scratch, "open_dir_at", open_then_lose)
    fd = os.open(victim, os.O_RDONLY | os.O_DIRECTORY)
    failures, warnings = [], []
    try:
        review_scratch.clear_dir_fd(fd, str(victim), failures, warnings)
    finally:
        os.close(fd)
    assert failures == []
    assert os.listdir(victim) == []


def test_sweep_fresh_marker_alone_keeps_a_root_of_old_files(tmp_path, capsys, clock):
    parent = sweep_parent_dir(tmp_path)
    heartbeat = make_session_root(parent, "0a1b2c3d", age_hours=200)
    os.utime(heartbeat / review_scratch.SESSION_MARKER, (NOW, NOW))
    silent = make_session_root(parent, "0a1b2c3e", age_hours=200, marker=False)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert heartbeat.is_dir()
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>") == (
        f"live: {heartbeat / review_scratch.SESSION_MARKER}"
    )
    assert payload["swept"] == [str(silent)]


def test_sweep_keeps_a_just_begun_root(tmp_path, capsys, clock):
    """begin creates the root and a fresh marker before any lane file exists."""
    parent = sweep_parent_dir(tmp_path)
    begun = make_session_root(parent, "0a1b2c3d", age_hours=0, files=())
    (begun / "r01" / "tmp").mkdir(parents=True)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert begun.is_dir()
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>").startswith("live: ")


def test_begin_recreates_a_deleted_marker_at_the_patched_time(tmp_path, capsys, clock):
    root = make_root(tmp_path)
    marker = root / review_scratch.SESSION_MARKER
    marker.write_text("test\n", encoding="utf-8")
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    marker.unlink()
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r02", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert marker.read_text(encoding="utf-8").strip() == "test"
    assert marker.stat().st_mtime == NOW


def test_begin_sweeps_before_it_measures_free_space(tmp_path, capsys, clock, monkeypatch):
    """Free space is low while the stale sibling exists and ample once it is
    gone, so only a sweep that runs before the measure lets begin proceed."""
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    monkeypatch.setattr(
        review_scratch.shutil,
        "disk_usage",
        lambda _path: types.SimpleNamespace(
            free=(5 if stale.exists() else 100) * 1024 ** 3
        ),
    )
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "15"
    )
    assert rc == 0, err
    assert json.loads(out)["swept"] == [str(stale)]
    assert not stale.exists()
    assert (root / "r01" / "tmp").is_dir()


def test_begin_never_sweeps_its_own_stale_root(tmp_path, capsys, clock):
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN, age_hours=200)
    rc, out, err = run(
        capsys, "begin", "--root", str(own), "--label", "r02", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert json.loads(out)["swept"] == []
    assert (own / "r01/lane/f.txt").is_file()
    assert (own / "r02" / "tmp").is_dir()


@pytest.mark.parametrize("command", ["end", "prune"])
def test_group_writable_lane_is_deleted_inside_a_private_root(tmp_path, capsys, command):
    root = make_root(tmp_path)
    old = make_round(root, "r00", mtime=1_000)
    current = make_round(root, "r01", mtime=2_000)
    target = old if command == "prune" else current
    lane = target / "reviewer"
    lane.mkdir()
    os.chmod(lane, 0o775)
    (lane / "f.txt").write_text("x", encoding="utf-8")
    os.utime(old, (1_000, 1_000))  # adding the lane bumped r00; retention orders by mtime
    argv = {
        "end": ("end", "--root", str(root), "--label", "r01"),
        "prune": ("prune", "--root", str(root), "--keep", "1"),
    }[command]
    rc, _out, err = run(capsys, *argv)
    assert rc == 0, err
    assert not target.exists()


@pytest.mark.parametrize("command", ["end", "prune"])
def test_a_0755_root_does_not_relax_a_0775_round(tmp_path, capsys, command):
    root = make_root(tmp_path)
    os.chmod(root, 0o755)
    agent_round = make_round(root, "r01", files=("clone/f.txt",))
    os.chmod(agent_round, 0o775)
    argv = {
        "end": ("end", "--root", str(root), "--label", "r01"),
        "prune": ("prune", "--root", str(root), "--keep", "0"),
    }[command]
    rc, _out, err = run(capsys, *argv)
    if command == "end":
        assert rc == review_scratch.REFUSED
        assert "round must be owned by the current user with no group/other write bit" in err
    else:
        assert rc == review_scratch.OK, err
        assert f"skipped {_q(agent_round)}: not owned by the current user or group/other-writable" in err
    assert (agent_round / "clone" / "f.txt").is_file()


def test_a_group_writable_root_is_still_refused(tmp_path, capsys):
    root = make_root(tmp_path)
    agent_round = make_round(root, "r01", files=("f.txt",))
    os.chmod(root, 0o775)
    try:
        rc, _out, _err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    finally:
        os.chmod(root, 0o700)
    assert rc == review_scratch.REFUSED
    assert (agent_round / "f.txt").is_file()


def test_prune_keep_one_still_leaves_strays_and_the_root(tmp_path, capsys):
    root = make_root(tmp_path)
    (root / review_scratch.SESSION_MARKER).write_text("test\n", encoding="utf-8")
    make_round(root, "r01", mtime=1_000)
    newest = make_round(root, "r02", mtime=2_000)
    stray = root / "c7"
    stray.mkdir(mode=0o700)
    (stray / "y.txt").write_text("y", encoding="utf-8")
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 0, err
    assert round_names(root) == ["c7", "r02"]
    assert newest.is_dir()
    assert (stray / "y.txt").is_file()
    assert (root / review_scratch.SESSION_MARKER).is_file()


@pytest.mark.parametrize("command", ["begin", "end", "prune"])
def test_heartbeat_never_follows_a_marker_swapped_for_a_symlink(
    tmp_path, capsys, clock, monkeypatch, command
):
    """The marker gates refuse a symlinked marker before the heartbeat, so this
    swaps it for a symlink after them, right before the refresh runs: the
    refresh itself must refuse and leave the link target's time alone."""
    root = make_root(tmp_path)
    marker = root / review_scratch.SESSION_MARKER
    marker.write_text("test\n", encoding="utf-8")
    target = tmp_path / "elsewhere"
    target.write_text("test\n", encoding="utf-8")
    os.utime(target, (1_000, 1_000))
    real_refresh = review_scratch.refresh_session_marker_at

    def swap_then_refresh(*args, **kwargs):
        marker.unlink()
        marker.symlink_to(target)
        return real_refresh(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "refresh_session_marker_at", swap_then_refresh)
    argv = {
        "begin": ("begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"),
        "end": ("end", "--root", str(root), "--label", "r01"),
        "prune": ("prune", "--root", str(root), "--keep", "1"),
    }[command]
    rc, _out, err = run(capsys, *argv)
    assert target.stat().st_mtime == 1_000
    assert rc == review_scratch.REFUSED, err
    assert "session marker must be a regular file" in err


def test_sweep_keeps_a_root_whose_only_files_are_hardlinks(tmp_path, capsys, clock):
    """Hardlinked entries are no evidence either way: a root holding only
    hardlinks (old or fresh) is kept as no-evidence, beside a removed control."""
    parent = sweep_parent_dir(tmp_path)
    linked_only = make_session_root(parent, "0a1b2c3d", marker=False, files=())
    (linked_only / "r01").mkdir(mode=0o700)
    for name, hours in (("fresh-src", 0), ("old-src", 200)):
        source = tmp_path / name
        source.write_text(name, encoding="utf-8")
        os.link(source, linked_only / "r01" / name)
        _age(source, hours)
    _date_subdirs(linked_only, NOW + AHEAD)  # its only directory is ignored too
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload).get("pact-review-0a1b2c3d", "<absent>") == FUTURE_REASON  # its only directory is ahead
    assert (linked_only / "r01" / "fresh-src").is_file()
    assert payload["swept"] == [str(control)]


# ---------------------------------------------------------------------------
# One regression arm per behaviour change.
# ---------------------------------------------------------------------------

LEFTOVER_SUFFIX = "0badc0de"


@pytest.mark.parametrize("pid", [str(2 ** 40), "9" * 20])
def test_sweep_and_begin_survive_an_oversized_leftover_pid(tmp_path, capsys, clock, pid):
    """An out-of-range PID in a leftover name is skipped, never a crash."""
    parent = sweep_parent_dir(tmp_path)
    for name in (
        f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{pid}",
        f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{pid}-{LEFTOVER_SUFFIX}",
    ):
        (parent / name).mkdir(mode=0o700)
        _age(parent / name, 0.5)  # recent, so the PID would be read if it parsed
    control = make_session_root(parent, "0a1b2c3e", age_hours=200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(control)]
    reasons = _reasons(payload)
    assert reasons[f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{pid}-{LEFTOVER_SUFFIX}"] == (
        "name is not a session tag"  # the PID is bounded to 10 digits
    )
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert json.loads(out)["round_dir"] == str(root / "r01")
    assert "Traceback" not in err


def test_no_review_scratch_test_patches_os_kill():
    """Whether a leftover's sweeper still runs is read from its times alone, so a
    test that fakes a PID's liveness by patching the signal call tells its reader
    the PID decides, which no code here reads."""
    kill = "ki" + "ll"
    tests = Path(__file__).resolve().parent
    found = []
    for module in ("test_review_scratch.py", "test_review_scratch_gaps.py"):
        source = (tests / module).read_text(encoding="utf-8")
        for number, line in enumerate(source.splitlines(), 1):
            if f"os.{kill}" in line or f'"{kill}"' in line or f"'{kill}'" in line:
                found.append(f"{module}:{number}: {line.strip()}")
    assert found == [], found
    assert f"os.{kill}" not in Path(review_scratch.__file__).read_text(encoding="utf-8")


def test_leftover_owner_mode_gate_runs_before_the_activity_check(tmp_path, capsys, clock, monkeypatch):
    """An unsafe leftover is skipped for its mode before its activity is read."""
    monkeypatch.setattr(
        review_scratch, "_leftover_active", lambda st: pytest.fail("the activity check ran before the mode gate")
    )
    parent = sweep_parent_dir(tmp_path)
    leftover = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    os.chmod(leftover, 0o770)
    _age(leftover, 0.5)  # recent, so an activity check before the gate would keep it
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[leftover.name] == "group/other-writable"


_SWEEP_FAILURES = [OSError("boom"), review_scratch.Refusal("boom"), review_scratch.UsageError("boom")]


@pytest.mark.parametrize("error", _SWEEP_FAILURES, ids=["OSError", "Refusal", "UsageError"])
def test_begin_exit_is_unchanged_by_a_failing_sweep(tmp_path, capsys, monkeypatch, error):
    """The sweep's own failures (OSError, Refusal,
    UsageError) are a warning; begin still creates the round."""

    def exploding_sweep(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(review_scratch, "sweep_parent", exploding_sweep)
    root = make_root(tmp_path, "pact-review-11111111")  # 8 hex: begin skips the sweep for any other tag
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert "sweep stopped: boom" in err
    assert json.loads(out)["swept"] == []
    assert (root / "r01" / "tmp").is_dir()


@pytest.mark.parametrize("removed_first", [False, True], ids=["nothing-removed", "after-a-removal"])
def test_an_unexpected_error_in_begins_sweep_stops_it_and_begin_creates_the_round(
    tmp_path, capsys, monkeypatch, removed_first
):
    """Any exception inside a round-start begin's sweep stops the sweep with a
    'sweep stopped' warning, and begin goes on to create the round."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    if removed_first:
        _raise_on_second_root(monkeypatch, parent, TypeError("boom"))
    else:

        def exploding_sweep(*_args, **_kwargs):
            raise TypeError("boom")

        monkeypatch.setattr(review_scratch, "sweep_parent", exploding_sweep)
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0")
    assert rc == 0, err
    assert json.loads(out)["round_dir"] == str(root / "r01")
    assert "review-scratch: warning: sweep stopped: boom" in err, err
    assert (root / "r01").is_dir()


def test_an_interrupt_in_begins_sweep_is_not_turned_into_a_warning(tmp_path, capsys, monkeypatch):
    """Only Exception is caught: a KeyboardInterrupt still stops begin."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)

    def interrupted_sweep(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(review_scratch, "sweep_parent", interrupted_sweep)
    with pytest.raises(KeyboardInterrupt):
        run(capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN, "--label", "r01",
            "--min-free-gb", "0")
    assert not (parent / f"pact-review-{OWN}" / "r01").exists()


@pytest.mark.parametrize("removed_first", [False, True], ids=["nothing-removed", "after-a-removal"])
def test_an_empty_message_error_in_begins_sweep_is_named_by_its_type(tmp_path, capsys, monkeypatch, removed_first):
    """An exception with an empty message is named by its type in begin's
    'sweep stopped' warning, so the warning never ends in nothing."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    if removed_first:
        _raise_on_second_root(monkeypatch, parent, RuntimeError())
    else:

        def exploding_sweep(*_args, **_kwargs):
            raise RuntimeError()

        monkeypatch.setattr(review_scratch, "sweep_parent", exploding_sweep)
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0")
    assert rc == 0, err
    assert json.loads(out)["round_dir"] == str(root / "r01")
    stopped = [line for line in err.splitlines() if "sweep stopped:" in line]
    assert len(stopped) == 1, err
    assert stopped[0].startswith("review-scratch: warning: sweep stopped: RuntimeError"), err
    if not removed_first:
        assert stopped[0] == "review-scratch: warning: sweep stopped: RuntimeError", err


@pytest.mark.parametrize("value", ["1", "23.9"])
def test_an_orphan_age_below_the_floor_is_a_usage_error(tmp_path, capsys, monkeypatch, value):
    """0 < hours < 24 is refused (flag and environment); nothing is touched."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    rc, payload, err = _sweep(capsys, parent, f"--orphan-hours={value}")
    assert rc == review_scratch.USAGE
    assert payload == {}
    assert "at least 24 hours" in err
    assert "PACT_REVIEW_ORPHAN_HOURS" not in err, "a flag error named the variable"
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0", f"--orphan-hours={value}",
    )
    assert rc == review_scratch.USAGE
    assert out == ""
    assert "at least 24 hours" in err
    assert stale.is_dir() and not root.exists()
    # The variable costs begin only its sweep, but the sweep command
    # has nothing else to do, so there it stays a usage error.
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", value)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.USAGE
    assert payload == {}
    assert "(from PACT_REVIEW_ORPHAN_HOURS)" in err
    assert stale.is_dir()


def test_an_orphan_age_at_the_floor_is_accepted(tmp_path, capsys, clock):
    """Boundary: exactly 24 h is a valid age."""
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=25)
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == 0, err
    assert payload["swept"] == [str(stale)]


def test_an_unmarked_root_needs_a_round_directory(tmp_path, capsys, clock):
    """With no marker, only a root holding an rNN directory is swept."""
    parent = sweep_parent_dir(tmp_path)
    foreign = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("data/f.txt",))
    (foreign / "r1x").mkdir(mode=0o700)  # not a round name
    (foreign / "r2").write_text("x", encoding="utf-8")  # round name, not a directory
    _age(foreign / "r2", 200)
    helper = make_session_root(parent, "0a1b2c3e", age_hours=200, marker=False)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(helper)]
    assert _reasons(payload)[foreign.name] == "no-marker"
    assert _kept_line(foreign, "no-marker") in err, err
    assert err.count(review_scratch.UNJUDGED_MARK) == 1, err  # the swept helper root is not reported
    assert (foreign / "data" / "f.txt").is_file()


def test_an_unmarked_leftover_without_rounds_is_still_removed(tmp_path, capsys, clock, monkeypatch):
    """The rNN rule for an unmarked root is for roots only: a leftover whose marker and rounds a half-finished
    deletion took is still removed when stale and its sweeper is dead."""
    parent = sweep_parent_dir(tmp_path)
    leftover = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-{LEFTOVER_SUFFIX}"
    leftover.mkdir(mode=0o700)
    (leftover / "half.txt").write_text("x", encoding="utf-8")
    _age(leftover / "half.txt", 200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(leftover)]
    assert not leftover.exists()


def test_begin_relaxes_a_group_writable_round_in_a_private_root(tmp_path, capsys):
    """Inside a private root begin judges rounds as end/prune do (owner only)."""
    root = make_root(tmp_path, "pact-review-11111111")  # 8 hex, so no sweep-skipped warning
    target = make_round(root, "r1", mtime=3_000, files=("keep.txt",))
    os.chmod(target, 0o770)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r1", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert (target / "keep.txt").is_file() and (target / "tmp").is_dir()
    older = make_round(root, "r0", mtime=1_000)
    os.chmod(older, 0o775)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r2", "--keep", "2",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert "skipped" not in err
    assert str(older) in json.loads(out)["pruned"]
    assert not older.exists()


def test_keep_zero_in_a_private_root_removes_round_named_files(tmp_path, capsys):
    """A non-directory named like a round no longer strands the root."""
    root = make_root(tmp_path)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    (root / "r7").write_text("stray", encoding="utf-8")
    (root / "r5").symlink_to(foreign, target_is_directory=True)
    make_round(root, "r1", files=("scratch.txt",))
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    assert "root=removed" in err
    assert "not a directory" not in err
    assert not root.exists()
    assert (foreign / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_a_reused_pid_does_not_keep_an_old_leftover(tmp_path, capsys, clock):
    """A live PID keeps a leftover only while it changed within the hour."""
    parent = sweep_parent_dir(tmp_path)
    old = _make_leftover(parent, "0a1b2c3d", os.getpid(), 200)
    _age(old, 2)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(old)]
    assert not old.exists()


def _budgeted_reasons(parent):
    """The skip reasons of a sweep run as a round-start begin runs it, with a
    deadline that never passes, so only the walk's own limits can stop it."""
    result = review_scratch.sweep_parent(
        str(parent), OWN, 96, False, [], deadline=review_scratch._monotonic() + 10 ** 6
    )
    return _reasons(result)


def _big_root(parent):
    return make_session_root(parent, "0a1b2c3d", age_hours=200, files=tuple(f"r01/f{i}.txt" for i in range(5)))


def test_the_sweep_command_removes_a_stale_root_past_the_entry_limit(tmp_path, capsys, clock, monkeypatch):
    """The sweep command has no time budget, so it walks a stale root however
    many entries it holds; the entry limit binds only a round-start begin."""
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 3)
    parent = sweep_parent_dir(tmp_path)
    big = _big_root(parent)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(big)], err
    assert not big.exists()


def test_a_round_start_begin_keeps_and_records_a_root_past_the_entry_limit(tmp_path, capsys, clock, monkeypatch):
    """A round-start begin still stops a walk past WALK_LIMIT entries: it keeps
    the root as entry-limit, records it, and the next begin names it from the record."""
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 3)
    parent = sweep_parent_dir(tmp_path)
    big = _big_root(parent)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    kept = f"{review_scratch.UNJUDGED_PREFIX}{_q(big)} without judging it: entry-limit; "
    assert kept + "run the sweep command, which has no entry limit, to judge it" in err, err
    [line] = [x for x in err.splitlines() if x.startswith(kept)]
    assert _peer_review_entry_limit_reason(line, big) == review_scratch.ENTRY_LIMIT_REASON
    assert _own_cache(parent)[big.name]["reason"] == "entry-limit"
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN, "--label", "r02",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert f"{review_scratch.UNJUDGED_PREFIX}{_q(big)} without judging it: entry-limit (cached)" in err, err
    [line] = [x for x in err.splitlines() if x.startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(big)}")]
    assert _peer_review_entry_limit_reason(line, big) == f"{review_scratch.ENTRY_LIMIT_REASON} (cached)"
    assert big.is_dir()


def test_the_sweep_command_judges_again_a_root_recorded_for_the_entry_limit(tmp_path, capsys, clock, monkeypatch):
    """An entry-limit record only spares a round-start begin the walk: the sweep
    command walks the root again, without the entry limit, and removes it."""
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 3)
    parent = sweep_parent_dir(tmp_path)
    big = _big_root(parent)
    _write_own_cache(parent, {big.name: _record_for(big, "entry-limit")})
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert "(cached)" not in err, err
    assert payload["swept"] == [str(big)], err
    assert big.name not in _own_cache(parent)


def _now_box(monkeypatch, start=NOW):
    box = [start]
    monkeypatch.setattr(review_scratch, "_now", lambda: box[0])
    return box


def _live_big_root(parent):
    """A root past the entry limit (with WALK_LIMIT patched to 0) whose only
    recent entry, r01/z.txt, changed an hour before NOW."""
    root = make_session_root(
        parent, "0a1b2c3d", age_hours=200, files=tuple(f"r01/f{i}.txt" for i in range(5)) + ("r01/z.txt",)
    )
    _age(root / "r01" / "z.txt", 1)
    return root


def _walked(monkeypatch):
    """Record the base name of every root or aside judge_liveness_fd walks."""
    real = review_scratch.judge_liveness_fd
    walks = []

    def judge(fd, display, *args, **kwargs):
        walks.append(os.path.basename(display))
        return real(fd, display, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    return walks


_LIVE_TRIGGERS = ["entry-limit", "budget"]


def _record_live_big_root(tmp_path, capsys, monkeypatch, trigger="entry-limit"):
    """The sweep command finds a root live and records it: past the entry limit,
    or (trigger "budget") within it after a round-start begin's walk of it ran
    out of time and recorded it. The root's times are then changed, so the budget
    record's stamps no longer match it."""
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)  # the cache lives in this session's own root
    big = _live_big_root(parent)
    if trigger == "entry-limit":
        monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    else:
        clock = _monotonic_box(monkeypatch)
        _spend_budget_on_walk(monkeypatch, clock, 1)
        rc, _out, err = _begin_own(capsys, parent)
        assert rc == 0, err
        assert _own_cache(parent)[big.name]["reason"] == review_scratch.BUDGET_REASON
        clock[0] = 0.0
        monkeypatch.setattr(review_scratch, "judge_liveness_fd", _REAL_JUDGE)
        os.utime(big, (NOW - 2 * HOUR, NOW - 2 * HOUR))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[big.name].startswith("live: "), payload
    return parent, big, _own_cache(parent)[big.name]


@pytest.mark.parametrize("trigger", _LIVE_TRIGGERS)
def test_a_sweep_that_finds_a_root_live_past_the_entry_limit_spares_begin_the_walk(tmp_path, capsys, monkeypatch, trigger):
    """The sweep command records a root it found live past the entry limit, or
    one a begin's time budget left recorded whatever that record's stamps; a
    round-start begin then neither walks it nor warns about it, and keeps the
    record as it is."""
    _now_box(monkeypatch)
    parent, big, record = _record_live_big_root(tmp_path, capsys, monkeypatch, trigger)
    assert record["reason"] == review_scratch.LIVE_REASON, record
    assert record["when"] == NOW - HOUR, record  # the recent entry's time, not the sweep's
    walks = _walked(monkeypatch)
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert big.name not in walks, walks
    assert str(big) not in err, err
    assert json.loads(out)["swept"] == []
    assert _own_cache(parent)[big.name] == record


def test_a_root_live_within_the_entry_limit_gets_no_live_record(tmp_path, capsys, clock):
    """Only a root a capped begin could not judge gets the live record."""
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)
    big = _live_big_root(parent)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[big.name].startswith("live: "), payload
    assert big.name not in _own_cache(parent)



@pytest.mark.parametrize(
    "reason, stale_stamps",
    [("no-marker", False), ("entry-limit", False), ("no-evidence: nothing to date", True)],
    ids=["no-marker", "entry-limit", "no-evidence-changed"],
)
def test_a_record_of_another_reason_gives_a_root_found_live_no_live_record(tmp_path, capsys, clock, reason, stale_stamps):
    """Only a budget record or an earlier live record makes the sweep command
    record a root it finds live within the entry limit; a cached record of any
    other reason that the walk goes past leaves no record."""
    parent = sweep_parent_dir(tmp_path)
    big = _live_big_root(parent)
    record = _record_for(big, reason)
    if stale_stamps:
        record["mtime_ns"] -= 1  # the root changed since, so the record no longer keeps it
    _write_own_cache(parent, {big.name: record})
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[big.name].startswith("live: "), payload
    assert big.name not in _own_cache(parent), _own_cache(parent)

@pytest.mark.parametrize("trigger", _LIVE_TRIGGERS)
@pytest.mark.parametrize("past_expiry", [False, True], ids=["last-second-held", "lapsed"])
def test_begin_walks_a_live_recorded_root_again_once_it_could_be_stale(tmp_path, capsys, monkeypatch, past_expiry, trigger):
    """The live record lapses when the root could first be stale: its recent
    entry's time plus the orphan age. One second before, begin still skips the
    root; from then on it walks it and warns again."""
    box = _now_box(monkeypatch)
    parent, big, record = _record_live_big_root(tmp_path, capsys, monkeypatch, trigger)
    lapse = record["when"] + review_scratch.DEFAULT_ORPHAN_HOURS * HOUR
    box[0] = lapse if past_expiry else lapse - 1
    walks = _walked(monkeypatch)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    warned = f"{review_scratch.UNJUDGED_PREFIX}{_q(big)} without judging it: entry-limit; " in err
    # Within the entry limit, begin's own walk finds the root live without a warning.
    assert (big.name in walks, warned) == (past_expiry, past_expiry and trigger == "entry-limit"), (walks, err)
    assert big.is_dir()


@pytest.mark.parametrize("trigger", _LIVE_TRIGGERS)
@pytest.mark.parametrize("change", ["live-again", "stale"])
def test_the_sweep_command_judges_a_live_recorded_root_again(tmp_path, capsys, monkeypatch, change, trigger):
    """The sweep command never honours the live record: it walks the root
    again, re-dates the record when the root is still live past the entry
    limit, and removes the root once it is stale, while the record still
    holds for begin."""
    _now_box(monkeypatch)
    parent, big, record = _record_live_big_root(tmp_path, capsys, monkeypatch, trigger)
    recent = big / "r01" / "z.txt"
    _age(recent, 0.5 if change == "live-again" else 200)
    stamps = os.stat(big)
    assert (record["mtime_ns"], record["ctime_ns"]) == (stamps.st_mtime_ns, stamps.st_ctime_ns)
    walks = _walked(monkeypatch)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert big.name in walks, walks
    if change == "live-again":
        # Re-dated by the walk's fresh entry, whichever trigger first recorded it.
        assert _own_cache(parent)[big.name]["reason"] == review_scratch.LIVE_REASON
        assert _own_cache(parent)[big.name]["when"] == NOW - HOUR / 2
        assert big.is_dir()
        assert big.is_dir()
    else:
        assert payload["swept"] == [str(big)], payload
        assert not big.exists() and big.name not in _own_cache(parent)


@pytest.mark.parametrize("trigger", _LIVE_TRIGGERS)
@pytest.mark.parametrize("change", ["new-entry", "touched"])
def test_more_activity_at_the_root_keeps_its_live_record(tmp_path, capsys, monkeypatch, change, trigger):
    """The live record matches the root by device and inode only: a new entry
    in the root, or a change to its times, only shows more activity, so begin
    still neither walks the root nor warns about it."""
    _now_box(monkeypatch)
    parent, big, record = _record_live_big_root(tmp_path, capsys, monkeypatch, trigger)
    if change == "new-entry":
        (big / "new.txt").write_text("x", encoding="utf-8")
        _age(big / "new.txt", 200)
    else:
        os.utime(big, (NOW - 3 * HOUR, NOW - 3 * HOUR))
    assert (os.stat(big).st_mtime_ns, os.stat(big).st_ctime_ns) != (record["mtime_ns"], record["ctime_ns"])
    walks = _walked(monkeypatch)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert big.name not in walks, walks
    assert str(big) not in err, err


@pytest.mark.parametrize("trigger", _LIVE_TRIGGERS)
def test_a_replaced_root_voids_its_live_record(tmp_path, capsys, monkeypatch, trigger):
    """A different directory at the root's name (a new inode) is not the root
    the sweep command found live, so begin walks it (and, past the entry limit,
    warns) again."""
    _now_box(monkeypatch)
    parent, big, record = _record_live_big_root(tmp_path, capsys, monkeypatch, trigger)
    os.rename(big, tmp_path / "old-root")
    _live_big_root(parent)
    assert os.stat(big).st_ino != record["ino"]
    walks = _walked(monkeypatch)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert big.name in walks, walks
    warned = f"{review_scratch.UNJUDGED_PREFIX}{_q(big)} without judging it: entry-limit; " in err
    assert warned is (trigger == "entry-limit"), err


def _visits_to_fresh(monkeypatch, capsys, parent, root):
    """The entries the sweep command's walk of ROOT counts up to its fresh entry."""
    real = review_scratch.judge_liveness_fd
    seen = []

    def judge(fd, display, *args, **kwargs):
        facts = kwargs.get("facts")
        if os.path.basename(display) == root.name and facts and "walk_on" in facts:
            walk_on = facts["walk_on"]

            def counted(visited):  # the walk asks walk_on once, at its first fresh entry
                seen.append(visited)
                return walk_on(visited)

            facts["walk_on"] = counted
        return real(fd, display, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    rc, payload, err = _sweep(capsys, parent)
    monkeypatch.setattr(review_scratch, "judge_liveness_fd", real)
    assert rc == 0, err
    assert _reasons(payload)[root.name].startswith("live: "), payload
    assert len(seen) == 1, seen
    return seen[0]


@pytest.mark.parametrize("past_limit", [True, False], ids=["one-past-the-limit", "at-the-limit"])
def test_the_live_record_starts_exactly_where_begins_entry_limit_does(tmp_path, capsys, monkeypatch, past_limit):
    """A root whose fresh entry is the entry just past the limit is one a capped
    begin stops on and warns about, and it gets the live record; one whose fresh
    entry is the last entry within the limit is judged live by begin itself, and
    gets none."""
    _now_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)
    big = _live_big_root(parent)
    visits = _visits_to_fresh(monkeypatch, capsys, parent, big)
    assert big.name not in _own_cache(parent)  # within the default limit
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", visits - 1 if past_limit else visits)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    warned = f"{review_scratch.UNJUDGED_PREFIX}{_q(big)} without judging it: entry-limit; " in err
    assert warned is past_limit, err
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert (big.name in _own_cache(parent)) is past_limit, _own_cache(parent)


def test_a_live_record_for_an_entry_dated_ahead_is_dated_by_the_sweep(tmp_path, capsys, monkeypatch):
    """An entry dated less than 1 h ahead still shows the root live; the record
    takes the sweep's own time instead of that future time, so begin skips the
    root from the start instead of walking and warning until the time arrives."""
    _now_box(monkeypatch)
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)
    big = _live_big_root(parent)
    _age(big / "r01" / "z.txt", -0.5)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[big.name].startswith("live: "), payload
    assert _own_cache(parent)[big.name]["when"] == NOW
    walks = _walked(monkeypatch)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert big.name not in walks, walks
    assert str(big) not in err, err


def _two_fresh_root(parent, newer_hours):
    """A root whose walk reaches an older fresh entry first: a.txt (2 h old) at
    its top level, scanned before the subdirectory r01, whose z.txt is
    NEWER_HOURS old (negative: dated ahead)."""
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("a.txt", "r01/z.txt"))
    _age(root / "a.txt", 2)
    _age(root / "r01" / "z.txt", newer_hours)
    return root


@pytest.mark.parametrize(
    "newer_hours, when",
    [(0.5, NOW - HOUR / 2), (-0.5, NOW), (-2, NOW - 2 * HOUR)],
    ids=["newest-counted", "dated-ahead-capped", "far-ahead-not-counted"],
)
def test_a_live_record_is_dated_by_the_newest_counted_entry(tmp_path, capsys, monkeypatch, newer_hours, when):
    """The sweep command walks a root it records live up to WALK_ON_LIMIT entries
    past the first fresh one and dates the record by the newest counted entry it
    reached, not the first fresh one; an
    entry dated less than 1 h ahead counts at the sweep's own time, and one
    further ahead does not count."""
    _now_box(monkeypatch)
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)
    root = _two_fresh_root(parent, newer_hours)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name].startswith("live: "), payload
    record = _own_cache(parent)[root.name]
    assert (record["reason"], record["when"]) == (review_scratch.LIVE_REASON, when), record


def test_a_live_verdict_names_the_first_fresh_entry_the_walk_reached(tmp_path, capsys, monkeypatch):
    """The walk a live record continues still reports the first fresh entry it
    reached (the top-level a.txt), not a later one it counted (r01/z.txt)."""
    _now_box(monkeypatch)
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)
    root = _two_fresh_root(parent, 0.5)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == f"live: {root / 'a.txt'}", payload


def test_a_live_record_is_dated_by_a_subdirectory_newer_than_every_file(tmp_path, capsys, monkeypatch):
    """A session root's directories count: a subdirectory dated after every
    file in the root dates the live record."""
    _now_box(monkeypatch)
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("a.txt", "r01/x.txt"))
    _age(root / "a.txt", 2)
    _age(root / "r01" / "x.txt", 3)
    _age(root / "r01", 0.5)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name].startswith("live: "), payload
    assert _own_cache(parent)[root.name]["when"] == NOW - HOUR / 2


@needs_non_root
def test_a_live_record_is_dated_by_an_unsearchable_directorys_change_time(tmp_path, capsys, monkeypatch):
    """An unsearchable, unreadable directory counts as an entry dated by the later
    of its modification and change times, so when its change time (the chmod
    that made it unsearchable) is the newest time in the root, it dates the live
    record the sweep command writes."""
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", files=("a.txt", "r01/x.txt", "r01/sub/f.txt"))
    sub = root / "r01" / "sub"
    start = time.time()
    for path, hours in (
        (root / review_scratch.SESSION_MARKER, 2), (root / "a.txt", 2), (root / "r01" / "x.txt", 3),
        (sub / "f.txt", 5), (sub, 5), (root / "r01", 4),
    ):
        os.utime(path, (start - hours * HOUR, start - hours * HOUR))
    os.chmod(sub, 0o000)  # its change time is now the newest time in the root
    changed = os.lstat(sub).st_ctime
    now = time.time()
    monkeypatch.setattr(review_scratch, "_now", lambda: now)
    try:
        rc, payload, err = _sweep(capsys, parent)
    finally:
        os.chmod(sub, 0o700)
    assert rc == 0, err
    assert _reasons(payload)[root.name].startswith("live: "), payload
    assert _own_cache(parent)[root.name]["when"] == changed


def test_begin_never_writes_a_live_record_even_after_a_budget_record(tmp_path, capsys, monkeypatch):
    """Only the sweep command records a root live. A round-start begin that
    finds a root live within its budget, while the root still holds a lapsed
    budget record, records nothing for it: it neither carries the lapsed
    record nor writes a live one."""
    _now_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("a.txt",))
    _age(root / "a.txt", 1)
    lapsed = NOW - 2 * review_scratch.DEFAULT_ORPHAN_HOURS * HOUR
    _write_own_cache(parent, {root.name: _record_for(root, review_scratch.BUDGET_REASON, when=lapsed)})
    rc, out, err = _begin_own(capsys, parent, "--orphan-hours", str(review_scratch.DEFAULT_ORPHAN_HOURS))
    assert rc == 0, err
    assert root.is_dir()
    assert root.name not in _own_cache(parent), _own_cache(parent)


@needs_non_root
def test_a_live_records_walk_stops_at_a_keep_condition_and_stays_live(tmp_path, capsys, monkeypatch):
    """A keep condition the walk meets after the first fresh entry ends the
    walk but not the live verdict: the record is dated by the newest entry
    counted before it, here the older a.txt, since r01 cannot be read."""
    _now_box(monkeypatch)
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)
    root = _two_fresh_root(parent, 0.5)
    os.chmod(root / "r01", 0o000)
    try:
        rc, payload, err = _sweep(capsys, parent)
    finally:
        os.chmod(root / "r01", 0o700)
    assert rc == 0, err
    assert _reasons(payload)[root.name].startswith("live: "), payload
    assert _own_cache(parent)[root.name]["when"] == NOW - 2 * HOUR


@pytest.mark.parametrize("past_bound", [True, False], ids=["newer-entry-past-the-bound", "newer-entry-at-the-bound"])
def test_a_live_records_walk_stops_past_the_first_fresh_entry_plus_the_bound(tmp_path, capsys, monkeypatch, past_bound):
    """The walk a live record continues stops once it visits more than
    WALK_ON_LIMIT entries past the first fresh one, and the record is dated by
    the newest entry it reached: r01/z.txt, listed after the top level, dates the
    record only when it lies within the bound of the top-level a.txt."""
    _now_box(monkeypatch)
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)
    root = _two_fresh_root(parent, 0.5)
    top = [entry.name for entry in os.scandir(root)]
    distance = len(top) + 1 - (top.index("a.txt") + 1)  # z.txt is the first entry after the top level
    monkeypatch.setattr(review_scratch, "WALK_ON_LIMIT", distance - 1 if past_bound else distance)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == f"live: {root / 'a.txt'}", payload
    record = _own_cache(parent)[root.name]
    when = NOW - 2 * HOUR if past_bound else NOW - HOUR / 2
    assert (record["reason"], record["when"]) == (review_scratch.LIVE_REASON, when), record


@pytest.mark.parametrize("caller", ["sweep-command", "begin"])
def test_a_walk_that_records_nothing_still_stops_at_the_first_fresh_entry(tmp_path, capsys, monkeypatch, caller):
    """Only a walk whose live verdict the sweep command will record goes on to
    the end: the sweep command's walk of a root it will not record, and every
    round-start begin's walk, stop at the first fresh entry, so a.txt at the
    top level ends the walk before r01 is listed."""
    _now_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)
    root = _two_fresh_root(parent, 0.5)
    real_judge, real_scandir = review_scratch.judge_liveness_fd, review_scratch.os.scandir
    listings = []
    judging = [False]

    def scandir(target):
        if judging[0]:
            listings.append(target)
        return real_scandir(target)

    def judge(fd, display, *args, **kwargs):
        judging[0] = os.path.basename(display) == root.name
        try:
            return real_judge(fd, display, *args, **kwargs)
        finally:
            judging[0] = False

    monkeypatch.setattr(review_scratch.os, "scandir", scandir)
    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    rc, _out, err = _sweep(capsys, parent) if caller == "sweep-command" else _begin_own(capsys, parent)
    assert rc == 0, err
    assert len(listings) == 1, listings  # the root itself; r01 is never listed
    assert root.name not in _own_cache(parent)


def test_a_moved_aside_root_found_live_past_the_entry_limit_gets_no_live_record(tmp_path, capsys, monkeypatch):
    """Only a root gets the live record: an aside a dead sweeper left, found
    live past the entry limit (and not restored, having no marker), is judged
    again by every sweep."""
    _now_box(monkeypatch)
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    parent = sweep_parent_dir(tmp_path)
    (parent / f"pact-review-{OWN}").mkdir(mode=0o700)
    leftover = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-{LEFTOVER_SUFFIX}"
    (leftover / "r01").mkdir(mode=0o700, parents=True)
    for name in ("old.txt", "z.txt"):
        (leftover / "r01" / name).write_text("x", encoding="utf-8")
    _age(leftover / "r01" / "old.txt", 200)
    _age(leftover / "r01" / "z.txt", 1)
    _age(leftover / "r01", 200)
    _age(leftover, 2)  # past the leftover's active window
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[leftover.name].startswith("live: "), payload
    assert leftover.is_dir()
    assert leftover.name not in _own_cache(parent), _own_cache(parent)


def test_the_aside_name_is_unique_per_sweep(tmp_path, capsys, clock, monkeypatch):
    """The aside name carries a random suffix, so a name left by an earlier
    sweeper with the same PID never blocks or collides with this one."""
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    older = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{os.getpid()}"
    older.mkdir(mode=0o700)
    real_rename = os.rename
    targets = []

    def recording_rename(src, dst, *args, **kwargs):
        targets.append(os.fspath(dst))
        return real_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "_native_noreplace", lambda: None)  # forward rename via os.rename
    monkeypatch.setattr(review_scratch.os, "rename", recording_rename)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(stale)]
    assert len(targets) == 1
    match = review_scratch.SWEEP_LEFTOVER_RE.fullmatch(targets[0])
    assert match and match.group(2) == str(os.getpid())
    assert older.is_dir()


# ---------------------------------------------------------------------------
# One regression arm per behaviour change.
# ---------------------------------------------------------------------------


class _SortedScandir:
    """os.scandir with entries in name order, so a walk's visiting order is fixed."""

    def __init__(self, inner):
        self._inner = inner
        entries: list[os.DirEntry[str]] = list(inner)
        self._entries = iter(sorted(entries, key=lambda entry: entry.name))

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._entries)

    def close(self):
        self._inner.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False


def test_walk_limit_is_one_million():
    """The cap is high enough for a real dead root (261294 entries measured)."""
    assert review_scratch.WALK_LIMIT == 1_000_000


def test_walk_on_limit_is_one_hundred_thousand():
    """The CHANGELOG states this bound as a number."""
    assert review_scratch.WALK_ON_LIMIT == 100_000


def test_the_walk_stops_at_the_first_fresh_entry(tmp_path, capsys, clock, monkeypatch):
    """A fresh entry ends the walk before the cap is reached."""
    real_scandir = os.scandir
    monkeypatch.setattr(review_scratch.os, "scandir", lambda fd: _SortedScandir(real_scandir(fd)))
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 3)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(
        parent, "0a1b2c3d", age_hours=200,
        files=("r01/a-fresh.txt",) + tuple(f"r01/old{i}.txt" for i in range(5)),
    )
    os.utime(root / "r01" / "a-fresh.txt", (NOW, NOW))
    assert _budgeted_reasons(parent)[root.name] == f"live: {root / 'r01' / 'a-fresh.txt'}"


def test_a_lane_begin_does_not_sweep(tmp_path, capsys, monkeypatch):
    """Only the round-start begin sweeps; a lane begin reports swept=[]."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--lane", "reviewer", "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert json.loads(out)["swept"] == []
    assert "sweep parent=" not in err
    assert stale.is_dir()
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert json.loads(out)["swept"] == [str(stale)]

RECREATED_ROUND_TAIL = (
    "send the rebuild message to the round's reviewers already dispatched"
)


BEGIN_JSON_KEYS = {"root", "round_dir", "scratch_dir", "tmp", "tmpdir_len", "pruned", "swept", "lane", "lane_tmp"}


@pytest.mark.parametrize("case, expected_rc, warns", [
    ("lane-no-root", review_scratch.OK, True),
    ("lane-root-swept", review_scratch.OK, True),
    ("lane-round-removed", review_scratch.OK, True),
    ("lane-existing-round", review_scratch.OK, False),
    ("round-start-no-root", review_scratch.OK, False),
    ("round-start-after-sweep", review_scratch.OK, False),
    ("lane-below-threshold", review_scratch.BELOW_THRESHOLD, False),
    ("lane-root-moved-before-round", review_scratch.REFUSED, False),
])
def test_a_lane_begin_that_recreates_its_round_warns(tmp_path, capsys, monkeypatch, case, expected_rc, warns):
    """A --lane begin that has to create its round warns that the round was missing;
    one into an existing round, any round-start begin, and a lane begin that exits
    3 or is refused after deciding to create the round do not. A begin that creates
    its round prints exactly the JSON keys begin --help documents."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    base = ["begin", "--root", str(root), "--session", OWN, "--label", "r01", "--min-free-gb", "0"]
    lane = ["--lane", "warm"]
    if case not in ("lane-no-root", "round-start-no-root"):
        rc, _, err = run(capsys, *base)
        assert rc == 0, err
        if case in ("lane-root-swept", "round-start-after-sweep"):
            shutil.rmtree(root)
        elif case in ("lane-round-removed", "lane-below-threshold", "lane-root-moved-before-round"):
            shutil.rmtree(root / "r01")
    args = [*base, *(lane if case.startswith("lane") else [])]
    if case == "lane-below-threshold":
        args[args.index("--min-free-gb") + 1] = "1000000"
    elif case == "lane-root-moved-before-round":
        aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-{os.getpid()}-0badc0de"
        real_measure = review_scratch.measure_free

        def moved_by_a_sweeper(path):
            os.rename(root, aside)
            return real_measure(path)

        monkeypatch.setattr(review_scratch, "measure_free", moved_by_a_sweeper)
    rc, out, err = run(capsys, *args)
    assert rc == expected_rc, err
    if expected_rc != review_scratch.OK:
        assert out == "", out
        assert "recreated it empty" not in err, err
        return
    payload = json.loads(out)
    assert set(payload) == BEGIN_JSON_KEYS | ({"lane_tmp_len"} if case.startswith("lane") else set()), payload
    names = ("scratch_dir", "lane", "lane_tmp") if case.startswith("lane") else ("scratch_dir",)
    assert all(_peer_review_trigger(name) in payload for name in names), payload
    line = (
        f"review-scratch: warning: round r01 was missing and this --lane begin recreated it empty: "
        f"{_q(payload['round_dir'])}; {RECREATED_ROUND_TAIL}"
    )
    assert (line in err) is warns, err
    assert (f"this --lane begin {_peer_review_trigger('recreated it empty')}: " in err) is warns, err
    if not warns:
        assert "recreated it empty" not in err, err


@needs_non_root
def test_an_unreadable_subdirectory_keeps_a_root_unjudged_and_cached(tmp_path, capsys, clock):
    """A subdirectory the sweep cannot read but someone may search (mode 0300)
    gives no age to trust: the root is kept without judging it ('cannot judge:
    unreadable directory PATH'), the keep is recorded, and the next sweep
    reports it '(cached)'."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)  # the record lives in your own root
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/old.txt", "r01/locked/f.txt"))
    locked = root / "r01" / "locked"
    _age(locked / "f.txt", 200)
    _age(locked, 200)
    os.chmod(locked, 0o300)
    reason = f"cannot judge: unreadable directory {_q(locked)}"
    try:
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert payload["swept"] == [] and _reasons(payload)[root.name] == reason, payload
        assert _kept_line(root, reason) in err, err
        assert _own_cache(parent)[root.name]["reason"] == reason
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert _reasons(payload)[root.name] == f"{reason} (cached)", payload
    finally:
        os.chmod(locked, 0o700)
    assert (root / "r01" / "old.txt").is_file()


@needs_non_root
def test_an_unreadable_subdirectory_outranks_contents_dated_ahead(tmp_path, capsys, clock):
    """With only contents dated ahead and an unreadable subdirectory, the root
    is kept as 'cannot judge: unreadable directory', not no-evidence."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", marker=False, files=("r01/locked/f.txt",))
    _date_subdirs(root, NOW + AHEAD)  # ignored when listed and when judged unreadable
    os.chmod(root / "r01" / "locked", 0o300)
    try:
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert _reasons(payload)[root.name] == f"cannot judge: unreadable directory {_q(root / 'r01' / 'locked')}"
    finally:
        os.chmod(root / "r01" / "locked", 0o700)


def test_a_dead_leftover_with_only_directories_is_removed(tmp_path, capsys, clock, monkeypatch):
    """A leftover past the PID/activity gate needs no counted file to be removed."""
    parent = sweep_parent_dir(tmp_path)
    leftover = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-{LEFTOVER_SUFFIX}"
    (leftover / "r01" / "lane").mkdir(mode=0o700, parents=True)
    os.chmod(leftover, 0o700)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(leftover)]
    assert not leftover.exists()


@pytest.mark.parametrize("hours", [None, "24", "48"])
def test_the_free_space_hint_never_offers_a_shorter_age(tmp_path, capsys, monkeypatch, hours):
    """Begin never suggests a sweep at an idle age below the default,
    and a sweep that found only this session's own root offers no command at all."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _path: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    age = [] if hours is None else ["--orphan-hours", hours]
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "15", *age,
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    shown = hours or "96"
    assert f"other sessions' review roots under {_q(parent)} are swept after {shown} h idle" in err, err
    assert "--orphan-hours 24" not in err, err
    assert "shorter idle age" not in err, err
    assert f"{shlex.quote(os.path.abspath(review_scratch.__file__))} sweep" not in err, err


# The exit-3 note on roots kept for a lasting reason; format with n, the count.
_LASTING_HINT = (
    "; the sweep kept {n} root(s) without judging them for a lasting reason (listed below); no idle age "
    "removes one other than one whose warning says a later sweep removes it once its future-dated contents "
    "plus the orphan age pass, or the entry limit, which the sweep command judges again"
)


@pytest.mark.parametrize("hours", [None, "48"])
@pytest.mark.parametrize("keep", ["entry-limit", "no-marker"])
def test_the_free_space_hint_offers_a_re_check_for_roots_kept_without_judging(
    tmp_path, capsys, monkeypatch, hours, keep
):
    """A root the sweep kept at its entry limit gets the command that re-checks
    it, repeating --orphan-hours only when begin was given it; a no-marker root
    changed over an hour ago keeps the lasting-reason note but gets no re-check
    command, since a re-check would only keep it again. The note exempts roots
    kept for contents dated in the future."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _path: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    if keep == "entry-limit":
        monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
        kept = make_session_root(parent, "0a1b2c3d", age_hours=200)
    else:
        kept = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("loose.txt",))
    root = parent / f"pact-review-{OWN}"
    age = [] if hours is None else ["--orphan-hours", hours]
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "15", *age,
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    command = f"python3 {shlex.quote(os.path.abspath(review_scratch.__file__))} sweep --session {OWN} --parent {shlex.quote(str(parent))}"
    suffix = "" if hours is None else f" --orphan-hours {hours}"
    if keep == "entry-limit":
        assert _LASTING_HINT.format(n=1) + f"; to re-check them run: {command}{suffix}\n" in err, err
        assert f"; {_peer_review_trigger('to re-check them run:')} {command}" in err, err
        assert f"{review_scratch.UNJUDGED_PREFIX}{_q(kept)} without judging it: entry-limit" in err, err
        assert err.count("--orphan-hours") == (0 if hours is None else 1), err
    else:
        assert _LASTING_HINT.format(n=1) + "\n" in err, err
        assert "to re-check them run" not in err and command not in err, err
        assert f"{review_scratch.UNJUDGED_PREFIX}{_q(kept)} without judging it: no-marker" in err, err
        assert "--orphan-hours" not in err, err
    assert "passing reason" not in err, err
    assert "kept for a lasting reason, and a later sweep" not in err, err
    assert "--orphan-hours 24" not in err, err
    assert "and no idle age removes those" not in err, err
    assert kept.is_dir()


_NO_COMMAND_TAIL = " (no runnable command is printed, since the parent or the script path holds a non-printable character)"


@pytest.mark.parametrize(
    ("where", "name", "hours", "branch"),
    [
        ("parent", "par\nent; é", None, "re-check"),
        ("parent", "ta\tb", "48", "re-check"),
        ("parent", "es\x1bc", None, "finish"),
        ("script", "ta\tb", None, "re-check"),
    ],
    ids=["newline-parent", "tab-parent-with-age", "escape-parent-finish", "tab-script-path"],
)
def test_an_exit3_hint_prints_no_runnable_command_for_a_non_printable_character(
    tmp_path, capsys, monkeypatch, where, name, hours, branch
):
    """When the parent or the script path holds a character str.isprintable()
    rejects, the free-space refusal names the sweep command with the JSON-quoted
    parent instead of printing a shell command, after the same words, so the
    refused: line stays one line; an explicit --orphan-hours is still repeated."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _path: types.SimpleNamespace(free=1))
    if where == "parent":
        parent = tmp_path / name
        parent.mkdir(mode=0o700)
    else:
        parent = sweep_parent_dir(tmp_path)
        monkeypatch.setattr(review_scratch, "__file__", str(tmp_path / name / "review_scratch.py"))
    if branch == "re-check":
        monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
        make_session_root(parent, "0a1b2c3d", age_hours=200)
        words = "; to re-check them run: "
    else:
        clock = _monotonic_box(monkeypatch)
        first = make_session_root(parent, "0a1b2c3d", age_hours=200)
        make_session_root(parent, "0b1b2c3d", age_hours=200, files=("f.txt",))
        real = review_scratch._sweep_one

        def spend_after_first(parent_fd, pdisp, root_name, *args, **kwargs):
            outcome = real(parent_fd, pdisp, root_name, *args, **kwargs)
            if root_name == first.name:
                clock[0] = review_scratch.SWEEP_BUDGET_SECONDS
            return outcome

        monkeypatch.setattr(review_scratch, "_sweep_one", spend_after_first)
        words = "; to finish it run: "
    root = parent / f"pact-review-{OWN}"
    age = [] if hours is None else ["--orphan-hours", hours]
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "15", *age,
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    refused = [line for line in err.splitlines() if line.startswith("review-scratch: refused: ")]
    assert len(refused) == 1, err
    suffix = "" if hours is None else f" --orphan-hours {hours}"
    named = f"{words}the sweep command with --session {OWN} --parent {_q(parent)}{suffix}{_NO_COMMAND_TAIL}"
    assert named in refused[0], refused[0]
    assert "python3 " not in err, err
    assert all(line.startswith("review-scratch: ") for line in err.splitlines()), err
    if where == "parent":
        assert str(parent) not in err, err  # the raw parent never reaches stderr


@pytest.mark.parametrize("mix", ["new-root-only", "new-root-and-one-off", "new-root-and-lasting"])
def test_an_exit3_hint_never_counts_a_root_in_the_making_as_a_lasting_keep(tmp_path, capsys, monkeypatch, mix):
    """A root kept because another session's begin may still be making it is
    kept for a passing reason, like one kept for a one-off error: the
    free-space refusal counts it apart from the lasting keeps and says a later
    sweep judges it again. With only passing keeps it offers no re-check command
    and no lasting-reason advice; with a lasting keep beside it, each count
    names only its own roots."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _path: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    young = make_session_root(parent, "0a1b2c3d", marker=False, files=("junk/f.txt",))
    lasting = None
    if mix == "new-root-and-lasting":
        lasting = make_session_root(parent, "0a1b2c3e", age_hours=200)
        (lasting / review_scratch.SESSION_MARKER).write_text("deadbeef\n", encoding="utf-8")
    one_off = None
    if mix == "new-root-and-one-off":
        # Only busy.txt counts: the marker is hard-linked, and no directory is there to date.
        one_off = make_session_root(parent, "0a1b2c3f", files=("busy.txt",))
        os.link(one_off / review_scratch.SESSION_MARKER, tmp_path / "marker-link")

        def emfile(_fd):
            raise OSError(errno.EMFILE, "Too many open files")

        _wrap_module_stat(monkeypatch, "busy.txt", emfile)
    changed = os.stat(young).st_ctime
    monkeypatch.setattr(review_scratch, "_now", lambda: changed + 60)
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN, "--label", "r01",
        "--min-free-gb", "15",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    refusal = err.splitlines()[0]
    passing = (
        f"; the sweep kept {1 if one_off is None else 2} root(s) without judging them for a passing reason "
        "(listed below); a later sweep judges them again"
    )
    command = f"python3 {shlex.quote(os.path.abspath(review_scratch.__file__))} sweep --session {OWN} --parent {shlex.quote(str(parent))}"
    if lasting is None:
        assert refusal.endswith(f"swept after 96 h idle{passing}"), refusal
        assert "lasting reason" not in refusal and "no idle age removes" not in refusal, refusal
        assert "to re-check them run" not in refusal and " sweep --session " not in refusal, refusal
        if one_off is not None:
            assert f"{review_scratch.UNJUDGED_PREFIX}{_q(one_off)} without judging it: cannot judge: " in err, err
    else:
        # A marker mismatch would only be kept again, so no re-check command is offered.
        assert refusal.endswith(_LASTING_HINT.format(n=1) + passing), refusal
        assert "to re-check them run" not in refusal and " sweep --session " not in refusal, refusal
        assert f"{review_scratch.UNJUDGED_PREFIX}{_q(lasting)} without judging it: marker mismatch" in err, err
    assert "by hand" not in refusal, refusal
    assert (
        f"{review_scratch.UNJUDGED_PREFIX}{_q(young)} without judging it: {review_scratch.NEW_ROOT_REASON}; "
        "another session's begin may still be making it, so a later sweep judges it again"
    ) in err, err
    assert young.is_dir() and all(kept is None or kept.is_dir() for kept in (lasting, one_off))


@pytest.mark.parametrize("keeps", ["marker-mismatch", "entry-limit", "both"])
def test_the_free_space_hint_offers_a_re_check_only_for_a_root_it_can_change(tmp_path, capsys, monkeypatch, keeps):
    """A re-check judges again only a root kept at the entry limit: with only a
    root kept for another lasting reason (another session's marker) the refusal
    names no sweep command, and with an entry-limit keep beside it, it does."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _path: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    kept = []
    if keeps != "entry-limit":
        foreign = make_session_root(parent, "0a1b2c3e", age_hours=200)
        (foreign / review_scratch.SESSION_MARKER).write_text("deadbeef\n", encoding="utf-8")
        _age(foreign / review_scratch.SESSION_MARKER, 200)
        kept.append(foreign)
    if keeps != "marker-mismatch":
        monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
        kept.append(make_session_root(parent, "0a1b2c3d", age_hours=200))
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN, "--label", "r01",
        "--min-free-gb", "15",
    )
    assert (rc, out) == (review_scratch.BELOW_THRESHOLD, ""), err
    refusal = err.splitlines()[0]
    command = f"python3 {shlex.quote(os.path.abspath(review_scratch.__file__))} sweep --session {OWN} --parent {shlex.quote(str(parent))}"
    assert _LASTING_HINT.format(n=len(kept)) in refusal, refusal
    if keeps == "marker-mismatch":
        assert refusal.endswith(_LASTING_HINT.format(n=1)), refusal
        assert "to re-check them run" not in err and command not in err, err
    else:
        assert refusal.endswith(_LASTING_HINT.format(n=len(kept)) + f"; to re-check them run: {command}"), refusal
    assert all(root.is_dir() for root in kept)



# The errnos a later sweep would likely not hit again; any other keeps a root for good.
_TRANSIENT = {errno.EMFILE, errno.ENFILE, errno.ENOMEM, errno.EINTR, errno.EAGAIN}


def test_the_transient_errnos_are_exactly_the_one_off_ones():
    """The pre-walk keep sites treat exactly these errnos as one-off."""
    assert review_scratch.TRANSIENT_ERRNOS == _TRANSIENT


@pytest.mark.parametrize(
    "site, code",
    [(site, code) for site in ("lstat", "open", "fstat", "listing") for code in (errno.EMFILE, errno.EACCES)]
    + [("open", code) for code in (errno.ENFILE, errno.ENOMEM, errno.EINTR, errno.EAGAIN)],
    ids=lambda value: errno.errorcode[value] if isinstance(value, int) else value,
)
def test_an_error_before_the_walk_is_kept_for_its_errno(tmp_path, capsys, monkeypatch, site, code):
    """An error reading, opening or listing a root before its walk is kept like
    one during the walk: a transient errno (EMFILE at every site, and each other
    transient errno at the open) is not recorded, its
    warning says a later sweep judges it again, and the free-space refusal counts
    it as a passing keep with no command; any other errno (EACCES here) keeps the
    by-hand advice and counts as a lasting keep with the re-check command."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    # The rNN listing runs only for a root with no marker.
    root = make_session_root(parent, "0a1b2c3d", marker=site != "listing", files=("junk/f.txt",))
    changed = os.stat(root).st_ctime
    # Past the new-root window, so a no-marker root is listed, not kept as one in the making.
    monkeypatch.setattr(review_scratch, "_now", lambda: changed + review_scratch.NEW_ROOT_SECONDS + 60)
    failure = OSError(code, os.strerror(code))
    if site == "lstat":
        real_stat = os.stat

        def stat(path, *args, **kwargs):
            if path == root.name and kwargs.get("dir_fd") is not None:
                raise failure
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch.os, "stat", stat)
    elif site in ("open", "fstat"):
        real_open, real_fstat = os.open, os.fstat
        opened = []

        def open_(path, flags, *args, **kwargs):
            if path == root.name and kwargs.get("dir_fd") is not None:
                if site == "open":
                    raise failure
                fd = real_open(path, flags, *args, **kwargs)
                opened.append(fd)
                return fd
            return real_open(path, flags, *args, **kwargs)

        def fstat(fd):
            if opened and fd == opened[0]:
                opened.clear()  # once: the number may be reused after the close
                raise failure
            return real_fstat(fd)

        monkeypatch.setattr(review_scratch.os, "open", open_)
        monkeypatch.setattr(review_scratch.os, "fstat", fstat)
    else:
        def listing(_fd):
            raise failure

        monkeypatch.setattr(review_scratch, "_has_round_dir", listing)
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN, "--label", "r01",
        "--min-free-gb", "15",
    )
    assert (rc, out) == (review_scratch.BELOW_THRESHOLD, ""), err
    reason = {
        "lstat": "unreadable: ", "open": "cannot open: ", "fstat": f"cannot judge: {_q(root)}: ",
        "listing": f"cannot judge: {_q(root)}: ",
    }[site] + str(failure)
    line = f"{review_scratch.UNJUDGED_PREFIX}{_q(root)}{review_scratch.UNJUDGED_MARK}{reason}; "
    refusal = err.splitlines()[0]
    command = f"python3 {shlex.quote(os.path.abspath(review_scratch.__file__))} sweep --session {OWN} --parent {shlex.quote(str(parent))}"
    if code in _TRANSIENT:
        assert line + "not recorded, so a later sweep judges it again\n" in err, err
        assert refusal.endswith(
            "; the sweep kept 1 root(s) without judging them for a passing reason (listed below); "
            "a later sweep judges them again"
        ), refusal
        assert "lasting reason" not in refusal and " sweep --session " not in refusal, refusal
    else:
        assert line + "remove it by hand once its session is dead\n" in err, err
        # A lasting error would only keep the root again, so no re-check command is offered.
        assert refusal.endswith(_LASTING_HINT.format(n=1)), refusal
        assert " sweep --session " not in refusal and command not in err, refusal
        assert "passing reason" not in refusal, refusal
    assert not (parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE).exists(), "a pre-walk error was recorded"
    assert root.is_dir()


@pytest.mark.parametrize("marker", [False, True], ids=["no-marker", "marker"])
def test_the_exit3_note_on_future_dated_keeps_agrees_with_each_warning(tmp_path, capsys, monkeypatch, marker):
    """A root kept for contents dated more than the slack ahead is a lasting keep
    either way. With no marker and no round its warning gives only the by-hand
    advice, so nothing says a later sweep removes it; with a marker its warning
    adds that a later sweep removes it once those dates pass, which is the one
    case the refusal's note excepts. The refusal counts each as lasting, and its
    note names that case only by what the root's own warning says."""
    parent = sweep_parent_dir(tmp_path)
    if marker:
        root = make_session_root(parent, "0a1b2c3d")
    else:
        root = make_session_root(parent, "0a1b2c3d", marker=False, files=("junk/f.txt",))
    # Everything just written, and the no-marker root's change time, is 3 h ahead of the sweep's clock.
    ahead = time.time() - 3 * HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: ahead)
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN, "--label", "r01",
        "--min-free-gb", "1e9",
    )
    assert (rc, out) == (review_scratch.BELOW_THRESHOLD, ""), err
    lines = [x for x in err.splitlines() if x.startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(root)}")]
    assert len(lines) == 1, err
    if marker:
        assert lines[0].endswith(
            "remove it by hand once its session is dead, or a later sweep removes it once those dates plus "
            "the orphan age pass"
        ), lines[0]
    else:
        assert lines[0] == (
            f"{review_scratch.UNJUDGED_PREFIX}{_q(root)}{review_scratch.UNJUDGED_MARK}"
            f"{review_scratch.NO_MARKER_FUTURE_REASON}; remove it by hand once its session is dead"
        ), lines[0]
    refusal = err.splitlines()[0]
    assert _LASTING_HINT.format(n=1) in refusal, refusal
    assert "passing reason" not in refusal, refusal
    assert "other than contents dated in the future" not in refusal, refusal
    assert root.is_dir()


@pytest.mark.parametrize("caller", ["marker-check", "before-prune", "before-round"])
def test_an_error_reading_the_open_root_is_refused_not_raised(tmp_path, capsys, monkeypatch, caller):
    """When begin cannot read the root it holds open (fstat fails) while checking
    that the root's path still names it, nothing escapes as a traceback and no
    round is made. After a refused marker check the original refusal stands; at
    the check before the prune and the one before the round, begin refuses
    (exit 2) with 'cannot check root' and the error, the latter with the prune's
    report."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    root.mkdir(mode=0o700)
    real = os.path.realpath(root)
    marker = "deadbeef" if caller == "marker-check" else OWN
    (root / review_scratch.SESSION_MARKER).write_text(marker + "\n", encoding="utf-8")
    armed = []
    real_fstat = os.fstat

    def fstat(fd):
        if armed and fd == armed[0]:
            armed.clear()
            raise OSError(errno.EIO, "Input/output error")
        return real_fstat(fd)

    monkeypatch.setattr(review_scratch.os, "fstat", fstat)
    if caller == "marker-check":
        real_check = review_scratch.check_session

        def check(root_fd, *args, **kwargs):
            armed.append(root_fd)
            return real_check(root_fd, *args, **kwargs)

        monkeypatch.setattr(review_scratch, "check_session", check)
    else:
        real_ensure = review_scratch.ensure_root_at_path
        calls = []

        # Keyed on call order, since every check after the open passes before_round=True:
        # with --min-free-gb 0 the first is the one before the prune, the second the one before the round.
        def ensure(root_fd, root_real, before_round=False):
            calls.append(root_fd)
            if len(calls) == (2 if caller == "before-round" else 1):
                armed.append(root_fd)
            return real_ensure(root_fd, root_real, before_round)

        monkeypatch.setattr(review_scratch, "ensure_root_at_path", ensure)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert not armed, "the forced fstat error never fired"
    assert (rc, out) == (review_scratch.REFUSED, ""), err
    assert "root moved" not in err, err
    if caller == "marker-check":
        assert f"review-scratch: refused: session marker 'deadbeef' does not match --session '{OWN}': {_q(real)}\n" in err, err
        assert "cannot check root" not in err, err
    else:
        cannot = f"review-scratch: refused: cannot check root {_q(real)}: [Errno 5] Input/output error"
        assert err.startswith(cannot + ("; pruned=-" if caller == "before-round" else "\n")), err
    assert not (root / "r01").exists(), "begin made the round after it could not check its root"


@pytest.mark.parametrize("parent_name", ["open", "missing"])
def test_a_disabled_sweep_never_opens_the_parent(tmp_path, capsys, parent_name):
    """--orphan-hours 0 does nothing, so a parent the gate
    would refuse (group/other-writable and not sticky, or missing) is not read."""
    parent = tmp_path / parent_name
    if parent_name == "open":
        parent.mkdir()
        os.chmod(parent, 0o777)
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "0")
    assert rc == 0, err
    assert payload == {"swept": [], "skipped": [], "failed": [], "dry_run": False}
    assert err.splitlines() == [
        f"review-scratch: sweep parent={_q(parent)} orphan_hours=0 dry_run=no "
        "swept=- skipped=- failed=- (disabled)"
    ], err


@pytest.mark.parametrize("source", ["flag", "env"])
@pytest.mark.parametrize("parent_name", ["relative", "dotdot", "valid"])
def test_a_disabled_sweep_still_checks_its_parent_argument(tmp_path, capsys, monkeypatch, source, parent_name):
    """With the age 0, by the flag or by PACT_REVIEW_ORPHAN_HOURS,
    sweep still rejects a relative or '..' --parent as a usage error (exit 1),
    without opening it; a valid parent exits 0 and reports the sweep disabled,
    without judging anything in it (a missing or loose one is the test above)."""
    parent = {
        "relative": "relative/dir",
        "dotdot": f"{tmp_path}/x/../valid",
        "valid": str(tmp_path / "valid"),
    }[parent_name]
    kept = tmp_path / "valid" / "pact-review-0a1b2c3d"
    if parent_name == "valid":
        os.mkdir(parent, 0o700)
        make_session_root(tmp_path / "valid", "0a1b2c3d", age_hours=200)
    if source == "flag":
        monkeypatch.delenv("PACT_REVIEW_ORPHAN_HOURS", raising=False)
        age = ("--orphan-hours", "0")
    else:
        monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
        age = ()
    rc, payload, err = _sweep(capsys, parent, *age)
    if parent_name == "valid":
        assert rc == 0, err
        assert payload == {"swept": [], "skipped": [], "failed": [], "dry_run": False}
        assert err.splitlines() == [
            f"review-scratch: sweep parent={_q(parent)} orphan_hours=0 dry_run=no "
            "swept=- skipped=- failed=- (disabled)"
        ], err
        assert kept.is_dir()
    else:
        assert rc == review_scratch.USAGE, err
        assert err == f"review-scratch: error: sweep parent must be an absolute path without '..': {_q(parent)}\n", err
        assert payload == {}


def test_a_disabled_begin_sweep_says_nothing_about_a_refusable_parent(tmp_path, capsys):
    """Begin --orphan-hours 0 under a parent the sweep gate
    would refuse prints no sweep warning."""
    parent = tmp_path / "open"
    parent.mkdir()
    os.chmod(parent, 0o777)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0",
        "--orphan-hours", "0",
    )
    assert rc == 0, err
    assert "sweep skipped" not in err
    assert (root / "r01" / "tmp").is_dir()


@needs_non_root
@pytest.mark.parametrize("mode", [0o300, 0o600])
def test_an_unreadable_subdirectory_with_a_fresh_mtime_keeps_the_root(tmp_path, capsys, clock, mode):
    """An unreadable subdirectory whose own mtime is fresh is evidence."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/old.txt", "r01/drop/f.txt"))
    drop = root / "r01" / "drop"
    os.utime(drop, (NOW, NOW))
    os.chmod(drop, mode)
    try:
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert root.is_dir(), "the root holding a fresh unreadable subdirectory was swept"
        assert _reasons(payload)[root.name] == f"live: {drop}"
    finally:
        if drop.exists():
            os.chmod(drop, 0o700)


@needs_non_root
@pytest.mark.parametrize("mode", [0o000, 0o400, 0o600, 0o640, 0o604])
def test_an_unreadable_directory_no_one_may_search_is_dated_by_its_own_times(tmp_path, capsys, clock, mode):
    """A directory below a stale root that the sweep cannot read and that no one
    may search (no x bit) counts as an entry dated by the later of its own
    modification and change times, so the stale root holding it is removed."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/old.txt", "r01/sub/f.txt"))
    sub = root / "r01" / "sub"
    _age(sub / "f.txt", 200)
    _age(sub, 200)
    os.chmod(sub, mode)
    try:
        rc, payload, err = _sweep(capsys, parent)
    finally:
        if sub.exists():
            os.chmod(sub, 0o700)
    assert rc == 0, err
    assert payload["swept"] == [str(root)], payload
    assert not root.exists()


@needs_non_root
@pytest.mark.parametrize("mode", [0o300, 0o100, 0o010, 0o001, 0o610])
def test_an_unreadable_directory_someone_may_search_keeps_the_root_unjudged(tmp_path, capsys, clock, mode):
    """A directory the sweep cannot read that someone may search (any x bit)
    keeps the root without judging it, however old its own times are."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/old.txt", "r01/sub/f.txt"))
    sub = root / "r01" / "sub"
    _age(sub / "f.txt", 200)
    _age(sub, 200)
    # sub must hold a file: with 0o610 the walk can open and list sub, but the stat
    # of f.txt fails with EACCES (no owner x), which is what makes sub unreadable.
    os.chmod(sub, mode)
    try:
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert payload["swept"] == [], payload
        assert _reasons(payload)[root.name] == f"cannot judge: unreadable directory {_q(sub)}"
    finally:
        os.chmod(sub, 0o700)
    assert (root / "r01" / "old.txt").is_file()


@needs_non_root
def test_an_unsearchable_directory_dated_ahead_keeps_the_root_as_dated_in_the_future(tmp_path, capsys, clock):
    """An unsearchable, unreadable directory whose modification time is more than
    FUTURE_SLACK_SECONDS ahead, in a root whose other entries are stale, keeps the
    root as 'contents dated in the future', like any other entry dated ahead; it
    neither counts as a fresh entry (live) nor lets the root go."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/old.txt", "r01/sub/f.txt"))
    sub = root / "r01" / "sub"
    _age(sub / "f.txt", 200)
    _age(root / "r01", 200)
    os.utime(sub, (NOW + AHEAD, NOW + AHEAD))
    os.chmod(sub, 0o000)
    try:
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert payload["swept"] == [], payload
        assert _reasons(payload)[root.name] == FUTURE_REASON, payload
    finally:
        os.chmod(sub, 0o700)
    assert (root / "r01" / "old.txt").is_file()


@needs_non_root
@pytest.mark.parametrize("newer", ["mtime", "ctime"])
def test_an_unsearchable_directory_changed_within_the_orphan_age_keeps_the_root(tmp_path, capsys, monkeypatch, newer):
    """An unsearchable, unreadable directory keeps a stale root when the later of
    its modification and change times is within the orphan age: its modification
    time (with a change time long past), or its change time (the chmod that made
    it unsearchable, with an old modification time)."""
    if newer == "ctime":
        # Every change time is real, so the chmod's stands apart only on a short orphan age.
        parent = sweep_parent_dir(tmp_path)
        root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt", "r01/sub/f.txt"))
        time.sleep(1.5)
        sub = root / "r01" / "sub"
        older = [p for p in root.rglob("*")] + [root]
        os.chmod(sub, 0o000)  # its change time is now the newest in the root
        # Judge from the chmod's own change time, so a stall before the judge cannot age it out.
        now = os.stat(sub).st_ctime + 0.5
        newest_other = max(max(p.stat().st_mtime, p.stat().st_ctime) for p in older if p != sub and sub not in p.parents)
        assert newest_other < now - 1.0, (newest_other, now)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            verdict = review_scratch.judge_liveness_fd(fd, str(root), now, 1.0)
        finally:
            os.close(fd)
            os.chmod(sub, 0o700)
        assert verdict == ("fresh", str(sub)), verdict
        return
    now = NOW
    monkeypatch.setattr(review_scratch, "_now", lambda: now)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", files=("r01/old.txt", "r01/sub/f.txt"))
    old = now - 200 * HOUR
    for path in (root / review_scratch.SESSION_MARKER, root / "r01" / "old.txt", root / "r01" / "sub" / "f.txt"):
        os.utime(path, (old, old))
    _date_subdirs(root, old)
    sub = root / "r01" / "sub"
    if newer == "mtime":
        os.utime(sub, (now - HOUR, now - HOUR))  # its change time is the real time, long before NOW
    os.chmod(sub, 0o000)  # the change time is now the real time
    try:
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert payload["swept"] == [], payload
        assert _reasons(payload)[root.name] == f"live: {sub}", payload
    finally:
        os.chmod(sub, 0o700)
    assert (root / "r01" / "old.txt").is_file()


def test_a_subdirectory_that_cannot_be_listed_keeps_the_root_unjudged(tmp_path, capsys, clock, monkeypatch):
    """A PermissionError from listing an opened subdirectory keeps the root unjudged."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/old.txt", "r01/sub/f.txt"))
    sub = root / "r01" / "sub"
    _age(sub, 200)
    sub_ino = sub.stat().st_ino
    real_scandir = os.scandir

    def denying_scandir(fd):
        if os.fstat(fd).st_ino == sub_ino:
            raise PermissionError(errno.EACCES, "denied")
        return real_scandir(fd)

    monkeypatch.setattr(review_scratch.os, "scandir", denying_scandir)
    rc, payload, err = _sweep(capsys, parent, "--dry-run")
    assert rc == 0, err
    assert payload["swept"] == [], payload
    assert _reasons(payload)[root.name] == f"cannot judge: unreadable directory {_q(sub)}"


def test_a_root_marker_is_judged_before_its_subdirectories(tmp_path, capsys, clock, monkeypatch):
    """A directory's own files are judged before the walk descends."""
    real_scandir = os.scandir
    monkeypatch.setattr(review_scratch.os, "scandir", lambda fd: _SortedScandir(real_scandir(fd)))
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 3)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(
        parent, "0a1b2c3d", age_hours=200, marker=False,
        files=tuple(f"r01/old{i}.txt" for i in range(5)) + ("zz-fresh.txt",),
    )
    os.utime(root / "zz-fresh.txt", (NOW, NOW))
    assert _budgeted_reasons(parent)[root.name] == f"live: {root / 'zz-fresh.txt'}"


def test_an_exit3_lane_begin_prints_no_sweep_lines(tmp_path, capsys, monkeypatch):
    """A lane begin that refuses on free space names no sweep."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    monkeypatch.setattr(
        review_scratch.shutil, "disk_usage", lambda _path: types.SimpleNamespace(free=1)
    )
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, "0a1b2c3d", age_hours=200)
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--lane", "reviewer", "--min-free-gb", "15",
    )
    assert rc == review_scratch.BELOW_THRESHOLD
    assert out == ""
    assert "sweep parent=" not in err
    assert "orphan" not in err


def test_a_lane_begin_ignores_a_malformed_orphan_age(tmp_path, capsys, monkeypatch):
    """A lane begin never sweeps, so it never reads PACT_REVIEW_ORPHAN_HOURS."""
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "soon")
    root = make_root(tmp_path)
    lane = ("--lane", "reviewer")
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r01", *lane, "--min-free-gb", "0")
    assert rc == 0, err
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r02", "--min-free-gb", "0")
    # A round-start begin reads it, and a bad value skips only its sweep.
    assert rc == 0, err
    assert (
        "review-scratch: warning: sweep skipped: PACT_REVIEW_ORPHAN_HOURS is not a number: 'soon'\n"
    ) in err
    assert (root / "r02").is_dir()


def test_keep_zero_filters_the_stray_warning_scan_rounds_wrote(tmp_path, capsys, monkeypatch):
    """The prune filter and scan_rounds share one warning builder."""
    monkeypatch.setattr(
        review_scratch, "_not_a_directory_warning", lambda path: f"review-scratch: warning: odd {path}"
    )
    root = make_root(tmp_path)
    (root / "r7").write_text("stray", encoding="utf-8")
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0, err
    assert "odd" not in err
    stray = os.path.join(os.path.realpath(root), "r7")
    naming = [line for line in err.splitlines() if stray in line]
    assert naming == [f"review-scratch: prune removed {_q(stray)} (not a round)"], "the stray warning scan_rounds wrote leaked"
    assert not root.exists()


@needs_non_root
@pytest.mark.parametrize("kind", ["root", "leftover"])
@pytest.mark.parametrize(
    ("offset", "kept"),
    [
        (-96 * HOUR, True),
        (-96 * HOUR - 1, False),
        (HOUR, True),
        (HOUR + 1, False),
    ],
)
def test_an_unreadable_subdirectory_counts_from_exactly_the_orphan_age_to_1_h_ahead(
    tmp_path, capsys, clock, monkeypatch, kind, offset, kept
):
    """A session root and a leftover aside follow one rule. A searchable
    subdirectory the walk cannot read is counted by its own time when its parent
    is listed, so from exactly the orphan age ago to 1 h ahead it keeps the
    candidate as live; outside those bounds the walk enters it, cannot read it,
    and keeps the candidate without judging it. Neither kind is ever removed."""
    parent = sweep_parent_dir(tmp_path)
    if kind == "root":
        entry = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/old.txt", "r01/drop/f.txt"))
    else:
        entry = _make_leftover(parent, "0a1b2c3d", 424242, 200)
        (entry / "r01" / "drop").mkdir(mode=0o700)
        (entry / "r01" / "drop" / "f.txt").write_text("x", encoding="utf-8")
        _age(entry / "r01" / "drop" / "f.txt", 200)
        _age(entry / "r01", 200)
        _age(entry, 200)
    drop = entry / "r01" / "drop"
    os.utime(drop, (NOW + offset, NOW + offset))
    os.chmod(drop, 0o300)
    try:
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert entry.is_dir(), payload
        expected = f"live: {drop}" if kept else f"cannot judge: unreadable directory {_q(drop)}"
        assert _reasons(payload)[entry.name] == expected, payload
    finally:
        if drop.exists():
            os.chmod(drop, 0o700)


def test_a_partial_delete_with_its_marker_is_renamed_back_then_swept_once_idle(tmp_path, capsys, monkeypatch):
    """A sweeper killed mid-delete left an aside whose marker survived: while the
    directories that delete emptied are fresh, a later sweep finds it live and
    renames it back to its root's free name, with the found-live warning; once
    those directories pass the orphan age, the next sweep removes the root."""
    clock_at = [NOW]
    monkeypatch.setattr(review_scratch, "_now", lambda: clock_at[0])
    parent = sweep_parent_dir(tmp_path)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-{LEFTOVER_SUFFIX}"
    (aside / "r01" / "emptied").mkdir(mode=0o700, parents=True)
    (aside / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n", encoding="utf-8")
    _age(aside / review_scratch.SESSION_MARKER, 200)
    _age(aside / "r01" / "emptied", 2)  # the killed delete emptied it 2 h before NOW
    _age(aside / "r01", 2)
    _age(aside, 2)
    root = parent / "pact-review-0a1b2c3d"
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [] and root.is_dir() and not aside.exists(), payload
    assert f"review-scratch: warning: sweep found {_q(aside)} live and renamed it back to {_q(root)}\n" in err
    clock_at[0] = NOW + 97 * HOUR
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)] and not root.exists(), payload

@needs_non_root
@pytest.mark.parametrize(("hours", "kept"), [(1, True), (200, False)])
def test_a_leftover_with_an_unsearchable_directory_is_judged_not_stranded(
    tmp_path, capsys, clock, monkeypatch, hours, kept
):
    """A subdirectory no one may search is dated by its own times in a leftover
    aside as in a root: a fresh one keeps the aside, and an old one lets a later
    sweep remove it rather than keeping it unjudged for good."""
    parent = sweep_parent_dir(tmp_path)
    leftover = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    locked = leftover / "r01" / "locked"
    locked.mkdir(mode=0o700)
    (locked / "f.txt").write_text("x", encoding="utf-8")
    _age(locked / "f.txt", 200)
    _age(locked, hours)
    _age(leftover / "r01", 200)
    _age(leftover, 200)
    os.chmod(locked, 0o600)
    try:
        rc, payload, err = _sweep(capsys, parent)
    finally:
        if locked.exists():
            os.chmod(locked, 0o700)
    assert rc == 0, err
    if kept:
        assert payload["swept"] == [] and leftover.is_dir(), payload
        assert _reasons(payload)[leftover.name] == f"live: {locked}", payload
    else:
        assert payload["swept"] == [str(leftover)] and not leftover.exists(), payload

# ---------------------------------------------------------------------------
# The leftover delete's re-stamp, a read-only marker's heartbeat, the
# unjudged-root cache and its guards, a flat delete's re-stamp, a pasteable
# exit-3 hint, and the stale-kept and creation-failure report lines.
# ---------------------------------------------------------------------------


def _clock_box(monkeypatch, start: float = NOW):
    box: list[float] = [start]
    monkeypatch.setattr(review_scratch, "_now", lambda: box[0])
    return box


def test_a_sweeper_stopped_mid_delete_stops_once_a_begin_renamed_its_aside_back(
    tmp_path, capsys, monkeypatch
):
    """A sweeper stopped inside its delete stops re-stamping the aside; once that
    aside reads as idle, its session's begin renames it back and writes a round.
    When the sweeper runs again, its next check finds the aside's name gone: it
    stops, keeps what the restored root still holds (the marker, what is left of
    r01, and the new round), skips the root as renamed away and warns that it
    stopped. Nothing is reported swept."""
    box = _clock_box(monkeypatch)
    monkeypatch.setattr(review_scratch, "TOUCH_EVERY_ENTRIES", 10)
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")  # the begin below sweeps nothing itself
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, OWN, age_hours=200, files=tuple(f"r01/f{i:02}.txt" for i in range(25)))
    stopped, resume = threading.Event(), threading.Event()
    deletes = []

    def stopping_remove(parent_fd, name, fd, display, warnings, touch=None):
        if touch is None:
            return REAL_REMOVE_PINNED_TREE(parent_fd, name, fd, display, warnings)
        calls = []

        def stopping_touch():
            calls.append(None)
            if len(calls) == 2:  # the first offer is entering r01; the second is its 10th entry
                stopped.set()
                assert resume.wait(30), "never resumed"
            touch()

        failures = REAL_REMOVE_PINNED_TREE(parent_fd, name, fd, display, warnings, touch=stopping_touch)
        deletes.append((display, [tuple(item) for item in failures]))
        return failures

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", stopping_remove)
    warnings, swept = [], {}

    def sweeper():
        swept.update(review_scratch.sweep_parent(str(parent), "0a1b2c3d", 96, False, warnings))

    thread = threading.Thread(target=sweeper)
    thread.start()
    try:
        assert stopped.wait(30), "the delete never reached its second offer"
        box[0] = NOW + review_scratch.LEFTOVER_ACTIVE_SECONDS + HOUR  # the aside reads as idle
        rc, _out, err = run(
            capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02", "--min-free-gb", "0"
        )
    finally:
        resume.set()
        thread.join(30)
    assert not thread.is_alive()
    assert rc == 0 and "review-scratch: warning: begin renamed " in err, err
    [(aside_display, failures)] = deletes
    assert failures == [(aside_display, review_scratch.ASIDE_MOVED)], failures
    assert os.path.basename(aside_display).startswith(review_scratch.SWEEPING_PREFIX + OWN), aside_display
    assert not os.path.lexists(aside_display)
    assert (root / review_scratch.SESSION_MARKER).read_text(encoding="utf-8") == OWN + "\n"
    assert (root / "r02").is_dir(), sorted(os.listdir(root))
    # Stopped inside its 10th-entry offer, 8 of r01's files gone: the check right after it stops the delete.
    assert len(os.listdir(root / "r01")) == 17, sorted(os.listdir(root / "r01"))
    assert swept["swept"] == [] and swept["failed"] == [], swept
    assert _reasons(swept) == {root.name: review_scratch.ASIDE_MOVED}, swept
    assert warnings == [
        f"review-scratch: warning: sweep stopped deleting {_q(aside_display)}: its name no longer holds the "
        "directory it judged idle, so what that directory still holds is kept where it now is"
    ], warnings


def _aside_stats_during_delete(monkeypatch, parent, box):
    """Wrap os.unlink: at the first unlink inside an aside, move the clock 2 h on
    (past the active window); record the aside's stat at every unlink, which is
    what a second sweeper's gate reads."""
    real_unlink = os.unlink
    seen = []

    def unlink_and_age(path, *args, **kwargs):
        aside = [p for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)]
        if aside:
            if not seen:
                box[0] = NOW + 2 * HOUR
            assert review_scratch.SWEEP_LEFTOVER_RE.fullmatch(aside[0].name), (
                f"aside name the gate cannot parse: {aside[0].name}"
            )
            seen.append(os.stat(aside[0], follow_symlinks=False))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", unlink_and_age)
    return seen


def _dead_leftover(monkeypatch, parent):
    """A leftover aside a dead sweeper left, unchanged past the active window,
    holding two stale files."""
    leftover = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-0badc0de"
    for sub in ("a", "b"):
        (leftover / "r01" / sub).mkdir(mode=0o700, parents=True)
        (leftover / "r01" / sub / "f.txt").write_text("x", encoding="utf-8")
        _age(leftover / "r01" / sub / "f.txt", 200)
    return leftover


@pytest.mark.parametrize("ctime", ["recent", "old"])
@pytest.mark.parametrize("kind", ["root", "leftover"])
def test_a_files_change_time_alone_keeps_it_live(tmp_path, capsys, clock, monkeypatch, kind, ctime):
    """A single-link file whose modification time is past the orphan age but whose
    change time is within it keeps a session root or a dead sweeper's leftover
    live; with that change time old too, the same tree is swept."""
    parent = sweep_parent_dir(tmp_path)
    if kind == "root":
        target = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/live.txt",))
        live = target / "r01" / "live.txt"
    else:
        target = _dead_leftover(monkeypatch, parent)
        live = target / "r01" / "a" / "live.txt"
        live.write_text("x", encoding="utf-8")
        _age(live, 200)
        _date_subdirs(target, NOW - 200 * HOUR)
    if ctime == "recent":
        # Real change times read a year old against NOW, so only this one is recent.
        _patch_stat_for_name(monkeypatch, "live.txt", st_ctime=NOW - HOUR, st_nlink=1)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    if ctime == "old":
        assert payload["swept"] == [str(target)], payload
        return
    assert payload["swept"] == [], payload
    assert _reasons(payload)[target.name] == f"live: {live}", payload
    assert live.is_file()


@pytest.mark.parametrize("mode", [0o700, 0o610, 0o601], ids=["owner-x", "group-x-only", "other-x-only"])
@pytest.mark.parametrize("kind", ["root", "leftover", "round-start-begin"])
def test_a_searchable_directorys_change_time_alone_does_not_keep_it_live(
    tmp_path, capsys, clock, monkeypatch, kind, mode
):
    """A directory with an x bit for anyone, whose modification time is past the orphan
    age but whose change time is within it (a chmod, a tool that restores times, or the
    chmod of a delete that stopped partway), does not keep a session root or a dead
    sweeper's leftover live, for the sweep command and for a round-start begin's sweep
    alike: the tree is swept."""
    parent = sweep_parent_dir(tmp_path)
    if kind == "leftover":
        target = _dead_leftover(monkeypatch, parent)
    else:
        target = make_session_root(parent, "0a1b2c3d", age_hours=200)
    stamp = NOW - 200 * HOUR
    searchable = target / "r01" / "zz"
    searchable.mkdir(mode=0o700)
    _date_subdirs(target, stamp)
    searchable.chmod(mode)
    # Real change times read a year old against NOW, so only zz's is recent.
    _patch_stat_for_name(monkeypatch, "zz", st_ctime=NOW - HOUR)
    try:
        if kind == "round-start-begin":
            rc, out, err = run(
                capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--label", "r01",
                "--min-free-gb", "0",
            )
            payload = json.loads(out) if out.strip() else {}
        else:
            rc, payload, err = _sweep(capsys, parent)
    finally:
        if searchable.is_dir():
            searchable.chmod(0o700)
    assert rc == 0, err
    assert payload["swept"] == [str(target)], (payload, err)
    assert not target.exists()


def test_a_dead_leftovers_delete_re_stamps_its_aside(tmp_path, capsys, monkeypatch):
    """A dead sweeper's leftover is moved into an aside named with this
    sweeper's PID before its delete, and the delete re-stamps it, so a second
    sweeper's gate, reading the aside's times, finds it active past the active
    window."""
    box = _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    leftover = _dead_leftover(monkeypatch, parent)
    seen = _aside_stats_during_delete(monkeypatch, parent, box)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(leftover)]
    assert len(seen) >= 2, "the delete never reached a second file"
    assert any(review_scratch._leftover_active(st) for st in seen[1:]), (
        "the aside being deleted looked abandoned to a second sweeper mid-delete"
    )


def test_a_second_sweeper_leaves_a_dead_leftover_being_deleted(tmp_path, capsys, monkeypatch):
    """A second sweeper started during the first one's delete of a dead
    leftover reports it as "sweeper running" and removes nothing; only the
    first sweeper lists it, under the leftover's own path."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    leftover = _dead_leftover(monkeypatch, parent)
    real_unlink = os.unlink
    inner = []

    def unlink_with_second_sweeper(path, *args, **kwargs):
        if not inner:
            inner.append(None)  # once, and never from inside the second sweep
            inner[0] = review_scratch.sweep_parent(str(parent), "22222222", 96.0, False, [])
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", unlink_with_second_sweeper)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    second = inner[0]
    assert second["swept"] == [] and second["failed"] == [], second
    assert [item["reason"] for item in second["skipped"]] == ["sweeper running"], second
    assert payload["swept"] == [str(leftover)]
    assert payload["failed"] == []
    assert list(parent.iterdir()) == []


def test_a_long_delete_inside_one_directory_is_re_stamped(tmp_path, capsys, monkeypatch):
    """With no subdirectory to enter, the delete still re-stamps the aside
    every TOUCH_EVERY_ENTRIES entries."""
    monkeypatch.setattr(review_scratch, "TOUCH_EVERY_ENTRIES", 2)
    box = _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(
        parent, "0a1b2c3d", age_hours=200, files=tuple(f"f{i}.txt" for i in range(6))
    )
    seen = _aside_stats_during_delete(monkeypatch, parent, box)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)]
    assert any(review_scratch._leftover_active(st) for st in seen[1:]), (
        "a flat delete past the active window was never re-stamped"
    )


def _stamps_during_delete(monkeypatch, parent, dirs, step=0.0):
    """A stale root holding DIRS subdirectories of one file each; sweep it with
    the clock moving STEP seconds at each file the delete unlinks, and return the
    clock at each aside stamp made during the delete."""
    clock: list[float] = [NOW]
    monkeypatch.setattr(review_scratch, "_now", lambda: clock[0])
    root = make_session_root(
        parent, "0a1b2c3d", age_hours=200, files=tuple(f"r01/d{i:03}/f.txt" for i in range(dirs))
    )
    deleting = []
    stamps = []
    real_remove, real_stamp, real_unlink = (
        review_scratch.remove_pinned_tree, review_scratch._SweepCandidate.stamp, os.unlink,
    )

    def remove(*args, **kwargs):
        deleting.append(None)
        try:
            return real_remove(*args, **kwargs)
        finally:
            deleting.clear()

    def stamp(self, fd):
        if deleting:
            stamps.append(clock[0])
        return real_stamp(self, fd)

    def unlink(path, *args, **kwargs):
        if deleting and path == "f.txt":
            clock[0] += step
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", remove)
    monkeypatch.setattr(review_scratch._SweepCandidate, "stamp", stamp)
    monkeypatch.setattr(review_scratch.os, "unlink", unlink)
    return root, stamps


def test_a_delete_through_many_directories_stamps_its_aside_once_per_interval(tmp_path, capsys, clock, monkeypatch):
    """Entering a subdirectory offers a stamp, and the delete makes at most one
    stamp per STAMP_EVERY_SECONDS: 60 directories deleted within one interval
    give one stamp, not one each."""
    parent = sweep_parent_dir(tmp_path)
    root, stamps = _stamps_during_delete(monkeypatch, parent, 60)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)], payload
    assert len(stamps) == 1, stamps


@pytest.mark.parametrize("direction", [1, -1], ids=["forward", "backward"])
def test_a_delete_running_past_the_interval_still_re_stamps_its_aside(tmp_path, capsys, clock, monkeypatch, direction):
    """A delete whose clock moves STAMP_EVERY_SECONDS either way re-stamps its
    aside at the next directory it enters, and never sooner: with 0.6 of an
    interval per directory, every second directory stamps."""
    parent = sweep_parent_dir(tmp_path)
    every = review_scratch.STAMP_EVERY_SECONDS
    root, stamps = _stamps_during_delete(monkeypatch, parent, 20, step=direction * 0.6 * every)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)], payload
    assert len(stamps) >= 5, stamps
    gaps = [later - earlier for earlier, later in zip(stamps, stamps[1:])]
    assert all(abs(gap) >= every for gap in gaps), (gaps, every)
    assert len(stamps) < 20, stamps


def test_a_delete_re_stamps_its_aside_once_exactly_one_interval_has_passed(tmp_path, capsys, clock, monkeypatch):
    """The interval is inclusive: with exactly STAMP_EVERY_SECONDS per directory,
    every directory after the first stamp re-stamps, each one interval apart."""
    parent = sweep_parent_dir(tmp_path)
    every = review_scratch.STAMP_EVERY_SECONDS
    root, stamps = _stamps_during_delete(monkeypatch, parent, 6, step=every)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)], payload
    gaps = [later - earlier for earlier, later in zip(stamps, stamps[1:])]
    assert gaps == [every] * 5, (gaps, every)  # entering r01 stamps; d000 comes at the same time


def test_the_sweep_summary_line_json_quotes_its_parent(tmp_path, capsys, clock):
    """A --parent holding a newline, a ';' and a non-ASCII character is one
    JSON-quoted item on the sweep's one summary line, as quoted() prints it."""
    parent = tmp_path / "odd\nreview-scratch: warning: FORGED;é"
    parent.mkdir(mode=0o700)
    make_session_root(parent, OWN)
    rc, payload, err = _sweep(capsys, parent, "--dry-run")
    assert rc == 0, err
    summary = [ln for ln in err.splitlines() if ln.startswith(_peer_review_trigger("review-scratch: sweep parent="))]
    assert summary == [ln for ln in err.splitlines() if "sweep parent=" in ln], err
    assert len(summary) == 1, err
    assert summary[0].startswith(f"review-scratch: sweep parent={_q(parent)} orphan_hours="), summary
    assert "\\n" in summary[0] and "é" in summary[0], summary
    assert not [ln for ln in err.splitlines() if ln.startswith("review-scratch: warning: FORGED")], err


@needs_non_root
@pytest.mark.parametrize("command", ["begin", "end", "prune"])
def test_a_read_only_marker_still_gets_its_heartbeat(tmp_path, capsys, monkeypatch, command):
    """The heartbeat opens the marker read-only, so a 0400 marker you own is
    refreshed rather than warned about."""
    monkeypatch.setattr(
        review_scratch.shutil, "disk_usage", lambda _path: types.SimpleNamespace(free=50 * 1024 ** 3)
    )
    root = make_root(tmp_path)
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0")
    assert rc == 0, err
    marker = root / review_scratch.SESSION_MARKER
    os.utime(marker, (1_000_000, 1_000_000))
    os.chmod(marker, 0o400)
    argv = {
        "begin": ("begin", "--root", str(root), "--label", "r02", "--min-free-gb", "0"),
        "end": ("end", "--root", str(root), "--label", "r01"),
        "prune": ("prune", "--root", str(root), "--keep", "1"),
    }[command]
    rc, _out, err = run(capsys, *argv)
    assert rc == 0, err
    assert "cannot refresh session marker" not in err
    assert marker.stat().st_mtime > 1_000_000 + HOUR, "the read-only marker kept its old time"


def _cache_fixture(tmp_path, monkeypatch):
    """A parent holding the sweeper's own root and one stale root the depth
    limit keeps unjudged (walk-limit, a record both commands honour); returns
    (parent, own, stale, walked) where walked lists the displays
    judge_liveness_fd was called with."""
    monkeypatch.setattr(review_scratch, "WALK_DEPTH_LIMIT", 1)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/a.txt", "r01/sub/b.txt"))
    real_judge = review_scratch.judge_liveness_fd
    walked = []

    def recording_judge(fd, display, now, threshold_s, deadline, **kwargs):
        walked.append(display)
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", recording_judge)
    return parent, own, stale, walked


@pytest.mark.parametrize(
    ("case", "walked_again"),
    [("unchanged", False), ("changed", True), ("expired", True), ("first-time-kept", True)],
)
def test_an_unjudged_root_is_cached_until_it_changes_or_expires(
    tmp_path, capsys, monkeypatch, case, walked_again
):
    """A root the walk kept unjudged is recorded in the sweeper's own root;
    the next sweep skips its walk but still names it, and walks it again once its
    times change or the record reaches the orphan age (a hit keeps the first time)."""
    box = _clock_box(monkeypatch)
    parent, own, stale, walked = _cache_fixture(tmp_path, monkeypatch)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert (own / review_scratch.SWEEP_CACHE).is_file(), "the unjudged root was not recorded"
    assert not (stale / review_scratch.SWEEP_CACHE).exists(), "the cache was written into the judged root"
    if case == "changed":
        os.utime(stale, (NOW - HOUR, NOW - HOUR))
    elif case == "expired":
        box[0] = NOW + 96 * HOUR
    elif case == "first-time-kept":
        box[0] = NOW + 50 * HOUR
        rc, _payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert "walk-limit (cached)" in err, err
        box[0] = NOW + 97 * HOUR
    walked.clear()
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert stale.is_dir()
    assert (str(stale) in walked) is walked_again, walked
    kept = [x for x in err.splitlines() if x.startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(stale)} ")]
    assert len(kept) == 1, err
    suffix = "walk-limit; " if walked_again else "walk-limit (cached); "
    assert f"without judging it: {suffix}" in kept[0], kept[0]


def _write_cache(own, body):
    path = own / review_scratch.SWEEP_CACHE
    path.unlink(missing_ok=True)
    path.write_bytes(body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
    return path


@pytest.mark.parametrize(
    "corruption",
    [
        "not-json", "a-list", "record-not-dict", "float-ino", "string-when", "future-when",
        "no-reason", "symlink", "oversized", "foreign-owner", "deep-nesting",
    ],
)
def test_a_doubtful_sweep_cache_means_a_full_walk(tmp_path, capsys, clock, monkeypatch, corruption):
    """A cache that is not a JSON object of well-typed records, a
    symlink, or larger than SWEEP_CACHE_MAX_BYTES reads as empty, so the root is
    walked; the same record well-formed is a hit (the control)."""
    parent, own, stale, walked = _cache_fixture(tmp_path, monkeypatch)
    st = stale.stat()
    good = {
        "dev": st.st_dev, "ino": st.st_ino, "mtime_ns": st.st_mtime_ns,
        "ctime_ns": st.st_ctime_ns, "reason": "walk-limit", "when": NOW,
    }
    _write_cache(own, {stale.name: good})
    rc, _payload, err = _sweep(capsys, parent, "--dry-run")
    assert rc == 0, err
    assert str(stale) not in walked, "control: a well-formed record was not a hit"
    body = {
        "not-json": b"{not json",
        "a-list": [good],
        "record-not-dict": {stale.name: list(good.values())},
        "future-when": {stale.name: dict(good, when=NOW + HOUR)},  # recorded "after" now
        "foreign-owner": {stale.name: good},
        "float-ino": {stale.name: dict(good, ino=float(st.st_ino))},  # equal in value, not an int
        "string-when": {stale.name: dict(good, when=str(NOW))},
        "deep-nesting": b"[" * 200_000,  # json.loads raises RecursionError, not ValueError
        "no-reason": {stale.name: {k: v for k, v in good.items() if k != "reason"}},
        "symlink": None,
        "oversized": None,
    }[corruption]
    if corruption == "symlink":
        real = own / "elsewhere.json"
        real.write_text(json.dumps({stale.name: good}), encoding="utf-8")
        (own / review_scratch.SWEEP_CACHE).unlink()
        (own / review_scratch.SWEEP_CACHE).symlink_to(real)
    elif corruption == "oversized":
        # Valid JSON then padding: the bounded read alone would still parse it.
        valid = json.dumps({stale.name: good}).encode("utf-8")
        _write_cache(own, valid + b" " * 64)
        monkeypatch.setattr(review_scratch, "SWEEP_CACHE_MAX_BYTES", len(valid))
    else:
        _write_cache(own, body)
    if corruption == "foreign-owner":
        cache_ino = (own / review_scratch.SWEEP_CACHE).stat().st_ino
        real_fstat = os.fstat

        def foreign_cache(fd):
            st = real_fstat(fd)
            if st.st_ino != cache_ino:
                return st
            return types.SimpleNamespace(st_mode=st.st_mode, st_uid=os.geteuid() + 1, st_size=st.st_size)

        monkeypatch.setattr(review_scratch.os, "fstat", foreign_cache)
    walked.clear()
    rc, _payload, err = _sweep(capsys, parent, "--dry-run")
    assert rc == 0, err
    assert str(stale) in walked, "a doubtful cache skipped the walk"
    assert "(cached)" not in err


def test_a_deeply_nested_sweep_cache_does_not_stop_begin(tmp_path, capsys, clock):
    """A cache nested deeper than the JSON parser recurses
    reads as no record, as other corrupt caches do: a round-start begin still
    sweeps a stale root, creates its round and exits 0 with no traceback."""
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _write_cache(own, b"[" * 200_000)
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert "Traceback" not in err and "RecursionError" not in err, err
    assert json.loads(out)["swept"] == [str(stale)] and not stale.exists()
    assert (own / "r01" / "tmp").is_dir()


def test_a_fifo_at_the_sweep_cache_path_reads_as_empty(tmp_path, capsys, clock, monkeypatch):
    """A FIFO named like the cache, held open by a same-user writer with a
    valid record queued, would parse as a hit; only the regular-file check
    makes it read as empty, so the root is walked."""
    parent, own, stale, walked = _cache_fixture(tmp_path, monkeypatch)
    st = stale.stat()
    record = {
        stale.name: {
            "dev": st.st_dev, "ino": st.st_ino, "mtime_ns": st.st_mtime_ns,
            "ctime_ns": st.st_ctime_ns, "reason": "walk-limit", "when": NOW,
        }
    }
    fifo = own / review_scratch.SWEEP_CACHE
    os.mkfifo(fifo, 0o600)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(writer, json.dumps(record).encode("utf-8"))
        rc, _payload, err = _sweep(capsys, parent, "--dry-run")
    finally:
        os.close(writer)
        os.close(reader)
    assert rc == 0, err
    assert str(stale) in walked, "a FIFO's queued record was read as a cache hit"
    assert "(cached)" not in err


def test_a_dry_run_never_writes_the_sweep_cache(tmp_path, capsys, clock, monkeypatch):
    """--dry-run reads the cache but never writes it."""
    parent, own, _stale, _walked = _cache_fixture(tmp_path, monkeypatch)
    rc, _payload, err = _sweep(capsys, parent, "--dry-run")
    assert rc == 0, err
    assert not (own / review_scratch.SWEEP_CACHE).exists()


def test_an_unsafe_own_root_gets_no_sweep_cache(tmp_path, capsys, clock, monkeypatch):
    """The cache lives only in an own root that passes the candidate safety check."""
    parent, own, _stale, _walked = _cache_fixture(tmp_path, monkeypatch)
    os.chmod(own, 0o770)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert not (own / review_scratch.SWEEP_CACHE).exists()


def test_the_sweep_cache_is_removed_when_no_record_is_left(tmp_path, capsys, clock, monkeypatch):
    """Once the cached root is gone, the next sweep removes the cache file."""
    parent, own, stale, _walked = _cache_fixture(tmp_path, monkeypatch)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert (own / review_scratch.SWEEP_CACHE).is_file()
    shutil.rmtree(stale)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert not (own / review_scratch.SWEEP_CACHE).exists()


def test_an_unchanged_sweep_cache_is_not_rewritten(tmp_path, capsys, clock, monkeypatch):
    """A sweep whose records match the cache leaves the file in place."""
    parent, own, _stale, _walked = _cache_fixture(tmp_path, monkeypatch)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    before = (own / review_scratch.SWEEP_CACHE).stat().st_ino
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert (own / review_scratch.SWEEP_CACHE).stat().st_ino == before, "an unchanged cache was rewritten"


def test_a_failing_aside_stamp_warns_once(tmp_path, capsys, clock, monkeypatch):
    """A refresh that fails is warned about once per aside, not per directory."""
    real_utime = os.utime

    def failing_utime(path, *args, **kwargs):
        if isinstance(path, int):
            raise OSError(errno.EPERM, "Operation not permitted")
        return real_utime(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "utime", failing_utime)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/a/f.txt", "r01/b/f.txt"))
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert err.count("cannot refresh the sweep aside's time") == 1, err


def test_a_failing_aside_stamp_names_the_aside_not_the_root(tmp_path, capsys, clock, monkeypatch):
    """The stamp runs after the move aside, so its warning names the aside, the
    path that exists, and not the session root's name it no longer has."""
    real_utime = os.utime

    def failing_utime(path, *args, **kwargs):
        if isinstance(path, int):
            raise OSError(errno.EPERM, "Operation not permitted")
        return real_utime(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "utime", failing_utime)
    monkeypatch.setattr(review_scratch.os, "urandom", lambda n: b"\xde\xad\xbe\xef"[:n])
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/a/f.txt",))
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{os.getpid()}-deadbeef"
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    line = [x for x in err.splitlines() if "cannot refresh the sweep aside's time" in x]
    assert line == [
        f"review-scratch: warning: cannot refresh the sweep aside's time {_q(aside)}: [Errno 1] Operation not permitted"
    ], err


@pytest.mark.parametrize("surface", ["stamp-warning", "kept-warning", "refused-parent-hint"])
def test_a_hostile_parent_is_json_quoted_in_each_prose_line_that_names_it(tmp_path, capsys, clock, monkeypatch, surface):
    """A parent holding a newline, a ';' and a non-ASCII character is printed
    JSON-quoted in every warning and hint that names a path under it, so no line
    splits and no ';' reads as the start of the next clause."""
    parent = tmp_path / "par\nent; é"
    parent.mkdir(mode=0o700)
    if surface == "stamp-warning":
        real_utime = os.utime

        def failing_utime(path, *args, **kwargs):
            if isinstance(path, int):
                raise OSError(errno.EPERM, "Operation not permitted")
            return real_utime(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch.os, "utime", failing_utime)
        monkeypatch.setattr(review_scratch.os, "urandom", lambda n: b"\xde\xad\xbe\xef"[:n])
        make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/a/f.txt",))
        aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{os.getpid()}-deadbeef"
        rc, _payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        expected = [
            f"review-scratch: warning: cannot refresh the sweep aside's time {_q(aside)}: [Errno 1] Operation not permitted"
        ]
        named = [x for x in err.splitlines() if "cannot refresh the sweep aside's time" in x]
    elif surface == "kept-warning":
        kept = make_session_root(parent, "0a1b2c3d", marker=False, files=("loose.txt",))
        rc, _payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        named = [x for x in err.splitlines() if x.startswith(review_scratch.UNJUDGED_PREFIX)]
        expected = [x for x in named if x.startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(kept)} without judging it: no-marker")]
    else:
        monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
        monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
        os.chmod(parent, 0o775)
        rc, _out, err = run(
            capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
            "--label", "r01", "--min-free-gb", "15",
        )
        assert rc == review_scratch.BELOW_THRESHOLD, err
        named = [x for x in err.splitlines() if "are swept after" in x]
        expected = [
            x for x in named
            if f"; other sessions' review roots under {_q(parent)} are swept after 96 h idle; the sweep stopped on an "
            f"error: its parent {_q(parent)} was refused, " in x
        ]
    assert len(expected) == 1 and named == expected, err
    assert all(x.startswith("review-scratch: ") for x in err.splitlines()), err
    assert str(parent) not in err, err


@pytest.mark.parametrize(("raw", "expected"), _QUOTED_CASES, ids=[repr(raw) for raw, _ in _QUOTED_CASES])
def test_quoted_escapes_every_non_printable_character_but_keeps_printable_text(raw, expected):
    """quoted() escapes each non-printable character except space, so a quoted
    path is one line for str.splitlines() and shows no raw format control, and
    the result is still JSON that reads back as the original text."""
    # Compared as ascii() text: a raw lone surrogate in a failure diff would crash the xdist worker.
    out = review_scratch.quoted(raw)
    assert ascii(out) == ascii(expected)
    assert len(out.splitlines()) == 1, ascii(out)
    assert all(ch == " " or ch.isprintable() for ch in out), ascii(out)
    assert ascii(json.loads(out)) == ascii(raw)


@pytest.mark.parametrize(("raw", "expected"), _QUOTED_CASES, ids=[repr(raw) for raw, _ in _QUOTED_CASES])
def test_the_test_quote_helper_matches_the_written_cases(raw, expected):
    """_q builds the expected quoting itself; the hand-written cases keep it honest."""
    assert ascii(_q(raw)) == ascii(expected)


@pytest.mark.parametrize("char", ["\u2028", "\x85", "\u202e", "\udc80"], ids=["LS", "NEL", "RLO", "lone-surrogate"])
def test_a_non_printable_character_in_a_parent_keeps_a_warning_on_one_line(tmp_path, capsys, monkeypatch, char):
    """A real sweep warning naming a root under a parent whose name holds a
    non-printable character prints it escaped: every stderr line is a whole
    review-scratch line for str.splitlines(), and the raw character never appears."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = tmp_path / f"par{char}ent"
    parent.mkdir(mode=0o700)
    first, _second = _raise_on_second_root(monkeypatch, parent, review_scratch.Refusal("boom"))
    rc, _payload, err = _sweep(capsys, parent, "--dry-run")
    assert rc == review_scratch.REFUSED, ascii(err)
    escape = _QUOTED_CASES_BY_CHAR[char]
    expected = f"review-scratch: warning: sweep stopped: boom; would sweep: {_q(first)}"
    assert escape in expected
    lines = err.splitlines()
    assert (expected in lines) is True, ascii(err)
    assert (char in err) is False, ascii(err)
    assert all(line.startswith("review-scratch: ") for line in lines) is True, ascii(err)


_QUOTED_CASES_BY_CHAR = {"\u2028": "\\u2028", "\x85": "\\u0085", "\u202e": "\\u202e", "\udc80": "\\udc80"}


HOSTILE = "par\nent; é"


def _assert_quoted_once_and_never_raw(err, path):
    """The path is printed JSON-quoted, every stderr line is a whole review-scratch
    line, and the raw path (whose newline would split a line) appears nowhere."""
    assert _q(path) in err, err
    assert all(x.startswith("review-scratch: ") for x in err.splitlines()), err
    assert str(path) not in err, err


@pytest.mark.parametrize("case", ["relative-root", "dotdot-root", "create-root", "lane-marker"])
def test_a_hostile_path_in_a_usage_error_is_json_quoted(tmp_path, capsys, monkeypatch, case):
    """Each usage error that names a caller-controlled path prints it JSON-quoted,
    so a newline, a ';' or a non-ASCII character in it never splits the line."""
    hostile = tmp_path / HOSTILE
    hostile.mkdir(mode=0o700)
    root = hostile / "pact-review-test"
    lane = []
    if case == "relative-root":
        shown = os.path.join(HOSTILE, "pact-review-test")
        argv = ["--root", shown]
        expected = f"review-scratch: error: root must be an absolute path: {_q(shown)}"
    elif case == "dotdot-root":
        shown = f"{hostile}/../{HOSTILE}/pact-review-test"
        argv = ["--root", shown]
        expected = f"review-scratch: error: root must not contain a '..' component: {_q(shown)}"
    elif case == "create-root":
        shown = os.path.realpath(root)

        def failing_create(*_args, **_kwargs):
            raise OSError(errno.EIO, "I/O error")

        monkeypatch.setattr(review_scratch, "ensure_private_root", failing_create)
        argv = ["--root", str(root)]
        expected = f"review-scratch: error: cannot create root {_q(shown)}: [Errno 5] I/O error"
    else:
        shown = os.path.join(os.path.realpath(root), "r01", review_scratch.LANE_MARKER_PREFIX + "cold")
        expected = None  # this case checks its own lines below
        real_open = os.open

        def failing_marker_open(path, *args, **kwargs):
            if os.path.basename(str(path)).startswith(review_scratch.LANE_MARKER_PREFIX):
                raise OSError(errno.EDQUOT, "Disk quota exceeded")
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch.os, "open", failing_marker_open)
        argv = ["--root", str(root)]
        lane = ["--lane", "cold"]
    rc, out, err = run(capsys, "begin", *argv, "--label", "r01", "--min-free-gb", "0", *lane)
    assert rc == review_scratch.USAGE and out == "", err
    if case == "lane-marker":
        round_dir = os.path.join(os.path.realpath(root), "r01")
        assert err.startswith(f"review-scratch: error: cannot create scratch directory {_q(round_dir)}: "), err
        assert f"cannot write lane marker {_q(shown)}: [Errno 122] Disk quota exceeded" in err, err
    else:
        assert err.splitlines()[0] == expected, err
    _assert_quoted_once_and_never_raw(err, shown)


def test_a_hostile_parent_in_the_rename_back_detail_is_json_quoted(tmp_path, capsys, clock, monkeypatch):
    """The re-check error that rename_back names carries the aside's path under the
    parent; with a hostile parent the warning still prints it JSON-quoted, once per
    mention, and never splits the line."""
    parent = tmp_path / HOSTILE
    parent.mkdir(mode=0o700)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def judge(fd, display, *args, **kwargs):
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX):
            root.mkdir(mode=0o700)  # the session makes its root again meanwhile
            return ("no-evidence", "")
        return real_judge(fd, display, *args, **kwargs)

    def is_empty_fails(fd):
        calls.append(fd)
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    monkeypatch.setattr(review_scratch, "_is_empty_dir", is_empty_fails)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0 and len(calls) == 1, err  # the re-check error fired
    (aside,) = _asides(parent)
    aside = f"{parent}/{aside}"
    warning = (
        f"review-scratch: warning: cannot judge after rename: {_q(aside)}: [Errno 24] Too many open files; "
        f"left as {_q(aside)} because {_q(root.name)} exists"
    )
    assert [line for line in err.splitlines() if "warning" in line] == [warning], err
    _assert_quoted_once_and_never_raw(err, aside)


def test_the_exit3_hint_runs_as_printed(tmp_path, capsys, clock, monkeypatch):
    """The pasteable sweep command parses as printed: no placeholder, and
    the CLI accepts it."""
    import shlex

    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    # The command is printed only when the sweep left a root: here its budget runs out.
    calls = iter([0.0])
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: next(calls, 1e9))
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "15",
        "--orphan-hours", "48",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    match = re.search(r"run: (python3 .*? --orphan-hours 48)$", err, re.MULTILINE)
    assert match, err
    command = match.group(1)
    assert "<" not in command and ">" not in command, command
    argv = shlex.split(command)
    assert argv[0] == "python3" and argv[1] == os.path.abspath(review_scratch.__file__)
    rc, _payload_out, sweep_err = run(capsys, *argv[2:])
    assert rc == 0, sweep_err
    assert not stale.exists()


def _stale_root_that_cannot_move(parent, monkeypatch, how):
    """A stale root whose move aside fails: the rename raises, or the aside name is
    taken (stat finds it) or cannot be checked (stat raises)."""
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    monkeypatch.setattr(review_scratch.os, "urandom", lambda n: b"\xde\xad\xbe\xef"[:n])
    aside = f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{os.getpid()}-deadbeef"
    if how == "rename-failed":
        real_rename = os.rename

        def failing_rename(src, dst, *args, **kwargs):
            if src == stale.name and dst == aside:
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real_rename(src, dst, *args, **kwargs)

        monkeypatch.setattr(review_scratch, "_native_noreplace", lambda: None)  # forward rename via os.rename
        monkeypatch.setattr(review_scratch.os, "rename", failing_rename)
        return stale, "rename failed: "
    if how == "name-taken":
        (parent / aside).mkdir(mode=0o700)
        os.utime(parent / aside, (NOW, NOW))  # a live sweeper's aside: kept, never removed
        return stale, f"sweep name in use: {aside}"
    real_stat = os.stat

    def failing_stat(path, *args, **kwargs):
        if path == aside:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "stat", failing_stat)
    return stale, f"sweep name in use: {aside}: "


@pytest.mark.parametrize("how", ["rename-failed", "name-taken", "name-unreadable"])
def test_a_stale_root_kept_by_a_failed_move_is_reported_in_begin(tmp_path, capsys, clock, monkeypatch, how):
    """Begin's output names a stale root its sweep could not move aside."""
    monkeypatch.setattr(
        review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=50 * 1024 ** 3)
    )
    parent = sweep_parent_dir(tmp_path)
    stale, reason = _stale_root_that_cannot_move(parent, monkeypatch, how)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0")
    assert rc == 0, err
    assert stale.is_dir()
    line = [x for x in err.splitlines() if x.startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(stale)} ")]
    assert len(line) == 1, err
    assert line[0].startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(stale)} although it is stale: {reason}"), line[0]


def test_an_exit3_count_leaves_out_stale_kept_roots(tmp_path, capsys, clock, monkeypatch):
    """A stale root kept by a failed move is not counted as kept without judging."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    stale, _reason = _stale_root_that_cannot_move(parent, monkeypatch, "rename-failed")
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "15")
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert f"{_q(stale)} although it is stale" in err
    assert "without judging them" not in err


@pytest.mark.parametrize("how", ["rename-failed", "name-taken", "name-unreadable"])
def test_an_exit3_after_a_failed_move_counts_the_stale_root_and_names_the_sweep_command(
    tmp_path, capsys, clock, monkeypatch, how
):
    """A stale root the sweep could not move aside is counted in begin's exit-3
    refusal, which then names the sweep command that can reclaim it."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    _stale_root_that_cannot_move(parent, monkeypatch, how)
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--label", "r01", "--min-free-gb", "15"
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    finish = f"python3 {shlex.quote(os.path.abspath(review_scratch.__file__))} sweep --session {OWN} --parent {shlex.quote(str(parent))}"
    assert err.splitlines()[0].endswith(
        f"; the sweep kept 1 stale root(s) it could not move aside; to finish it run: {finish}"
    ), err


def test_a_kept_root_line_with_neither_mark_after_its_path_is_not_a_kept_kind():
    """A line that names a root and ends as a later sweep judges it again counts as a
    stale root only when the stale mark follows its path, so a line with neither the
    unjudged nor the stale mark there is not counted as any kind of kept root."""
    line = (
        review_scratch.UNJUDGED_PREFIX + review_scratch.quoted("/tmp/pact-review-0") + " other; "
        + review_scratch.JUDGED_AGAIN_TAIL
    )
    assert review_scratch.kept_line_kind(line) is None


def test_an_exit3_after_a_delete_stopped_only_by_a_transient_error_counts_the_root_and_names_the_sweep_command(
    tmp_path, capsys, monkeypatch
):
    """A stale root whose delete stopped only on a one-off error (EMFILE here) is
    counted in begin's exit-3 refusal as one the sweep could not delete for a passing
    reason, which then names the sweep command that can reclaim it, and is not
    counted among the roots to remove by hand."""
    _clock_box(monkeypatch)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt",))
    real_unlink = os.unlink

    def out_of_descriptors(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE), "f.txt")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", out_of_descriptors)
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--label", "r01", "--min-free-gb", "15"
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert stale.is_dir(), err
    kept = [x for x in err.splitlines() if x.startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(stale)}")]
    assert len(kept) == 1 and kept[0].endswith(review_scratch.JUDGED_AGAIN_TAIL), err
    finish = f"python3 {shlex.quote(os.path.abspath(review_scratch.__file__))} sweep --session {OWN} --parent {shlex.quote(str(parent))}"
    assert err.splitlines()[0].endswith(
        f"; the sweep could not delete 1 stale root(s) for a passing reason; to finish it run: {finish}"
    ), err
    assert "by hand" not in err.splitlines()[0], err


def test_an_exit3_after_a_budget_stop_and_a_failed_move_names_both_and_one_command(
    tmp_path, capsys, monkeypatch
):
    """A sweep whose budget left a root after it kept a stale root it could not move
    aside reports both in one part of the exit-3 refusal, with one sweep command."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    stale, _reason = _stale_root_that_cannot_move(parent, monkeypatch, "rename-failed")
    left = make_session_root(parent, "0b1b2c3d", age_hours=200)
    walks = _spend_budget_on_walk(monkeypatch, clock, 2)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r01", "--min-free-gb", "15",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    assert walks[0] == str(stale), walks
    finish = f"python3 {shlex.quote(os.path.abspath(review_scratch.__file__))} sweep --session {OWN} --parent {shlex.quote(str(parent))}"
    assert (
        f"; the sweep stopped at its {review_scratch.SWEEP_BUDGET_SECONDS:g} s time budget with 1 root(s) left "
        f"and kept 1 stale root(s) it could not move aside; to finish it run: {finish}\n"
    ) in err, err
    assert err.count("to finish it run:") == 1, err
    assert "to re-check them run:" not in err, err
    assert _budget_line(left) in err, err
    assert stale.is_dir() and left.is_dir()


def test_an_exit3_counts_each_stale_root_a_failed_move_kept(tmp_path, capsys, clock, monkeypatch):
    """Two stale roots whose moves aside fail are counted as two."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    for tag in ("0a1b2c3d", "0a1b2c3e"):
        make_session_root(parent, tag, age_hours=200)
    real_rename = os.rename

    def failing_rename(src, dst, *args, **kwargs):
        if str(dst).startswith(review_scratch.SWEEPING_PREFIX):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "_native_noreplace", lambda: None)  # forward rename via os.rename
    monkeypatch.setattr(review_scratch.os, "rename", failing_rename)
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--label", "r01", "--min-free-gb", "15"
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert err.count(" although it is stale: rename failed: ") == 2, err
    assert "; the sweep kept 2 stale root(s) it could not move aside; to finish it run: " in err.splitlines()[0], err


MARKED_ERROR = "PermissionError: [Errno 13] Permission denied: 'r01/x without judging it: y'"


@pytest.mark.parametrize(
    ("tags", "error", "parent_name"),
    [
        (("0a1b2c3d",), None, "parent"),
        (("0a1b2c3d", "0e1f2a3b"), None, "parent"),
        (("0a1b2c3d",), MARKED_ERROR, "parent"),
        (("0a1b2c3d", "0e1f2a3b"), None, 'p" without judging it: q'),
    ],
    ids=["one-root", "two-roots", "error-names-the-keep-mark", "path-holds-a-quote-and-the-keep-mark"],
)
def test_an_exit3_names_no_sweep_command_for_a_root_an_earlier_sweep_could_not_delete(
    tmp_path, capsys, monkeypatch, tags, error, parent_name
):
    """A stale root kept from the record of a failed delete is to be removed by hand:
    begin's exit-3 refusal counts each one once as its own kind and says so, and names
    no sweep command for it, since a sweep would keep it again. A cached delete error
    naming an entry, or a path holding a quote and that mark, is still that kind only."""
    error = error or PROBE_ERROR
    parent, root, offset, _attempts = _held_root_in_real_time(
        tmp_path, monkeypatch, capsys, tags=tags, error=error, parent_name=parent_name
    )
    offset[0] = (HELD_START_HOURS + 1) * HOUR
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--label", "r01",
        "--min-free-gb", "15", "--orphan-hours", "24",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    for tag in tags:
        assert _held_line(parent / f"pact-review-{tag}", error) in err.splitlines(), err
    assert "could not move aside" not in err, err
    assert "to finish it run:" not in err, err
    assert "without judging them" not in err, err
    assert (
        f"; other sessions' review roots under {_q(parent)} are swept after 24 h idle; the sweep kept {len(tags)} stale "
        "root(s) an earlier sweep could not delete; remove them by hand (listed below)\n"
    ) in err, err

@pytest.mark.parametrize("with_plain", [False, True], ids=["held-only", "held-and-plain"])
def test_a_budget_spent_before_a_held_root_leaves_it_to_no_later_sweep(tmp_path, capsys, monkeypatch, with_plain):
    """A root held by an earlier sweep's cannot-delete record, reached after begin's
    budget is spent, is not named as left for the next sweep and draws no command to
    finish the sweep, since a sweep would only keep it again; a plain stale root
    reached then is still left, alone, in that warning. The held root gets no line of
    its own and its record is not renewed."""
    parent, root, offset, _attempts = _held_root_in_real_time(tmp_path, monkeypatch, capsys)
    offset[0] = (HELD_START_HOURS + 1) * HOUR
    plain = make_session_root(parent, "0e1f2a3b", age_hours=200) if with_plain else None
    record = _own_cache(parent)[root.name]
    calls = iter([0.0])
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: next(calls, 1e9))  # deadline 20, then spent
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--label", "r01",
        "--min-free-gb", "15", "--orphan-hours", "24",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert root.is_dir(), err
    budget = [line + "\n" for line in err.splitlines() if "time budget; left for the next sweep:" in line]
    if with_plain:
        assert budget == [_budget_line(plain)], err
        assert "with 1 root(s) left; to finish it run:" in err, err
    else:
        assert budget == [], err
        assert "to finish it run:" not in err, err
    assert _q(root) not in "".join(budget), err
    assert (
        f'{_q(root.name)}({_q("not judged: time budget spent before its walk; an earlier sweep could not delete it")})'
    ) in err, err
    assert str(root) not in err, err  # the summary line names only the basename
    assert _own_cache(parent).get(root.name) == record, _own_cache(parent)


@pytest.mark.parametrize("held", ["root", "aside-from-a-root"])
def test_a_held_root_forced_past_its_stale_keep_is_kept_by_the_delete_guard(tmp_path, capsys, monkeypatch, held):
    """A root, or an aside whose record came from its root, held by a cannot-delete
    record that reaches the move and delete steps anyway (its walk's stale keep
    bypassed here) is kept by the guard there with the held-root remove-by-hand line,
    and no delete is tried."""
    if held == "root":
        parent, root, offset, attempts = _held_root_in_real_time(tmp_path, monkeypatch, capsys)
    else:
        parent, root, _own, attempts, _first, second = _from_root_sweeps(tmp_path, monkeypatch, "stale")
        offset = None  # only the root case sweeps on the held root's clock
        assert any(f"sweep kept {_q(root)}" in w and "so remove" in w for w in second[1]), second
    real_first_walk = review_scratch._SweepCandidate._first_walk

    def first_walk_without_its_held_keep(self):
        held, self.undeletable = self.undeletable, None
        try:
            return real_first_walk(self)
        finally:
            self.undeletable = held

    monkeypatch.setattr(review_scratch._SweepCandidate, "_first_walk", first_walk_without_its_held_keep)
    record = _own_cache(parent)[root.name]
    if held == "root":
        _rc, payload, err = _sweep_at(capsys, parent, offset, 25)
        kept = [line for line in err.splitlines() if "although it is stale" in line]
        assert kept == [_held_line(root)], err
        assert (root / "r01" / "work.txt").is_file(), err
    else:
        warnings = []
        payload = review_scratch.sweep_parent(str(parent), OWN, 96, False, warnings, deadline=None, left=[])
        err = "\n".join(warnings)
        kept = [line for line in warnings if "although it is stale" in line]
        assert len(kept) == 1 and kept[0].startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} "), warnings
        assert kept[0].endswith(f"so remove {_q(root)} by hand"), warnings
        assert (root / "r01" / "stuck").is_file(), err
    assert attempts == [], (attempts, err)
    assert root.is_dir(), err
    assert payload["swept"] == [], payload
    assert _reasons(payload)[root.name] == f"cannot delete: {PROBE_ERROR} (cached)", payload
    assert _own_cache(parent).get(root.name) == record, _own_cache(parent)


@pytest.mark.parametrize("held", ["aside-from-a-root", "root"])
def test_a_held_walk_stopped_at_the_entry_limit_is_listed_only_for_an_aside(tmp_path, capsys, monkeypatch, held):
    """A held aside from a root whose begin walk stops at the entry limit gets the
    entry-limit 'kept without judging it' line and the command to re-check it, since a
    later sweep renames it back once it finds it live; a held root under its own name
    stays silent there, since a sweep would only keep it again."""
    if held == "root":
        parent, path, offset, attempts = _held_root_in_real_time(tmp_path, monkeypatch, capsys)
        offset[0] = (HELD_START_HOURS + 1) * HOUR
    else:
        parent, path, _own, attempts, _first, second = _from_root_sweeps(tmp_path, monkeypatch, "stale")
        assert any(f"sweep kept {_q(path)}" in w and "so remove" in w for w in second[1]), second
    record = _own_cache(parent)[path.name]
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN, "--label", "r01",
        "--min-free-gb", "15",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert attempts == [] and path.is_dir(), err
    assert _own_cache(parent).get(path.name) == record, _own_cache(parent)
    line = f"{review_scratch.UNJUDGED_PREFIX}{_q(path)} without judging it: entry-limit"
    if held == "root":
        assert str(path) not in err, err
        assert "to re-check them run:" not in err, err
    else:
        assert [entry for entry in err.splitlines() if entry.startswith(line)], err
        assert "; to re-check them run: " in err, err


@pytest.mark.parametrize(
    "stage, reason",
    [
        ("before-walk", "sweep time budget spent"),
        ("walk-stopped", "not judged: walk stopped at the time budget; an earlier sweep could not delete it"),
    ],
    ids=["before-walk", "walk-stopped"],
)
def test_a_budget_spent_on_a_held_aside_from_a_root_leaves_it_for_a_later_sweep(
    tmp_path, capsys, monkeypatch, stage, reason
):
    """An aside held by a cannot-delete record that came from its root, whose begin's
    budget is spent before its walk or stops that walk, is left for the next sweep with
    the command to finish it, since a later sweep walks it first and renames it back if
    it is live; its held record stays as it was."""
    parent, aside, _own, attempts, _first, second = _from_root_sweeps(tmp_path, monkeypatch, "stale")
    assert any(f"sweep kept {_q(aside)}" in w and "so remove" in w for w in second[1]), second
    record = _own_cache(parent)[aside.name]
    if stage == "before-walk":
        calls = iter([0.0])
        monkeypatch.setattr(review_scratch, "_monotonic", lambda: next(calls, 1e9))  # deadline 20, then spent
    else:
        _spend_budget_on_walk(monkeypatch, _monotonic_box(monkeypatch), 1)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN, "--label", "r01",
        "--min-free-gb", "15",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert [line + "\n" for line in err.splitlines() if "time budget; left for the next sweep:" in line] == [
        _budget_line(aside)
    ], err
    assert "with 1 root(s) left; to finish it run:" in err, err
    assert f"{_q(aside.name)}({_q(reason)})" in err, err
    assert attempts == [] and aside.is_dir()
    assert _own_cache(parent).get(aside.name) == record, _own_cache(parent)


@pytest.mark.parametrize("tags", [("0a1b2c3d",), ("0a1b2c3d", "0e1f2a3b")], ids=["one-root", "two-roots"])
def test_an_exit3_counts_the_roots_its_sweep_left_aside_because_their_names_were_taken(
    tmp_path, capsys, clock, monkeypatch, tags
):
    """A stale root whose name another session took while its aside was re-checked
    stays aside: begin's exit-3 refusal counts it as its own kind, quotes the name in
    its warning, says a sweep run an hour or more later judges it again or to remove
    it by hand, and names no sweep command for it."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    roots = {tag: make_session_root(parent, tag, age_hours=200) for tag in tags}
    real_judge = review_scratch.judge_liveness_fd

    def retake_the_name_at_the_recheck(fd, display, *args, **kwargs):
        name = os.path.basename(display)
        if name.startswith(review_scratch.SWEEPING_PREFIX):
            roots[name[len(review_scratch.SWEEPING_PREFIX):].split("-")[0]].mkdir(mode=0o700)
            return ("fresh", "recreated")
        return real_judge(fd, display, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", retake_the_name_at_the_recheck)
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--label", "r01",
        "--min-free-gb", "15", "--orphan-hours", "24",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    asides = sorted(_asides(parent))
    assert len(asides) == len(tags), sorted(p.name for p in parent.iterdir())
    for aside in asides:
        root = roots[aside[len(review_scratch.SWEEPING_PREFIX):].split("-")[0]]
        assert (
            f"review-scratch: warning: live after rename; left as {_q(f'{parent}/{aside}')} "
            f"because {_q(root.name)} exists"
        ) in err.splitlines(), err
    assert "to finish it run:" not in err, err
    assert "without judging them" not in err, err
    assert (
        f"; other sessions' review roots under {_q(parent)} are swept after 24 h idle; the sweep left {len(tags)} "
        "root(s) aside because their names were taken (listed below); a sweep run "
        f"{review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h or more later judges them again, or remove them by hand\n"
    ) in err, err


def test_an_exit3_counts_a_left_aside_root_whose_reason_quotes_the_mark_before_its_own(
    tmp_path, capsys, clock, monkeypatch
):
    """A left-aside warning whose reason quotes a path holding '; left as ' (the
    emptiness check's error names the aside, under a parent named with that text)
    is still counted as one root left aside: the real mark is not the first one."""
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path, "x; left as y")
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge, real_is_empty = review_scratch.judge_liveness_fd, review_scratch._is_empty_dir
    rechecked = []

    def retake_the_name_at_the_recheck(fd, display, *args, **kwargs):
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX):
            root.mkdir(mode=0o700)  # the session makes its root again meanwhile
            rechecked.append(display)
            return ("no-evidence", "")
        return real_judge(fd, display, *args, **kwargs)

    def is_empty_fails_after_the_recheck(fd):
        if rechecked:
            raise OSError(errno.EMFILE, "Too many open files")
        return real_is_empty(fd)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", retake_the_name_at_the_recheck)
    monkeypatch.setattr(review_scratch, "_is_empty_dir", is_empty_fails_after_the_recheck)
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--label", "r01",
        "--min-free-gb", "15", "--orphan-hours", "24",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    asides = _asides(parent)
    assert len(asides) == 1, sorted(p.name for p in parent.iterdir())
    aside = _q(f"{parent}/{asides[0]}")
    assert "; left as " in aside, aside
    assert (
        f"review-scratch: warning: cannot judge after rename: {aside}: [Errno 24] Too many open files; "
        f"left as {aside} because {_q(root.name)} exists"
    ) in err.splitlines(), err
    assert "the sweep left 1 root(s) aside because their names were taken (listed below)" in err, err


@pytest.mark.parametrize("raised", ["oserror", "refusal"])
def test_a_creation_failure_after_the_sweep_carries_the_sweep_report(
    tmp_path, capsys, clock, monkeypatch, raised
):
    """A round-start begin that swept and then fails to create the round
    still prints the sweep summary and each sweep warning, one line each."""
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 1)
    monkeypatch.setattr(
        review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=50 * 1024 ** 3)
    )
    real_ensure = review_scratch.ensure_private_child

    def failing_ensure(parent_fd, name, display_path):
        if name == "r01":
            if raised == "refusal":
                raise review_scratch.Refusal(f"refused {display_path}")
            raise OSError(errno.EIO, "I/O error", display_path)
        return real_ensure(parent_fd, name, display_path)

    monkeypatch.setattr(review_scratch, "ensure_private_child", failing_ensure)
    parent = sweep_parent_dir(tmp_path)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0")
    assert rc == (review_scratch.REFUSED if raised == "refusal" else review_scratch.USAGE), err
    assert out == ""
    lines = err.splitlines()
    assert any(x.startswith(f"review-scratch: sweep parent={_q(parent)} ") for x in lines), err
    assert any(
        x.startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(stale)} without judging it: entry-limit") for x in lines
    ), err


# ---------------------------------------------------------------------------
# Vanished entries, transient errors never cached, no-evidence reported,
# the source-side swap moved back, a vanished root silent, lane flag refused,
# the aside name never replaced.
# ---------------------------------------------------------------------------


def _wrap_module_stat(monkeypatch, name, action):
    """Wrap review_scratch.os.stat: for a dir_fd-relative stat of name, run
    action(dir_fd) first (it may delete the entry or raise)."""
    real_stat = os.stat

    def wrapped(path, *args, **kwargs):
        if path == name and kwargs.get("dir_fd") is not None:
            action(kwargs["dir_fd"])
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "stat", wrapped)


def test_an_entry_that_vanishes_during_the_walk_is_skipped(tmp_path, capsys, clock, monkeypatch):
    """A file removed between the listing and its stat is skipped;
    the root is judged on what is left, not kept as an error."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/a.txt", "r01/gone.txt"))
    _wrap_module_stat(monkeypatch, "gone.txt", lambda fd: os.unlink("gone.txt", dir_fd=fd))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)], err
    assert review_scratch.UNJUDGED_MARK not in err


def test_a_subdirectory_that_vanishes_during_the_walk_is_skipped(tmp_path, capsys, clock, monkeypatch):
    """A subdirectory removed after its parent was listed is skipped."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/a.txt", "r01/sub/b.txt"))
    real_open = os.open
    gone = []

    def vanishing_open(path, flags, *args, **kwargs):
        if path == "sub" and flags & os.O_DIRECTORY and not gone:
            gone.append(path)
            shutil.rmtree(root / "r01" / "sub")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "open", vanishing_open)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert gone, "the walk never opened the subdirectory"
    assert payload["swept"] == [str(root)], err
    assert review_scratch.UNJUDGED_MARK not in err


def test_a_transient_walk_error_is_reported_but_never_cached(tmp_path, capsys, clock, monkeypatch):
    """An error such as EMFILE keeps the
    root unjudged this sweep, but no record is written, so the next sweep walks."""
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/busy.txt",))

    def emfile(_fd):
        raise OSError(errno.EMFILE, "Too many open files")

    _wrap_module_stat(monkeypatch, "busy.txt", emfile)
    for _ in range(2):
        rc, _payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} without judging it: cannot judge: " in err, err
        assert "(cached)" not in err
    assert not (own / review_scratch.SWEEP_CACHE).exists(), "a transient error was cached"


def test_a_mount_point_is_reported_and_cached(tmp_path, capsys, clock, monkeypatch):
    """A mount point is a lasting reason, so it is cached."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/a.txt", "r01/mnt/b.txt"))
    real_stat = os.stat

    def other_device(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if path != "mnt" or kwargs.get("dir_fd") is None:
            return st
        fields = {k: getattr(st, k) for k in dir(st) if k.startswith("st_")}
        fields["st_dev"] = st.st_dev + 1
        return types.SimpleNamespace(**fields)

    monkeypatch.setattr(review_scratch.os, "stat", other_device)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert f"{_q(root)} without judging it: cannot judge: mount point at " in err, err
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert "(cached)" in err, "a mount point was not cached"


def test_a_root_with_no_counted_file_is_reported_and_cached(tmp_path, capsys, clock):
    """A root with no counted file is kept, reported as
    no-evidence, and cached; its skipped reason stays no-evidence."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=())
    (root / "r01" / "empty").mkdir(mode=0o700, parents=True)
    _date_subdirs(root, NOW + AHEAD)  # directories too far ahead to date it
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert root.is_dir()
    assert _reasons(payload)[root.name] == FUTURE_REASON  # its directories are dated ahead
    assert f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} without judging it: {FUTURE_REASON}; " in err, err
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert (
        f"{_q(root)} without judging it: {FUTURE_REASON} (cached); remove it by hand once its session is dead, "
        "or a later sweep removes it once those dates plus the orphan age pass\n"
    ) in err, err

def _old_root_with_a_file_dated_ahead(parent, tag="0a1b2c3d"):
    """A marked root whose marker and round file are 200 h old, plus one
    counted file dated past the future slack."""
    root = make_session_root(parent, tag, age_hours=200)
    ahead = root / "r01" / "lane" / "new.txt"
    ahead.write_text("x", encoding="utf-8")
    os.utime(ahead, (NOW + AHEAD, NOW + AHEAD))
    return root, ahead


def test_a_root_holding_one_entry_dated_ahead_is_kept_beside_old_entries(tmp_path, capsys, clock):
    """Contents dated over 1 h ahead keep a root unjudged whatever the age of
    its other entries: an old marker and an old file do not make it stale."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)  # the record lives in your own root
    root, _ahead = _old_root_with_a_file_dated_ahead(parent)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [], payload
    assert root.is_dir() and (root / review_scratch.SESSION_MARKER).is_file()
    assert _reasons(payload)[root.name] == FUTURE_REASON, payload
    assert f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} without judging it: {FUTURE_REASON}; " in err, err
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == f"{FUTURE_REASON} (cached)", payload


@pytest.mark.parametrize(
    ("hours_later", "swept"),
    [(1, False), (review_scratch.DEFAULT_ORPHAN_HOURS + 4, True)],
    ids=["within-the-age", "past-the-age"],
)
def test_a_root_whose_entry_dated_ahead_has_come_into_range_is_judged_normally(
    tmp_path, capsys, monkeypatch, hours_later, swept
):
    """Once the clock passes an entry that was dated ahead it counts like any
    other: the root is live within the orphan age and swept once that age
    has passed since the entry's date."""
    parent = sweep_parent_dir(tmp_path)
    root, _ahead = _old_root_with_a_file_dated_ahead(parent)
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW + AHEAD + hours_later * HOUR)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert (str(root) in payload["swept"]) is swept, payload
    assert root.exists() is not swept
    if not swept:
        assert _reasons(payload)[root.name].startswith("live: "), payload


def test_a_root_dated_ahead_at_the_re_check_after_rename_is_moved_back_and_kept(tmp_path, capsys, clock, monkeypatch):
    """A root judged stale whose contents are dated ahead by the re-check after
    the rename is moved back to its name and kept unjudged, never deleted."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def date_ahead_before_the_re_check(fd, display, now, threshold_s, deadline, **kwargs):
        calls.append(display)
        if len(calls) == 2:
            ahead = os.path.join(display, "r01", "lane", "new.txt")
            with open(ahead, "w", encoding="utf-8") as handle:
                handle.write("x")
            os.utime(ahead, (NOW + AHEAD, NOW + AHEAD))
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", date_ahead_before_the_re_check)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert len(calls) == 2, calls
    assert payload["swept"] == [], payload
    assert root.is_dir() and (root / "r01" / "lane" / "new.txt").is_file()
    assert f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} without judging it: no-evidence after rename: " in err, err
    assert "contents dated in the future" in err, err
    assert not [p for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)]


@pytest.mark.parametrize("name_taken", [False, True], ids=["restored", "name-taken"])
def test_a_dead_sweepers_aside_holding_an_entry_dated_ahead_is_treated_as_live(
    tmp_path, capsys, clock, monkeypatch, name_taken
):
    """An aside of a dead sweeper with an entry dated over 1 h ahead beside old
    files may be live: it is renamed back to its session root's name like any
    live aside, or left as an aside when that name is taken, never deleted."""
    parent = sweep_parent_dir(tmp_path)
    aside = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    marker = aside / review_scratch.SESSION_MARKER
    marker.write_text("0a1b2c3d\n", encoding="utf-8")
    _age(marker, 200)
    ahead = aside / "r01" / "new.txt"
    ahead.write_text("x", encoding="utf-8")
    os.utime(ahead, (NOW + AHEAD, NOW + AHEAD))
    home = parent / "pact-review-0a1b2c3d"
    if name_taken:
        make_session_root(parent, "0a1b2c3d", age_hours=1)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [], payload
    reason = _reasons(payload)[aside.name]
    if name_taken:
        assert reason == "live: contents dated in the future", payload
        assert aside.is_dir() and ahead.is_file()
        _, again, _ = _sweep(capsys, parent)
        assert _reasons(again)[aside.name] == "live: contents dated in the future", again
    else:
        assert reason == f"live: contents dated in the future; restored to {home}", payload
        assert not aside.exists()
        assert (home / "r01" / "new.txt").is_file()
        assert f"sweep found {_q(aside)} live and renamed it back to {_q(home)}" in err, err

def test_an_aside_dated_ahead_at_the_re_check_after_rename_is_kept_not_deleted(tmp_path, capsys, clock, monkeypatch):
    """A dead sweeper's aside judged stale whose contents are dated ahead by the
    re-check after the rename counts as found live there: it goes back to its
    aside name and is not deleted."""
    parent = sweep_parent_dir(tmp_path)
    aside = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def date_ahead_before_the_re_check(fd, display, now, threshold_s, deadline, **kwargs):
        calls.append(display)
        if len(calls) == 2:
            ahead = os.path.join(display, "r01", "new.txt")
            with open(ahead, "w", encoding="utf-8") as handle:
                handle.write("x")
            os.utime(ahead, (NOW + AHEAD, NOW + AHEAD))
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", date_ahead_before_the_re_check)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert len(calls) == 2, calls
    assert payload["swept"] == [], payload
    assert aside.is_dir() and (aside / "r01" / "new.txt").is_file()
    assert _reasons(payload)[aside.name] == "live after rename: contents dated in the future", payload


@pytest.mark.parametrize("name_taken", [False, True], ids=["restored", "name-taken"])
def test_a_dead_sweepers_aside_whose_only_entry_dated_ahead_is_a_directory_is_treated_as_live(
    tmp_path, capsys, clock, monkeypatch, name_taken
):
    """A directory dated over 1 h ahead is evidence in an aside as a file is
    (a partial delete cannot date one ahead): the aside is renamed back to its
    session root's name, or left as an aside when that name is taken."""
    parent = sweep_parent_dir(tmp_path)
    aside = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    marker = aside / review_scratch.SESSION_MARKER
    marker.write_text("0a1b2c3d\n", encoding="utf-8")
    _age(marker, 200)
    ahead = aside / "r01"
    os.utime(ahead, (NOW + AHEAD, NOW + AHEAD))
    home = parent / "pact-review-0a1b2c3d"
    if name_taken:
        make_session_root(parent, "0a1b2c3d", age_hours=1)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [], payload
    reason = _reasons(payload)[aside.name]
    if name_taken:
        assert reason == "live: contents dated in the future", payload
        assert (aside / "r01" / "f.txt").is_file()
    else:
        assert reason == f"live: contents dated in the future; restored to {home}", payload
        assert not aside.exists() and (home / "r01" / "f.txt").is_file()
        assert f"sweep found {_q(aside)} live and renamed it back to {_q(home)}" in err, err


def _set_marker(root, kind):
    """Give ROOT a marker naming another session, or a non-regular marker."""
    marker = root / review_scratch.SESSION_MARKER
    marker.unlink()
    if kind == "names-another-session":
        marker.write_text("0e1b2c3d\n", encoding="utf-8")
        _age(marker, 200)
    elif kind == "symlink":
        target = root / "elsewhere"
        target.write_text(root.name.split("-")[-1] + "\n", encoding="utf-8")
        _age(target, 200)
        marker.symlink_to(target.name)
    elif kind == "directory":
        marker.mkdir(mode=0o700)
    else:
        os.mkfifo(marker, 0o600)


@pytest.mark.parametrize("kind", ["names-another-session", "symlink", "directory", "fifo"])
def test_a_root_whose_marker_is_wrong_or_not_a_file_is_cached(tmp_path, capsys, clock, kind):
    """A root whose marker names another session, or is not a regular file, is
    recorded like the other roots kept unjudged: the sweep command reports it
    as cached, and a round-start begin skips it without a warning line."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)  # the record lives in your own root
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _set_marker(root, kind)
    def kept_line(path, reason):
        if kind == "names-another-session":
            return _mismatch_kept_line(path, reason, "0e1b2c3d")
        return _kept_line(path, reason)

    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    reason = _reasons(payload)[root.name]
    if kind == "names-another-session":
        assert reason == "marker mismatch", payload
    else:
        assert reason.startswith("marker: ") and "session marker" in reason, payload
    assert kept_line(root, reason) in err, err
    assert _own_cache(parent)[root.name]["reason"] == reason
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == f"{reason} (cached)", payload
    assert kept_line(root, f"{reason} (cached)") in err, err
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert str(root) not in err, err
    assert root.is_dir()


@pytest.mark.parametrize(
    ("text", "tail"),
    [
        pytest.param(
            "0e1b2c3d",
            'its marker names session "0e1b2c3d"; remove it by hand once that session is dead',
            id="a-session-tag",
        ),
        pytest.param(
            "0E1B2C3D",
            'its marker reads "0E1B2C3D", which is not a session tag; remove it by hand once no session is using it',
            id="uppercase-not-a-tag",
        ),
        pytest.param(
            "ab\x1bcd",
            "its marker reads " + _q("ab\x1bcd") + ", which is not a session tag; remove it by hand once no "
            "session is using it",
            id="control-character",
        ),
        pytest.param(
            "x" * 32,
            f"its marker reads \"{'x' * 32}\", which is not a session tag; remove it by hand once no session is "
            "using it",
            id="32-characters-whole",
        ),
        pytest.param(
            "y" * 32 + "Z" * 100,
            f"its marker reads \"{'y' * 32}\" (cut to its first 32 characters), which is not a session tag; "
            "remove it by hand once no session is using it",
            id="longer-cut-at-32",
        ),
    ],
)
def test_a_mismatched_marker_kept_line_names_its_session_or_quotes_its_text_cut_short(
    tmp_path, capsys, clock, text, tail
):
    """A root kept for a marker that is not this session's: a marker holding a
    session tag is named as that session; any other text is quoted, cut to its
    first 32 characters with a mark, as not a session tag. The sweep command
    writes the same line again from its record."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)  # the record lives in your own root
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    marker = root / review_scratch.SESSION_MARKER
    marker.write_text(text + "\n", encoding="utf-8")
    _age(marker, 200)
    for suffix in ("", " (cached)"):
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert _reasons(payload)[root.name] == f"marker mismatch{suffix}", payload
        line = f"review-scratch: warning: sweep kept {_q(root)} without judging it: marker mismatch{suffix}; {tail}\n"
        assert line in err, err
        assert "the session with that tag is dead" not in err, err  # the wording before the session was named
        assert ("which is not a session tag" in err) is (text != "0e1b2c3d"), err
        assert ("(cut to its first" in err) is (len(text) > 32), err
    assert root.is_dir()


def test_a_root_whose_marker_names_its_own_session_again_is_judged_not_kept_from_its_record(
    tmp_path, capsys, clock
):
    """A marker-mismatch record holds only while the marker is still wrong: once
    it names the root's own session again (the root's own times unchanged), the
    next sweep judges the root, here stale, so it is swept."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)  # the record lives in your own root
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _set_marker(root, "names-another-session")
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _own_cache(parent)[root.name]["reason"] == "marker mismatch"
    before = os.stat(root)
    marker = root / review_scratch.SESSION_MARKER
    marker.write_text("0a1b2c3d\n", encoding="utf-8")
    _age(marker, 200)
    after = os.stat(root)
    assert (after.st_mtime_ns, after.st_ctime_ns) == (before.st_mtime_ns, before.st_ctime_ns)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)], payload
    assert not root.exists()


def _marker_owned_by_another_user(monkeypatch, root):
    """Make the fstat of ROOT's marker report another uid, for any test user."""
    marker = os.stat(root / review_scratch.SESSION_MARKER)
    target = (marker.st_dev, marker.st_ino)
    real_fstat = os.fstat

    def fstat(fd):
        st = real_fstat(fd)
        if (st.st_dev, st.st_ino) != target:
            return st
        fields, extra = typing.cast(tuple, st.__reduce__())[1]  # all fields, the ns times included
        fields = list(fields)
        fields[4] = os.geteuid() + 1  # st_uid
        foreign = os.stat_result(fields, extra)
        assert (foreign.st_mtime_ns, foreign.st_ctime_ns) == (st.st_mtime_ns, st.st_ctime_ns)
        return foreign

    monkeypatch.setattr(review_scratch.os, "fstat", fstat)


def test_a_root_whose_marker_another_user_owns_is_kept_not_judged(tmp_path, capsys, clock, monkeypatch):
    """The sweep refuses a marker that names the root's tag but is owned by
    another user: the root is kept, reported and recorded, never swept."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)  # the record lives in your own root
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _marker_owned_by_another_user(monkeypatch, root)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    reason = f"marker: session marker must be owned by the current user: {_q(root / review_scratch.SESSION_MARKER)}"
    assert _reasons(payload)[root.name] == reason, payload
    assert _kept_line(root, reason) in err, err
    assert payload["swept"] == [] and (root / "r01" / "lane" / "f.txt").is_file()
    assert _own_cache(parent)[root.name]["reason"] == reason


@pytest.mark.parametrize("refusal", ["refused-read", pytest.param("mode-000", marks=needs_non_root)])
def test_a_root_whose_refused_marker_is_readable_again_is_judged_not_kept_from_its_record(
    tmp_path, capsys, clock, monkeypatch, refusal
):
    """A refused-marker record holds only while the marker is still refused:
    once it reads as the root's own tag again (the root's own times unchanged),
    the next sweep judges the root, here stale, so it is swept. Replacing the
    marker would change the root's ctime and miss the record anyway, so the
    refusal is a read that fails (for any user) or mode 000 (not as root)."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)  # the record lives in your own root
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    marker = root / review_scratch.SESSION_MARKER
    real_read = review_scratch.read_session_marker_at
    if refusal == "mode-000":
        os.chmod(marker, 0o000)
    else:
        def refusing_read(fd, display, **kwargs):
            if display.endswith(root.name):
                raise review_scratch.Refusal(f"cannot read session marker {display}: refused")
            return real_read(fd, display, **kwargs)

        monkeypatch.setattr(review_scratch, "read_session_marker_at", refusing_read)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    reason = _reasons(payload)[root.name]
    assert reason.startswith("marker: ") and "session marker" in reason, payload
    assert _own_cache(parent)[root.name]["reason"] == reason
    before = os.stat(root)
    if refusal == "mode-000":
        os.chmod(marker, 0o600)
    else:
        monkeypatch.setattr(review_scratch, "read_session_marker_at", real_read)
    after = os.stat(root)
    assert (after.st_mtime_ns, after.st_ctime_ns) == (before.st_mtime_ns, before.st_ctime_ns)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)], payload
    assert not root.exists()


def test_begins_sweep_moves_no_stale_root_aside_once_its_budget_is_spent(tmp_path, capsys, monkeypatch):
    """A round-start begin checks its budget again before it moves a root it
    judged stale aside: once spent, the root stays where it is, named as left
    for the next sweep and recorded as "budget" on its own times, so the next
    begin visits it last; the sweep command, which has no budget, deletes it."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd
    walks = []

    def spend_once_judged(fd, display, now, threshold_s, deadline, **kwargs):
        walks.append(display)
        verdict = real_judge(fd, display, now, threshold_s, deadline, **kwargs)
        clock[0] = review_scratch.SWEEP_BUDGET_SECONDS  # spent after the walk finished in time
        return verdict

    renames = []
    real_rename = review_scratch._rename_noreplace_at

    def recording_rename(src, dst, dir_fd):
        renames.append((src, dst))
        return real_rename(src, dst, dir_fd)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", spend_once_judged)
    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", recording_rename)
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert json.loads(out)["swept"] == []
    assert len(walks) == 1 and renames == [], (walks, renames)
    assert (root / "r01" / "lane" / "f.txt").is_file() and _asides(parent) == []
    assert _budget_line(root) in err, err
    _assert_budget_record(parent, root)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)], payload
    assert not root.exists() and _asides(parent) == []


@pytest.mark.parametrize(
    ("verdict", "line", "cached"),
    [
        (
            ("no-evidence", ""),
            "without judging it: no-evidence after rename; remove it by hand once its session is dead",
            True,
        ),
        (
            ("no-evidence", review_scratch.FUTURE_DETAIL),
            "without judging it: no-evidence after rename: contents dated in the future; "
            "remove it by hand once its session is dead, "
            "or a later sweep removes it once those dates plus the orphan age pass",
            True,
        ),
        (
            ("mount-point", "mount point at X"),
            "without judging it: cannot judge after rename: mount point at X; "
            "remove it by hand once its session is dead",
            True,
        ),
        (
            ("unreadable", "unreadable directory X"),
            "without judging it: cannot judge after rename: unreadable directory X; "
            "remove it by hand once its session is dead",
            True,
        ),
        (
            ("error", "boom"),
            "without judging it: cannot judge after rename: boom; not recorded, so a later sweep judges it again",
            False,
        ),
        (
            ("entry-limit", "X"),
            "without judging it: entry-limit after rename; "
            "run the sweep command, which has no entry limit, to judge it",
            True,
        ),
    ],
)
def test_the_re_check_after_rename_caches_only_lasting_reasons(
    tmp_path, capsys, clock, monkeypatch, verdict, line, cached
):
    """The re-check after the rename caches no-evidence and a mount
    point, never a transient error; the root is moved back either way. Each
    line ends with its advice: a recorded keep says to remove it by hand, a
    one-off error says a later sweep judges it again."""
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def second_call_forced(fd, display, now, threshold_s, deadline, **kwargs):
        calls.append(display)
        if len(calls) == 2:
            return verdict
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", second_call_forced)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert len(calls) == 2 and root.is_dir()
    assert f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} {line}" in err.splitlines(), err
    assert (own / review_scratch.SWEEP_CACHE).exists() is cached
    if verdict[0] == review_scratch.ENTRY_LIMIT_REASON:
        _peer_review_entry_limit_reason(f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} {line}", root)


def test_a_lasting_keep_whose_record_cannot_be_written_still_advises_removal_by_hand(
    tmp_path, capsys, clock, monkeypatch
):
    """A lasting walk verdict (a mount point) whose record cannot be written because
    fstat fails keeps the root unrecorded, but its warning still says to remove it by
    hand: the keep is lasting, so a later sweep would keep it again."""
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    walked = []
    real_fstat = os.fstat

    def judge_mount_point(*args, **kwargs):
        walked.append(True)
        return ("mount-point", "mount point at X")

    def fstat_fails_after_the_walk(fd):
        if walked:
            walked.clear()  # only the record's fstat, right after the walk
            raise OSError(errno.EIO, "Input/output error")
        return real_fstat(fd)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge_mount_point)
    monkeypatch.setattr(review_scratch.os, "fstat", fstat_fails_after_the_walk)
    rc, payload, err = _sweep(capsys, parent)
    monkeypatch.setattr(review_scratch.os, "fstat", real_fstat)
    assert rc == 0, err
    reason = "cannot judge: mount point at X"
    assert _reasons(payload)[root.name] == reason, payload
    assert [line for line in err.splitlines() if str(root) in line and "warning" in line] == [
        _kept_line(root, reason).rstrip("\n")
    ], err
    assert not (own / review_scratch.SWEEP_CACHE).exists(), "a record was written despite the fstat error"
    assert root.is_dir() and _asides(parent) == []


def test_a_walk_error_before_the_move_says_a_later_sweep_judges_it_again(tmp_path, capsys, clock, monkeypatch):
    """A one-off error in the walk before the move aside keeps the root unrecorded,
    and its warning says a later sweep judges it again, not to remove it by hand."""
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    monkeypatch.setattr(review_scratch, "judge_liveness_fd", lambda *a, **k: ("error", "boom"))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    reason = _reasons(payload)[root.name]
    assert [line for line in err.splitlines() if str(root) in line and "warning" in line] == [
        _again_line(root, reason)
    ], err
    assert "boom" in reason, payload
    assert not (own / review_scratch.SWEEP_CACHE).exists()
    assert root.is_dir() and _asides(parent) == []


@pytest.mark.parametrize(
    ("verdict", "why"),
    [
        (("error", "boom"), "cannot judge after rename: boom"),
        (("mount-point", "mount point at X"), "cannot judge after rename: mount point at X"),
        (("unreadable", "unreadable directory X"), "cannot judge after rename: unreadable directory X"),
        (("no-evidence", review_scratch.FUTURE_DETAIL), "no-evidence after rename: contents dated in the future"),
        (("walk-limit", "X"), "walk-limit after rename"),
        (("entry-limit", "X"), "entry-limit after rename"),
        (("fresh", "X"), "live after rename"),
    ],
)
def test_a_re_check_that_cannot_move_the_root_back_names_its_verdict(
    tmp_path, capsys, clock, monkeypatch, verdict, why
):
    """When the root's name is taken again while its aside is re-checked, the
    warning names the re-check's actual verdict and where the root was left;
    'live after rename' is said only for a root found live."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def second_call_retakes_the_name(fd, display, now, threshold_s, deadline, **kwargs):
        calls.append(display)
        if len(calls) == 2:
            root.mkdir(mode=0o700)  # the session makes its root again meanwhile
            return verdict
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", second_call_retakes_the_name)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    asides = _asides(parent)
    assert len(asides) == 1 and list(root.iterdir()) == [], sorted(p.name for p in parent.iterdir())
    message = f"{why}; left as {parent}/{asides[0]} because {root.name} exists"  # a reason stays unquoted
    warning = f"review-scratch: warning: {why}; left as {_q(f'{parent}/{asides[0]}')} because {_q(root.name)} exists"
    assert [line for line in err.splitlines() if "warning" in line] == [warning], err
    assert _reasons(payload)[root.name] == message, payload


def test_an_emptiness_check_error_with_the_name_taken_names_the_error(tmp_path, capsys, clock, monkeypatch):
    """An error from the emptiness check of an emptied aside, with the root's name
    taken again meanwhile, is named in the warning that says where the root was left."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd

    def judge(fd, display, *args, **kwargs):
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX):
            root.mkdir(mode=0o700)  # the session makes its root again meanwhile
            return ("no-evidence", "")
        return real_judge(fd, display, *args, **kwargs)

    def is_empty_fails(fd):
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    monkeypatch.setattr(review_scratch, "_is_empty_dir", is_empty_fails)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    asides = _asides(parent)
    assert len(asides) == 1, sorted(p.name for p in parent.iterdir())
    aside = f"{parent}/{asides[0]}"
    why = f"cannot judge after rename: {_q(aside)}: [Errno 24] Too many open files"
    message = f"{why}; left as {aside} because {root.name} exists"  # a reason stays unquoted
    warning = f"review-scratch: warning: {why}; left as {_q(aside)} because {_q(root.name)} exists"
    assert [line for line in err.splitlines() if "warning" in line] == [warning], err
    assert _reasons(payload)[root.name] == message, payload


def test_the_sweep_command_judges_again_an_entry_limit_kept_at_the_re_check(
    tmp_path, capsys, clock, monkeypatch
):
    """An entry-limit verdict at the re-check is recorded under its own reason,
    and the next sweep command walks the root again instead of reading the record."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def second_call_forced(fd, display, now, threshold_s, deadline, **kwargs):
        calls.append(display)
        if len(calls) == 2:
            return ("entry-limit", "X")
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", second_call_forced)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0 and root.is_dir(), err
    assert _own_cache(parent)[root.name]["reason"] == "entry-limit after rename"
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)] and "(cached)" not in err, err
    assert root.name not in _own_cache(parent)


def _slow_re_check(monkeypatch, parent, fail_stamp=False):
    """Make the re-check walk (the second judge call) take 10 s of clock per stat,
    so a walk of the 1300-file root lasts past LEFTOVER_ACTIVE_SECONDS. Return what
    a concurrent sweeper's gate reads at the end of that walk, the stamp attempts
    made during it, and the box holding the clock; FAIL_STAMP makes every stamp
    during the walk fail."""
    box = _clock_box(monkeypatch)
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: box[0])
    real_judge = review_scratch.judge_liveness_fd
    real_stat = os.stat
    real_utime = os.utime
    walking = []
    stamps = []
    seen = {}

    def ticking_stat(*args, **kwargs):
        if walking:
            box[0] += 10
        return real_stat(*args, **kwargs)

    def watched_utime(path, *args, **kwargs):
        if walking and isinstance(path, int):
            stamps.append(box[0])
            if fail_stamp:
                raise PermissionError(13, "denied")
        return real_utime(path, *args, **kwargs)

    def judge(fd, display, now, threshold_s, deadline, **kwargs):
        seen["calls"] = seen.get("calls", 0) + 1
        if seen["calls"] != 2:
            return real_judge(fd, display, now, threshold_s, deadline, **kwargs)
        walking.append(True)
        try:
            verdict = real_judge(fd, display, now, threshold_s, deadline, **kwargs)
        finally:
            walking.clear()
        aside = [p for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)]
        seen["active"] = review_scratch._leftover_active(real_stat(aside[0], follow_symlinks=False))
        seen["walk_seconds"] = box[0] - NOW
        return ("fresh", "forced live") if fail_stamp else verdict

    monkeypatch.setattr(review_scratch.os, "stat", ticking_stat)
    monkeypatch.setattr(review_scratch.os, "utime", watched_utime)
    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    return seen, stamps


_BIG_FLAT_ROOT = tuple(f"r01/f{i}.txt" for i in range(1300))


def test_a_long_re_check_walk_keeps_its_aside_active(tmp_path, capsys, monkeypatch):
    """A re-check walk that runs past LEFTOVER_ACTIVE_SECONDS re-stamps its aside
    as it goes, so at the end of the walk a concurrent sweeper still reads the
    aside as a running sweeper's, never as abandoned."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=_BIG_FLAT_ROOT)
    seen, stamps = _slow_re_check(monkeypatch, parent)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)], payload
    assert seen["walk_seconds"] > review_scratch.LEFTOVER_ACTIVE_SECONDS, seen
    assert seen["active"], f"a {seen['walk_seconds']} s re-check left its aside looking abandoned"
    gaps = [later - earlier for earlier, later in zip([NOW, *stamps], stamps)]
    assert stamps and max(gaps) < review_scratch.LEFTOVER_ACTIVE_SECONDS, gaps


def test_a_failed_stamp_during_the_re_check_still_moves_a_live_root_back(
    tmp_path, capsys, monkeypatch
):
    """Every stamp during the re-check walk fails; the root found live is still
    moved back under its own name, nothing is deleted, and the failure is warned
    about once."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=_BIG_FLAT_ROOT)
    seen, stamps = _slow_re_check(monkeypatch, parent, fail_stamp=True)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert len(stamps) >= 2, stamps
    assert payload["swept"] == [] and (root / "r01" / "f0.txt").is_file(), payload
    assert _reasons(payload)[root.name] == "live after rename: forced live", payload
    assert err.count("cannot refresh the sweep aside's time") == 1, err


def _walk_with_ticking_clock(monkeypatch, root, call, step=10):
    """Judge ROOT directly with a touch that records the clock, the clock moving
    STEP seconds at each os.CALL ("stat" or "open"); return (verdict, touches, end)."""
    box = [0.0]
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: box[0])
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)  # the walk's own clock reads
    real = getattr(os, call)

    def ticking(*args, **kwargs):
        box[0] += step
        return real(*args, **kwargs)

    touches = []
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    monkeypatch.setattr(review_scratch.os, call, ticking)
    try:
        verdict = review_scratch.judge_liveness_fd(
            fd, str(root), NOW, 96 * HOUR, None, entry_cap=False,
            touch=lambda: touches.append(box[0]),
        )
    finally:
        monkeypatch.undo()
        os.close(fd)
    return verdict, touches, box[0]


def test_a_walk_into_many_empty_directories_still_touches(tmp_path, monkeypatch):
    """Entering a directory lists nothing when it is empty, so the descent itself
    runs the touch check: a walk that spends its time opening 600 empty
    directories still touches at least once every STAMP_EVERY_SECONDS."""
    root = tmp_path / "root"
    for i in range(600):
        (root / "r01" / f"d{i}").mkdir(mode=0o700, parents=True)
    _date_subdirs(root, NOW - 200 * HOUR)
    verdict, touches, end = _walk_with_ticking_clock(monkeypatch, root, "open")
    assert verdict == ("stale", ""), verdict
    assert end > review_scratch.LEFTOVER_ACTIVE_SECONDS, end
    gaps = [later - earlier for earlier, later in zip([0.0, *touches], [*touches, end])]
    assert max(gaps) <= review_scratch.STAMP_EVERY_SECONDS + 10, gaps


def test_the_walk_touches_once_per_interval_counted_from_the_last_touch(tmp_path, monkeypatch):
    """With an entry check every 256 s of clock, touch fires at the first check at
    least STAMP_EVERY_SECONDS after the previous touch (or the walk's start), and
    never between: the interval is a throttle, and each touch restarts it."""
    root = tmp_path / "root"
    (root / "r01").mkdir(mode=0o700, parents=True)
    for i in range(256 * 12):
        (root / "r01" / f"f{i}").write_text("x", encoding="utf-8")
    for path in root.rglob("*"):
        os.utime(path, (NOW - 200 * HOUR, NOW - 200 * HOUR))
    verdict, touches, _end = _walk_with_ticking_clock(monkeypatch, root, "stat", step=1)
    assert verdict == ("stale", ""), verdict
    every = review_scratch.STAMP_EVERY_SECONDS
    gaps = [later - earlier for earlier, later in zip([0.0, *touches], touches)]
    assert len(touches) >= 2, touches
    assert all(every <= gap < every + 256 for gap in gaps), gaps


@pytest.mark.parametrize("kind", ["root", "leftover"])
def test_only_the_re_check_after_the_rename_stamps_its_aside(tmp_path, capsys, clock, monkeypatch, kind):
    """The first walk of a root or of a dead sweeper's leftover gets no touch:
    nothing is ours to stamp until the rename. The re-check after it gets one."""
    parent = sweep_parent_dir(tmp_path)
    if kind == "root":
        target = make_session_root(parent, "0a1b2c3d", age_hours=200)
    else:
        target = _dead_leftover(monkeypatch, parent)
    real_judge = review_scratch.judge_liveness_fd
    touches = []

    def watched(fd, display, now, threshold_s, deadline, **kwargs):
        touches.append(kwargs.get("touch"))
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", watched)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(target)], payload
    assert len(touches) == 2 and touches[0] is None and callable(touches[1]), touches


def test_a_root_that_vanishes_before_its_open_is_skipped_as_vanished(tmp_path, capsys, clock, monkeypatch):
    """Another sweeper renames the root between this sweeper's stat and its open:
    the root is skipped as vanished, never kept without judging, and the record
    an earlier sweep kept for it is dropped."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _write_own_cache(parent, {root.name: _record_for(root, "walk-limit")})
    real_open = os.open
    moved = []

    def taken_first(path, *args, **kwargs):
        if path == root.name and kwargs.get("dir_fd") is not None and not moved:
            moved.append(True)
            os.rename(root, parent / "taken-by-another-sweeper")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "open", taken_first)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and moved, err
    assert _reasons(payload)[root.name] == "vanished", payload
    assert "without judging it" not in err, err
    assert root.name not in _own_cache(parent)


@pytest.mark.parametrize(
    "verdict",
    [("walk-limit", "deep"), ("mount-point", "mount point at X"), ("unreadable", "unreadable directory X"),
     ("no-evidence", "")],
)
def test_a_root_kept_at_the_re_check_is_read_from_its_record_next_time(
    tmp_path, capsys, clock, monkeypatch, verdict
):
    """A root kept at the re-check for a lasting reason is recorded on its times
    after the move back, so the next sweep keeps it from the record without
    walking it again."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def second_call_forced(fd, display, now, threshold_s, deadline, **kwargs):
        calls.append(display)
        if len(calls) == 2:
            return verdict
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", second_call_forced)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0 and root.is_dir(), err
    reason = _own_cache(parent)[root.name]["reason"]
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == f"{reason} (cached)", payload
    assert len(calls) == 2, calls


def test_a_root_swapped_before_the_aside_rename_is_moved_back(tmp_path, capsys, clock, monkeypatch):
    """The name now holds a recreated live root when the rename
    runs; that directory is renamed straight back, nothing is deleted."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real = review_scratch._rename_noreplace_at
    swapped = []

    def swap_then_rename(src, dst, dir_fd):
        if src == root.name and not swapped:
            swapped.append(dst)
            os.rename(root, parent / "moved-by-another-sweeper")
            root.mkdir(mode=0o700)
            (root / "live.txt").write_text("l", encoding="utf-8")
        return real(src, dst, dir_fd)

    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", swap_then_rename)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert swapped
    assert (root / "live.txt").is_file(), "the recreated root was left aside"
    assert not (parent / swapped[0]).exists()
    assert _reasons(payload)[root.name] == "changed before the rename"
    assert payload["failed"] == [] and "warning" not in err


def test_a_swapped_root_whose_name_is_retaken_is_left_aside_with_a_warning(
    tmp_path, capsys, clock, monkeypatch
):
    """If the name is taken again before the move back,
    nothing is replaced and the warning names where the directory was left."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real = review_scratch._rename_noreplace_at
    swapped = []

    def swap_and_retake(src, dst, dir_fd):
        if src == root.name and not swapped:
            swapped.append(dst)
            os.rename(root, parent / "moved-by-another-sweeper")
            root.mkdir(mode=0o700)
            done = real(src, dst, dir_fd)
            root.mkdir(mode=0o700)  # retaken before the move back
            return done
        return real(src, dst, dir_fd)

    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", swap_and_retake)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert (parent / swapped[0]).is_dir()
    assert (
        f"review-scratch: warning: changed before the rename; left as {_q(f'{parent}/{swapped[0]}')} "
        f"because {_q(root.name)} exists"
    ) in err, err


def test_a_root_that_vanishes_before_the_aside_rename_is_skipped_silently(
    tmp_path, capsys, clock, monkeypatch
):
    """Another sweeper took the root first; that is no stale keep."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real = review_scratch._rename_noreplace_at

    def taken_first(src, dst, dir_fd):
        if src == root.name:
            os.rename(root, parent / "taken-by-another-sweeper")
        return real(src, dst, dir_fd)

    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", taken_first)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[root.name] == "vanished"
    assert "although it is stale" not in err and payload["failed"] == []


@pytest.mark.parametrize("native", [True, False], ids=["no-replace-call", "fallback-rename"])
def test_an_aside_name_taken_after_its_check_is_never_replaced(
    tmp_path, capsys, clock, monkeypatch, native
):
    """An empty directory that takes the aside name between the
    check and the rename is not replaced; the root is kept as stale. Without a
    no-replace call, the check just before the fallback os.rename catches it."""
    if not native:
        monkeypatch.setattr(review_scratch, "_native_noreplace", lambda: None)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real = review_scratch._rename_noreplace_at
    squats = []

    def squat_first(src, dst, dir_fd):
        if src == root.name and not squats:
            squats.append(dst)
            (parent / dst).mkdir(mode=0o700)
            (parent / dst / "squatter.txt").write_text("s", encoding="utf-8")
            (parent / dst / "squatter.txt").unlink()  # empty again: os.rename would replace it
        return real(src, dst, dir_fd)

    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", squat_first)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert (root / review_scratch.SESSION_MARKER).is_file(), "the root was moved or deleted"
    assert (parent / squats[0]).is_dir() and list((parent / squats[0]).iterdir()) == []
    assert f"{_q(root)} although it is stale: sweep name in use: {squats[0]}" in err, err


def test_a_lane_begin_refuses_orphan_hours(tmp_path, capsys):
    """--orphan-hours means nothing to a lane begin, so it is refused."""
    root = make_root(tmp_path)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--lane", "x", "--orphan-hours", "96"
    )
    assert rc == review_scratch.USAGE, err
    assert out == ""
    assert "--orphan-hours applies only to a round-start begin (without --lane)" in err


def test_a_delete_racing_another_deleter_is_not_a_failure(tmp_path, monkeypatch):
    """In clear_dir_fd, a subdirectory removed by someone else
    before it is opened, or before its rmdir, is already gone, not a failure.
    Called directly: remove_pinned_tree's second pass would hide one failed pass."""
    target = tmp_path / "t"
    for sub in ("a", "b"):
        (target / sub).mkdir(mode=0o700, parents=True)
        (target / sub / "f.txt").write_text("x", encoding="utf-8")
    real_open_dir_at = review_scratch.open_dir_at
    real_rmdir = os.rmdir
    raced = []

    def vanishing_open_dir_at(dir_fd, name, *args, **kwargs):
        if name == "a" and "a" not in raced:
            raced.append("a")
            shutil.rmtree("a", dir_fd=dir_fd)
        return real_open_dir_at(dir_fd, name, *args, **kwargs)

    def double_rmdir(path, *args, **kwargs):
        if path == "b" and kwargs.get("dir_fd") is not None and "b" not in raced:
            raced.append("b")
            real_rmdir(path, *args, **kwargs)
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "open_dir_at", vanishing_open_dir_at)
    monkeypatch.setattr(review_scratch.os, "rmdir", double_rmdir)
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY)
    failures, warnings = [], []
    try:
        review_scratch.clear_dir_fd(fd, str(target), failures, warnings)
    finally:
        os.close(fd)
    assert sorted(raced) == ["a", "b"]
    assert failures == [], failures
    assert list(target.iterdir()) == []


def test_a_failed_move_back_is_a_failure_naming_where_it_was_left(tmp_path, capsys, clock, monkeypatch):
    """When moving the swapped-in directory back fails, the
    sweep exits 4 and the failure names the aside it was left under."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real = review_scratch._rename_noreplace_at
    calls = []

    def swap_then_fail_back(src, dst, dir_fd):
        calls.append((src, dst))
        if len(calls) == 1:
            os.rename(root, parent / "moved-by-another-sweeper")
            root.mkdir(mode=0o700)
            return real(src, dst, dir_fd)
        raise OSError(errno.EIO, "Input/output error", dst)

    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", swap_then_fail_back)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    assert len(calls) == 2 and calls[1] == (calls[0][1], root.name)
    assert payload["failed"][0]["error"].startswith(
        f"rename back failed, left as {parent}/{calls[0][1]}: "
    ), payload
    assert (parent / calls[0][1]).is_dir()


def test_a_sweep_stopped_after_a_failed_move_back_still_names_that_failure(tmp_path, capsys, clock, monkeypatch):
    """A sweep command that raises after a move back failed writes the failure
    as begin does, 'sweep failed PATH: ERROR', and the 'sweep stopped' line, so
    the aside the root was left under is not lost with the error."""
    parent = sweep_parent_dir(tmp_path)
    kept = make_session_root(parent, "0a0a0a0a", marker=False, files=("loose.txt",))  # judged first, kept as no-marker
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_rename = review_scratch._rename_noreplace_at
    real_sweep_one = review_scratch._sweep_one
    calls = []

    def swap_then_fail_back(src, dst, dir_fd):
        calls.append((src, dst))
        if len(calls) == 1:
            os.rename(root, parent / "moved-by-another-sweeper")
            root.mkdir(mode=0o700)
            return real_rename(src, dst, dir_fd)
        raise OSError(errno.EIO, "Input/output error", dst)

    def raise_after_it(parent_fd, pdisp, name, *args, **kwargs):
        outcome = real_sweep_one(parent_fd, pdisp, name, *args, **kwargs)
        if name == root.name:
            raise review_scratch.Refusal("boom")
        return outcome

    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", swap_then_fail_back)
    monkeypatch.setattr(review_scratch, "_sweep_one", raise_after_it)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 2, err
    assert payload == {}
    assert len(calls) == 2, calls
    kept_line = f"review-scratch: warning: sweep kept {_q(kept)} without judging it: "
    failed = f'review-scratch: warning: sweep failed {_q(root)}: "rename back failed, left as {parent}/{calls[0][1]}: '
    stopped = "review-scratch: warning: sweep stopped: boom\n"
    assert kept_line in err and failed in err and stopped in err, err
    # The ruled order: collected warnings, then each failed entry, then the stopped line.
    assert err.index(kept_line) < err.index(failed) < err.index(stopped), err
    sweep_lines = [line for line in err.splitlines() if line.startswith("review-scratch: warning: sweep ")]
    assert sweep_lines[-1] + "\n" == stopped, err
    assert (parent / calls[0][1]).is_dir()


_ENTRY_LIMIT_TRIGGER = "run the sweep command, which has no entry limit"


def _peer_review_trigger(form, **fill):
    """A phrase of the helper's output that peer-review.md quotes for the lead to
    match, checked to stand there in backticks, with each <name> placeholder
    filled from fill. A test asserts the result in the output it names, so the
    phrase drifting on either side reds."""
    peer_review = Path(__file__).resolve().parents[1] / "commands" / "peer-review.md"
    assert f"`{form}`" in peer_review.read_text(encoding="utf-8"), form
    for name, value in fill.items():
        form = form.replace(f"<{name}>", value)
    return form


# The entry-limit reasons a round-start begin prints; the begin test below checks
# that these are the ones the code prints.
_ENTRY_LIMIT_REASONS = {
    "first-walk": review_scratch.ENTRY_LIMIT_REASON,
    "cached": f"{review_scratch.ENTRY_LIMIT_REASON} (cached)",  # a later begin reusing the record
    "after-rename": f"{review_scratch.ENTRY_LIMIT_REASON} after rename",  # the re-check after the move aside
    "after-rename-cached": f"{review_scratch.ENTRY_LIMIT_REASON} after rename (cached)",
}


@pytest.mark.parametrize("reason", list(_ENTRY_LIMIT_REASONS.values()), ids=list(_ENTRY_LIMIT_REASONS))
def test_the_peer_review_entry_limit_trigger_quotes_the_warning_begin_prints(reason):
    """The cold-lane trigger quotes the entry-limit warning with a <reason> slot
    and names each reason form that fills it, so a reader can match every form
    of that keep, the after-rename re-check's included, from the first round
    start on."""
    path = "/p/pact-review-0a1b2c3d"
    warning = review_scratch.unjudged_warning(path, reason)
    assert _ENTRY_LIMIT_TRIGGER in warning, warning
    assert warning == _peer_review_trigger(_ENTRY_LIMIT_WARNING, path=path, reason=reason), warning
    assert reason.startswith(review_scratch.ENTRY_LIMIT_REASON), reason
    stem = reason.removesuffix(" (cached)")
    _peer_review_trigger(stem)
    if stem != reason:
        _peer_review_trigger(" (cached)")


_ENTRY_LIMIT_WARNING = (
    'review-scratch: warning: sweep kept "<path>" without judging it: <reason>; run the sweep command, '
    "which has no entry limit, to judge it"
)


def _peer_review_entry_limit_reason(line, root):
    """The reason in an entry-limit line the helper printed for root, checked
    against peer-review.md's "Dispatch: `begin` created its round" paragraph: the
    line is the quoted warning with that reason,
    the reason starts with entry-limit, and peer-review.md names the reason's
    stem and, for a cached one, ' (cached)' in backticks."""
    head = f"{review_scratch.UNJUDGED_PREFIX}{_q(root)}{review_scratch.UNJUDGED_MARK}"
    tail = f"; {review_scratch.ENTRY_LIMIT_TAIL}"
    assert line.startswith(head) and line.endswith(tail), line
    reason = line[len(head):-len(tail)]
    assert reason.startswith(review_scratch.ENTRY_LIMIT_REASON), reason
    assert line == _peer_review_trigger(_ENTRY_LIMIT_WARNING, path=str(root), reason=reason), line
    stem = reason.removesuffix(" (cached)")
    _peer_review_trigger(stem)
    if stem != reason:
        _peer_review_trigger(" (cached)")
    return reason


def test_every_entry_limit_reason_a_round_start_begin_prints_is_one_peer_review_names(
    tmp_path, capsys, clock, monkeypatch
):
    """Each entry-limit keep two round-start begins print, from a first walk and a
    re-check after the move aside and then from their records, is the warning
    peer-review.md quotes with a reason it names, and together they are the
    reasons of the trigger tests above: a renamed or added reason reds here even
    when the tests that assert the printed line are updated to match."""
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 4)  # past what big holds, short of moved
    parent = sweep_parent_dir(tmp_path)
    big = _big_root(parent)
    moved = make_session_root(parent, "0b1b2c3d", age_hours=200)
    real_recheck = review_scratch._SweepCandidate._recheck

    def refill_then_recheck(self):
        # Refill moved's aside past the entry limit with old entries, so the real
        # capped re-check walk stops there.
        if self.name == moved.name:
            for i in range(review_scratch.WALK_LIMIT + 1):
                entry = parent / self.new / f"refill{i}.txt"
                entry.write_text("x")
                os.utime(entry, (NOW - 200 * 3600, NOW - 200 * 3600))
        return real_recheck(self)

    monkeypatch.setattr(review_scratch._SweepCandidate, "_recheck", refill_then_recheck)
    seen = []
    for label in ("r01", "r02"):
        rc, _out, err = run(
            capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN, "--label", label,
            "--min-free-gb", "0",
        )
        assert rc == 0, err
        for root in (big, moved):
            [line] = [x for x in err.splitlines() if x.startswith(f"{review_scratch.UNJUDGED_PREFIX}{_q(root)}")]
            seen.append(_peer_review_entry_limit_reason(line, root))
    assert seen == [
        _ENTRY_LIMIT_REASONS["first-walk"], _ENTRY_LIMIT_REASONS["after-rename"],
        _ENTRY_LIMIT_REASONS["cached"], _ENTRY_LIMIT_REASONS["after-rename-cached"],
    ], seen
    assert big.is_dir() and moved.is_dir()


@pytest.mark.parametrize(
    ("form", "printed"),
    [
        (
            'review-scratch: warning: sweep stopped at its 20 s time budget; left for the next sweep: "<path>"',
            lambda path: _budget_line(path).removesuffix("\n"),
        ),
        (
            "review-scratch: warning: sweep skipped roots whose walk overran an earlier begin's time budget; "
            'left for the sweep command: "<path>"',
            lambda path: _overrun_line(path).removesuffix("\n"),
        ),
        (
            _ENTRY_LIMIT_WARNING,
            lambda path: review_scratch.unjudged_warning(path, review_scratch.ENTRY_LIMIT_REASON),
        ),
    ],
    ids=["budget", "overrun", "entry-limit"],
)
def test_peer_review_quotes_each_sweep_warning_that_sends_the_lead_to_the_sweep(form, printed):
    """peer-review.md quotes, verbatim, each warning after which the lead runs the
    sweep command: the line the helper prints (the budget and overrun lines as the
    begin tests assert them) is the quoted form with its path filled in."""
    path = "/p/pact-review-0a1b2c3d"
    assert printed(path) == _peer_review_trigger(form, path=path, reason=review_scratch.ENTRY_LIMIT_REASON)


def _wrap_up_trigger(form, **fill):
    """_peer_review_trigger for a phrase wrap-up.md quotes."""
    wrap_up = Path(__file__).resolve().parents[1] / "commands" / "wrap-up.md"
    assert f"`{form}`" in wrap_up.read_text(encoding="utf-8"), form
    for name, value in fill.items():
        form = form.replace(f"<{name}>", value)
    return form


_PARENT_REFUSAL = (
    'sweep parent must be owned by root or the current user and be sticky or not group/other-writable: "<path>"'
)


def test_the_parent_refusal_lines_are_the_ones_peer_review_and_wrap_up_quote(tmp_path, capsys, clock):
    """A group-writable, non-sticky sweep parent makes a round-start begin warn
    and the sweep command exit 2; each line is the one peer-review.md and
    wrap-up.md quote for the lead to report once with its remedy."""
    parent = sweep_parent_dir(tmp_path)
    parent.chmod(0o775)
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    warning = _peer_review_trigger(f"review-scratch: warning: sweep stopped: {_PARENT_REFUSAL}", path=str(parent))
    assert [x for x in err.splitlines() if "sweep parent must" in x] == [warning], err
    rc, _out, err = run(capsys, "sweep", "--session", OWN, "--parent", str(parent))
    assert rc == 2, err
    refused = _wrap_up_trigger(f"review-scratch: refused: {_PARENT_REFUSAL}", path=str(parent))
    assert [x for x in err.splitlines() if "sweep parent must" in x] == [refused], err


@pytest.mark.parametrize("cached", ["", " (cached)"], ids=["fresh", "cached"])
@pytest.mark.parametrize(
    "reason",
    [
        review_scratch.NO_MARKER_REASON,
        review_scratch.MARKER_MISMATCH_REASON,
        review_scratch.NO_EVIDENCE_REASON,
        review_scratch._no_evidence_reason(review_scratch.FUTURE_DETAIL),
        "walk-limit",
        "walk-limit after rename",
        f"cannot judge: unreadable directory {review_scratch.quoted('/p/pact-review-0a1b2c3d/r01')}",
        f"cannot judge: mount point at {review_scratch.quoted('/p/pact-review-0a1b2c3d/r01')}",
        f"cannot judge after rename: mount point at {review_scratch.quoted('/p/.pact-review-sweeping-0a1b2c3d-1-0badc0de/r01')}",
        f"cannot judge after rename: unreadable directory {review_scratch.quoted('/p/.pact-review-sweeping-0a1b2c3d-1-0badc0de/r01')}",
        f"cannot judge: {review_scratch.quoted('/p/pact-review-0a1b2c3d')}: [Errno 13] Permission denied: 'r01'",
    ],
)
def test_no_other_unjudged_keep_matches_the_entry_limit_trigger(reason, cached):
    """Only an entry-limit keep sends the cold lane to the sweep command. Each reason
    has the shape the sweep prints: paths quoted as quoted() quotes them, and the
    walk's own detail text ('mount point at', 'unreadable directory')."""
    warning = review_scratch.unjudged_warning("/p/pact-review-0a1b2c3d", reason + cached)
    assert warning.startswith(review_scratch.UNJUDGED_PREFIX), warning
    assert _ENTRY_LIMIT_TRIGGER not in warning, warning


def test_a_printed_orphan_age_stays_short_and_reparses_to_the_same_age():
    """An integral age prints as an int only below 1e15; a larger one prints as
    repr(float), so a summary line or suggested command never carries a
    hundreds-of-digits integer, and every printed age re-parses exactly."""
    assert review_scratch._hours_text(96.0) == "96"
    assert review_scratch._hours_text(36.5) == "36.5"
    for hours in (1e300, 1e15, 999999999999999.0):
        text = review_scratch._hours_text(hours)
        assert len(text) <= 24 and float(text) == hours, text
    assert review_scratch._hours_text(999999999999999.0) == "999999999999999"
    assert review_scratch._hours_text(1e15) == repr(1e15)


# ---------------------------------------------------------------------------
# Depth-limited walk, and a sweep that raises after removing roots.
# ---------------------------------------------------------------------------


def test_a_tree_deeper_than_the_depth_limit_is_kept_as_walk_limit_and_cached(
    tmp_path, capsys, clock, monkeypatch
):
    """A walk that would open a directory more than WALK_DEPTH_LIMIT
    levels below the root keeps it as walk-limit, a lasting reason; a shallower
    stale root is still swept. Both the sweep command and a round-start begin
    name it from the record."""
    monkeypatch.setattr(review_scratch, "WALK_DEPTH_LIMIT", 2)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    deep = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/d/d/d/f.txt",))
    shallow = make_session_root(parent, "0b1b2c3d", age_hours=200, files=("r01/d/f.txt",))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(shallow)]
    assert _reasons(payload)[deep.name] == "walk-limit"
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[deep.name] == "walk-limit (cached)"
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert f"{review_scratch.UNJUDGED_PREFIX}{_q(deep)} without judging it: walk-limit (cached)" in err, err
    assert deep.is_dir()


def test_the_depth_limit_is_128():
    """Deep enough for a real review tree, shallow enough that the
    walk's one descriptor per level stays far below the open-file limit. The
    release notes state the limit, so every depth they give is the constant:
    tuning it fails here until the notes say the new number."""
    assert review_scratch.WALK_DEPTH_LIMIT == 128
    stated = re.findall(r"(\d+) directories deep|deeper than (\d+) directories", _changelog_entry())
    depths = [int(a or b) for a, b in stated]
    assert depths, stated
    assert set(depths) == {review_scratch.WALK_DEPTH_LIMIT}, depths


# Descriptors above the child's baseline and WALK_DEPTH_LIMIT that the sweep may use:
# the walk itself measured 3; a delete holding two per level needs WALK_DEPTH_LIMIT more.
DEEP_DELETE_MARGIN = 32
_DEEP_DELETE_CHILD = r"""
import importlib.util, os, resource, sys
script, parent, now, margin, session = sys.argv[1:6]
spec = importlib.util.spec_from_file_location("review_scratch", script)
review_scratch = importlib.util.module_from_spec(spec)
sys.modules["review_scratch"] = review_scratch
spec.loader.exec_module(review_scratch)
review_scratch._now = lambda: int(now)
open_now = 0
for fd in range(4096):
    try:
        os.fstat(fd)
    except OSError:
        continue
    open_now += 1
soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
limit = open_now + review_scratch.WALK_DEPTH_LIMIT + int(margin)
if hard != resource.RLIM_INFINITY and hard < limit:
    sys.exit(97)
resource.setrlimit(resource.RLIMIT_NOFILE, (limit, hard))
sys.exit(review_scratch.main(["sweep", "--session", session, "--parent", parent]))
"""


def test_a_root_as_deep_as_the_walk_accepts_is_deleted_within_the_walks_descriptor_budget(tmp_path):
    """A dead root WALK_DEPTH_LIMIT directories deep, the deepest the walk accepts at
    one descriptor per level, is swept by a child whose open-file limit leaves only a
    small margin above that walk's cost: the delete holds one descriptor per level
    too, so no aside is left behind for lack of descriptors."""
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    chain = "r01/" + "d/" * (review_scratch.WALK_DEPTH_LIMIT - 1) + "f.txt"
    make_session_root(parent, "0a1b2c3d", age_hours=200, files=(chain,))
    result = subprocess.run(
        [CHILD_PYTHON, "-c", _DEEP_DELETE_CHILD, str(SCRIPT), str(parent), str(NOW),
         str(DEEP_DELETE_MARGIN), OWN],
        capture_output=True, text=True, timeout=120, check=False,
    )
    if result.returncode == 97:
        pytest.skip("the hard open-file limit is below the walk's own cost")
    assert result.returncode == 0, result.stderr
    assert sorted(os.listdir(parent)) == [own.name], result.stderr


@pytest.mark.parametrize(
    ("origin", "moved"),
    [("root", False), ("root", True), ("leftover", False)],
    ids=["same-aside", "renamed-by-another-sweeper", "adopted-leftover"],
)
def test_a_root_the_sweep_cannot_delete_is_reported_once_then_cached(
    tmp_path, capsys, monkeypatch, origin, moved
):
    """A dead root holding a file the sweep cannot delete
    fails once (exit 4); the aside it is left under is recorded in the sweeper's
    own cache, so the next sweep within the orphan age names it from the cache
    without renaming or deleting again, and exits 0. The record still
    holds when another sweeper has since renamed the aside (it matches on device
    and inode), and the line names the current aside and the root it came from.
    For a dead sweeper's leftover adopted into a new aside, the
    line names the session root its tag carries, never the older aside."""
    box = _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = parent / "pact-review-0a1b2c3d"
    if origin == "root":
        # No marker: the failed delete leaves the aside where it is, not renamed back.
        source = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))
    else:
        source = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-0badc0de"
        (source / "r01").mkdir(mode=0o700, parents=True)
        (source / "r01" / "f.txt").write_text("x", encoding="utf-8")
        _age(source / "r01" / "f.txt", 200)
    real_unlink = os.unlink

    def undeletable(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", "f.txt")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", undeletable)
    real_rename = review_scratch._rename_noreplace_at
    renames = []

    def recording_rename(src, dst, dir_fd):
        renames.append((src, dst))
        return real_rename(src, dst, dir_fd)

    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", recording_rename)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    assert len(renames) == 1 and renames[0][0] == source.name
    aside = parent / renames[0][1]
    error = "PermissionError: [Errno 13] Permission denied: 'f.txt'"
    assert payload["failed"] == [{"path": str(aside / "r01" / "f.txt"), "error": error}]
    assert aside.is_dir() and not root.exists() and not source.exists()

    if moved:  # another sweeper (now dead) took the aside under its own name
        moved_to = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-999999-deadbeef"
        os.rename(aside, moved_to)
        _age(moved_to, 200)
        aside = moved_to
    box[0] = NOW + 2 * HOUR  # past the aside's active window, inside the orphan age
    renames.clear()
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["failed"] == [] and payload["swept"] == []
    assert renames == [], "the cached aside was moved again"
    assert _reasons(payload)[aside.name] == f"cannot delete: {error} (cached)"
    assert (
        f"review-scratch: warning: sweep kept {_q(aside)} (the session root it came from: "
        f"{_q(root)}) although it "
        f"is stale: {_q(f'cannot delete: {error} (cached)')}; an earlier sweep could not delete it, "
        f"so remove {_q(aside)} by hand"
    ) in err
    assert " without judging it: " not in err
    assert (aside / "r01" / "f.txt").is_file()


@pytest.mark.parametrize("marker", [False, True], ids=["aside-stays", "renamed-back"])
@pytest.mark.parametrize("code", sorted(review_scratch.TRANSIENT_ERRNOS), ids=errno.errorcode.get)
def test_a_transient_error_in_the_delete_is_not_recorded_and_a_later_sweep_removes_the_root(
    tmp_path, capsys, monkeypatch, code, marker
):
    """A dead root whose delete fails only with a one-off errno (EMFILE and the rest of
    TRANSIENT_ERRNOS) fails once (exit 4), but no cannot-delete record is written,
    neither for the aside left in place nor for a root renamed back by its marker, and
    the warning says a later sweep judges it again rather than to remove it by hand,
    so the next sweep, without the error, deletes it. A lasting errno is still recorded
    (test_a_root_the_sweep_cannot_delete_is_reported_once_then_cached), and so is a
    delete that also failed for a lasting reason (the test below)."""
    box = _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    source = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=marker, files=("r01/f.txt",))
    real_unlink = os.unlink

    def transient(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise OSError(code, os.strerror(code), "f.txt")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", transient)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    [failed] = payload["failed"]
    # A root renamed back by its marker reports its failure under its own name again.
    left = Path(failed["path"]).parent.parent
    assert left.parent == parent and left.name.startswith(review_scratch.SWEEPING_PREFIX) != marker, payload
    assert left.is_dir() and sorted(os.listdir(parent)) == sorted([own.name, left.name]), payload
    assert (left == source) == marker
    cache = own / review_scratch.SWEEP_CACHE
    assert not cache.exists() or review_scratch.CANNOT_DELETE_REASON not in cache.read_text(encoding="utf-8")
    # The line names where the remainder is now: the restored root when it was renamed back.
    reason = f"cannot delete: {failed['error']}"
    warning = (
        f"review-scratch: warning: sweep kept {_q(left)} although it is stale: {_q(reason)}; "
        "not recorded, so a later sweep judges it again"
    )
    lines = err.splitlines()
    assert warning in lines, err
    if marker:
        [back] = [i for i, line in enumerate(lines) if " and renamed it back to " in line]
        assert back < lines.index(warning), err
    assert "by hand" not in err, err

    monkeypatch.setattr(review_scratch.os, "unlink", real_unlink)
    box[0] = NOW + 2 * HOUR  # past an aside's active window, inside the orphan age
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["failed"] == [] and "(cached)" not in err, (payload, err)
    assert not left.exists() and sorted(os.listdir(parent)) == [own.name], (payload, err)


def test_a_transient_delete_error_naming_a_quote_is_quoted_on_its_line(tmp_path, capsys, monkeypatch):
    """The reason on the line for a delete stopped only by a one-off error is quoted
    as a whole, like the cannot-delete line of a recorded root: a file name holding
    a double quote cannot end the reason early or forge what follows it."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    name = 'f" (cached).txt'
    make_session_root(parent, "0a1b2c3d", age_hours=200, files=(f"r01/{name}",))
    real_unlink = os.unlink

    def transient(path, *args, **kwargs):
        if path == name and kwargs.get("dir_fd") is not None:
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE), name)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", transient)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    [failed] = payload["failed"]
    reason = f"cannot delete: {failed['error']}"
    assert '"' in reason, reason  # the quote that quoting must escape
    [line] = [line for line in err.splitlines() if "although it is stale" in line]
    left = Path(failed["path"]).parent.parent
    assert line == (
        f"review-scratch: warning: sweep kept {_q(left)} although it is stale: {_q(reason)}; "
        "not recorded, so a later sweep judges it again"
    ), err
    assert f"stale: {reason};" not in err, err


def test_a_delete_that_also_fails_for_a_lasting_reason_is_still_recorded(tmp_path, capsys, monkeypatch):
    """One transient failure beside a lasting one does not spare the record: the
    aside is recorded as cannot-delete and the next sweep names it from the record."""
    box = _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt", "r01/g.txt"))
    real_unlink = os.unlink
    codes = {"f.txt": errno.EACCES, "g.txt": errno.EMFILE}

    def failing(path, *args, **kwargs):
        if path in codes and kwargs.get("dir_fd") is not None:
            raise OSError(codes[path], os.strerror(codes[path]), path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", failing)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    assert len(payload["failed"]) == 2, payload
    assert review_scratch.CANNOT_DELETE_REASON in (own / review_scratch.SWEEP_CACHE).read_text(encoding="utf-8")
    box[0] = NOW + 2 * HOUR
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert "(cached)" in err and payload["swept"] == [], (payload, err)


def _delete_listing_rig(monkeypatch, directory, after=None, hide=()):
    """Count the delete's passes and its listings of one directory (matched by device and
    inode); after each listing call after(count, fd), and leave the names in hide out of
    the first listing, as a readdir racing a rename can."""
    st = os.stat(directory)
    target = (st.st_dev, st.st_ino)
    state = {"deleting": False, "listings": 0, "clears": 0}
    real_scandir = os.scandir
    real_clear = review_scratch.clear_dir_fd

    def clear(*args, **kwargs):
        state["deleting"] = True
        state["clears"] += 1
        try:
            return real_clear(*args, **kwargs)
        finally:
            state["deleting"] = False

    class Listing:
        def __init__(self, fd):
            self.fd = fd
            self.inner = real_scandir(fd)
            state["listings"] += 1
            self.count = state["listings"]

        def __enter__(self):
            self.inner.__enter__()
            return self

        def __exit__(self, *exc):
            result = self.inner.__exit__(*exc)
            if after is not None:
                after(self.count, self.fd)
            return result

        def __iter__(self):
            return (entry for entry in self.inner if self.count > 1 or entry.name not in hide)

    def scandir(path=".", *rest):
        if state["deleting"] and isinstance(path, int):
            fst = os.fstat(path)
            if (fst.st_dev, fst.st_ino) == target:
                return Listing(path)
        return real_scandir(path, *rest)

    monkeypatch.setattr(review_scratch.os, "scandir", scandir)
    monkeypatch.setattr(review_scratch, "clear_dir_fd", clear)
    return state


def _recorded(own):
    cache = own / review_scratch.SWEEP_CACHE
    return cache.exists() and review_scratch.CANNOT_DELETE_REASON in cache.read_text(encoding="utf-8")


@pytest.mark.parametrize("every", [False, True], ids=["made-once", "made-after-every-listing"])
def test_an_entry_made_after_a_listing_is_removed_by_the_next_unless_made_after_all_four(
    tmp_path, capsys, monkeypatch, every
):
    """The delete lists a directory again when removing it finds it not empty, and the
    whole delete is tried twice: an entry made in a directory below the root after its
    first listing is removed by the re-list within the first try and the root is
    deleted, while one made again after each of that directory's four listings keeps
    the root, recorded as one the sweep could not delete."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    source = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))

    def late(count, fd):
        if every or count == 1:
            os.close(os.open("late.txt", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=fd))

    state = _delete_listing_rig(monkeypatch, source / "r01", after=late)
    rc, payload, err = _sweep(capsys, parent)
    if not every:
        assert (rc, state["listings"], state["clears"]) == (0, 2, 2), err
        assert payload["swept"] == [str(source)] and not _recorded(own), (payload, err)
        assert sorted(os.listdir(parent)) == [own.name]
        return
    assert (rc, state["listings"], state["clears"]) == (review_scratch.DELETE_FAILED, 4, 2), err
    [failed] = payload["failed"]
    stuck = Path(failed["path"])
    assert stuck.name == "r01" and stuck.parent.name.startswith(review_scratch.SWEEPING_PREFIX), payload
    assert failed["error"] == f"OSError: [Errno {errno.ENOTEMPTY}] {os.strerror(errno.ENOTEMPTY)}: 'r01'"
    assert sorted(os.listdir(stuck)) == ["late.txt"] and _recorded(own), (payload, err)


@pytest.mark.parametrize("made_after", [1, 2], ids=["first-listing", "last-listing"])
def test_an_entry_made_in_the_top_level_keeps_the_root_only_after_its_last_listing(
    tmp_path, capsys, monkeypatch, made_after
):
    """The top level of the moved-aside root is listed twice in the first try (once
    keeping the marker, then for the marker) and is not listed again once its own removal
    fails: an entry made there after the first listing is removed by the second and the
    root is deleted, while one entry made after the second keeps the root, recorded as one
    the sweep could not delete."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    source = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))

    def late(count, fd):
        if count == made_after:
            os.close(os.open("late.txt", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=fd))

    state = _delete_listing_rig(monkeypatch, source, after=late)
    rc, payload, err = _sweep(capsys, parent)
    if made_after == 1:
        assert (rc, state["listings"], state["clears"]) == (0, 2, 2), err
        assert payload["swept"] == [str(source)] and not _recorded(own), (payload, err)
        assert sorted(os.listdir(parent)) == [own.name]
        return
    assert (rc, state["listings"], state["clears"]) == (review_scratch.DELETE_FAILED, 2, 2), err
    [failed] = payload["failed"]
    aside = Path(failed["path"])
    assert aside.parent == parent and aside.name.startswith(review_scratch.SWEEPING_PREFIX), payload
    assert failed["error"] == (
        f"OSError: [Errno {errno.ENOTEMPTY}] {os.strerror(errno.ENOTEMPTY)}: {aside.name!r}"
    )
    assert sorted(os.listdir(aside)) == ["late.txt"] and _recorded(own), (payload, err)


@pytest.mark.parametrize("refusal", ["EISDIR", "EPERM"])
def test_a_file_replaced_by_a_directory_before_its_unlink_is_deleted_as_a_directory(
    tmp_path, capsys, monkeypatch, refusal
):
    """The delete unlinks each non-directory as its listing returns it; when that
    unlink finds a directory there (EISDIR, or EPERM where unlink refuses a
    directory), one was swapped in after the listing read the entry, and the delete
    enters and removes it like any other, so the root is deleted, nothing recorded."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    source = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))
    state = _delete_listing_rig(monkeypatch, source / "r01")
    real_unlink = os.unlink
    swapped = []

    def swap_then_unlink(path, *args, **kwargs):
        fd = kwargs.get("dir_fd")
        if path == "f.txt" and fd is not None and not swapped:
            swapped.append(path)
            real_unlink("f.txt", dir_fd=fd)
            os.mkdir("f.txt", 0o700, dir_fd=fd)
            inner = os.open("f.txt", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
            os.close(os.open("g.txt", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=inner))
            os.close(inner)
            if refusal == "EPERM":
                raise PermissionError(errno.EPERM, os.strerror(errno.EPERM), path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", swap_then_unlink)
    rc, payload, err = _sweep(capsys, parent)
    assert swapped and (rc, state["clears"]) == (0, 2), err
    assert payload["swept"] == [str(source)] and payload["failed"] == [] and not _recorded(own), (payload, err)
    assert sorted(os.listdir(parent)) == [own.name]


def test_a_not_empty_removal_reported_as_eexist_is_listed_again(tmp_path, capsys, monkeypatch):
    """A filesystem may report a non-empty directory's removal as EEXIST rather than
    ENOTEMPTY; the delete lists that directory again either way, so an entry made
    after its first listing is removed within the first try."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    source = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))

    def late(count, fd):
        if count == 1:
            os.close(os.open("late.txt", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=fd))

    state = _delete_listing_rig(monkeypatch, source / "r01", after=late)
    real_rmdir = os.rmdir

    def eexist(path, *args, **kwargs):
        try:
            return real_rmdir(path, *args, **kwargs)
        except OSError as exc:
            if exc.errno == errno.ENOTEMPTY:
                raise OSError(errno.EEXIST, os.strerror(errno.EEXIST), path) from None
            raise

    monkeypatch.setattr(review_scratch.os, "rmdir", eexist)
    rc, payload, err = _sweep(capsys, parent)
    assert (rc, state["listings"], state["clears"]) == (0, 2, 2), err
    assert payload["swept"] == [str(source)] and not _recorded(own), (payload, err)


def _open_descriptors():
    return set(os.listdir("/dev/fd"))


def test_a_memory_error_deep_in_the_delete_leaves_no_descriptor_open(tmp_path, capsys, monkeypatch):
    """A MemoryError three levels down ends the delete with directories still open on
    its stack; the delete closes every one of them before it returns, so the sweep
    leaves no descriptor behind."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/a/b/f.txt",))
    real_unlink = os.unlink

    def short_of_memory(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise MemoryError
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", short_of_memory)
    before = _open_descriptors()
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED and payload["failed"], (payload, err)
    assert _open_descriptors() == before


@pytest.mark.parametrize("lasting", [False, True], ids=["transient", "lasting"])
def test_an_aside_that_cannot_be_stated_after_its_failed_delete_is_not_recorded(
    tmp_path, capsys, monkeypatch, lasting
):
    """When the aside cannot be stat'd once its delete has failed, nothing is recorded
    and nothing is renamed back, and a delete stopped only by a transient error
    still warns that a later sweep judges it again."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    make_session_root(parent, "0a1b2c3d", age_hours=200, marker=True, files=("r01/f.txt",))
    code = errno.EACCES if lasting else errno.EMFILE
    real_unlink, real_stat, deleted = os.unlink, os.stat, []

    def failing(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise OSError(code, os.strerror(code), path)
        return real_unlink(path, *args, **kwargs)

    def delete_then_mark(*args, **kwargs):
        failures = REAL_REMOVE_PINNED_TREE(*args, **kwargs)
        deleted.append(failures)
        return failures

    def unstatable(path, *args, **kwargs):
        if deleted and kwargs.get("dir_fd") is not None and str(path).startswith(review_scratch.SWEEPING_PREFIX):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", failing)
    monkeypatch.setattr(review_scratch, "remove_pinned_tree", delete_then_mark)
    monkeypatch.setattr(review_scratch.os, "stat", unstatable)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    [left] = [name for name in os.listdir(parent) if name != own.name]
    assert left.startswith(review_scratch.SWEEPING_PREFIX), "renamed back without a stat"
    assert not _recorded(own) and " and renamed it back to " not in err, err
    error = f"OSError: [Errno {code}] {os.strerror(code)}: 'f.txt'"
    warning = (
        f"review-scratch: warning: sweep kept {_q(parent / left)} although it is stale: "
        f"{_q(f'cannot delete: {error}')}; not recorded, so a later sweep judges it again"
    )
    assert (warning in err.splitlines()) != lasting, err


@pytest.mark.parametrize("case", ["on-entry", "first-pass", "after-a-failed-pass"])
def test_a_delete_whose_aside_cannot_be_checked_stops_as_a_failed_delete(tmp_path, capsys, monkeypatch, case):
    """A deleting sweeper whose check of the aside's name fails (not as gone) stops
    there as a failed delete, whether at its first check or a later one: exit 4,
    failed= names the check's error after the failures of the pass that led to
    it, the rest of the aside is kept, and no 'stopped deleting' warning claims
    the name moved."""
    earlier = case == "after-a-failed-pass"
    _clock_box(monkeypatch)
    monkeypatch.setattr(review_scratch, "TOUCH_EVERY_ENTRIES", 10)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    files = ("r01/a.txt",) if earlier else tuple(f"r01/f{i:02}.txt" for i in range(25))
    make_session_root(parent, "0a1b2c3d", age_hours=200, files=files)
    real_unlink, real_stat, unlinked = os.unlink, os.stat, []

    def deleting(*args, **kwargs):
        if case == "on-entry":
            unlinked.append(None)  # every check of this delete fails, its first one included
        return REAL_REMOVE_PINNED_TREE(*args, **kwargs)

    def unlink(path, *args, **kwargs):
        if kwargs.get("dir_fd") is not None:
            unlinked.append(path)
            if earlier and path == "a.txt":
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
        return real_unlink(path, *args, **kwargs)

    def stat(path, *args, **kwargs):
        if unlinked and kwargs.get("dir_fd") is not None and str(path).startswith(review_scratch.SWEEPING_PREFIX):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", deleting)
    monkeypatch.setattr(review_scratch.os, "unlink", unlink)
    monkeypatch.setattr(review_scratch.os, "stat", stat)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    [left] = [name for name in os.listdir(parent) if name != own.name]
    aside = parent / left
    assert left.startswith(review_scratch.SWEEPING_PREFIX) and (aside / review_scratch.SESSION_MARKER).is_file()
    checked = f"PermissionError: [Errno 13] {os.strerror(errno.EACCES)}: {left!r}"
    expected = [{"path": str(aside), "error": checked}]
    if earlier:
        expected.insert(0, {"path": str(aside / "r01" / "a.txt"), "error": f"PermissionError: [Errno 13] {os.strerror(errno.EACCES)}: 'a.txt'"})
    assert payload["failed"] == expected, payload
    assert payload["swept"] == [] and "stopped deleting" not in err, err
    if not earlier:
        left_in_r01 = 25 if case == "on-entry" else 17
        assert len(os.listdir(aside / "r01")) == left_in_r01, sorted(os.listdir(aside / "r01"))


def test_a_delete_stopped_by_a_failed_check_records_the_root_it_kept(tmp_path, capsys, monkeypatch):
    """A delete that one failed check of its aside stops is a failed delete like any
    other: with the sweeper's own root present, the sweep records it as one it
    cannot delete, so a later sweep keeps it from the record instead of failing on
    it again."""
    _clock_box(monkeypatch)
    monkeypatch.setattr(review_scratch, "TOUCH_EVERY_ENTRIES", 10)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    make_session_root(parent, "0a1b2c3d", age_hours=200, files=tuple(f"r01/f{i:02}.txt" for i in range(25)))
    real_unlink, real_stat, unlinked, failed = os.unlink, os.stat, [], []

    def unlink(path, *args, **kwargs):
        if kwargs.get("dir_fd") is not None:
            unlinked.append(path)
        return real_unlink(path, *args, **kwargs)

    def stat_once(path, *args, **kwargs):
        if unlinked and not failed and str(path).startswith(review_scratch.SWEEPING_PREFIX):
            failed.append(path)
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", unlink)
    monkeypatch.setattr(review_scratch.os, "stat", stat_once)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED and failed, err
    assert _recorded(own), err
    [error] = [item["error"] for item in payload["failed"]]
    assert error.startswith("PermissionError: [Errno 13]"), payload
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["failed"] == [], err
    assert _reasons(payload)["pact-review-0a1b2c3d"] == f"cannot delete: {error} (cached)", payload



@pytest.mark.parametrize("where", ["top-level", "in-a-round"])
def test_a_mount_inside_a_root_the_sweep_deletes_is_a_failed_entry_that_keeps_the_marker(
    tmp_path, capsys, monkeypatch, where
):
    """A directory on another device inside a stale root (here a patched st_dev,
    seen only by the delete) is an entry the sweep's delete does not remove: it is
    named in failed= as 'mount point', exit 4, the session marker stays, and the
    remainder is renamed back to its root as after any failed delete, with no
    'skipped ...: mount point' warning. With the sweeper's own root present, the
    sweep records the root as one it cannot delete, naming the mount as the stuck
    entry, and the next sweep keeps it from that record."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    mnt = "mnt" if where == "top-level" else "r01/mnt"
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt", f"{mnt}/x.txt"))
    real_open_dir_at, real_fstat = review_scratch.open_dir_at, os.fstat
    deleting, foreign_fds, seen = [], set(), []

    def deleting_remove(*args, **kwargs):
        deleting.append(None)
        return REAL_REMOVE_PINNED_TREE(*args, **kwargs)

    def tracking_open(parent_fd, name, expected=None, check=None):
        fd = real_open_dir_at(parent_fd, name, expected, check)
        if deleting and name == "mnt":
            foreign_fds.add(fd)
        return fd

    def fake_fstat(fd):
        result = real_fstat(fd)
        if fd in foreign_fds:
            foreign_fds.discard(fd)  # its number is reused once closed
            seen.append(fd)
            values = list(result)
            values[2] = result.st_dev + 12345  # st_dev
            return os.stat_result(values)
        return result

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", deleting_remove)
    monkeypatch.setattr(review_scratch, "open_dir_at", tracking_open)
    monkeypatch.setattr(review_scratch.os, "fstat", fake_fstat)
    rc, payload, err = _sweep(capsys, parent)
    assert seen, "the delete never opened the mount"
    assert rc == review_scratch.DELETE_FAILED, err
    assert [(os.path.relpath(item["path"], parent), item["error"]) for item in payload["failed"]] == [
        (os.path.join(root.name, mnt), review_scratch.MOUNT_POINT)
    ], payload
    assert "mount point" not in err.replace('"mount point"', ""), err
    assert (root / review_scratch.SESSION_MARKER).read_text(encoding="utf-8") == "0a1b2c3d\n"
    assert (root / mnt / "x.txt").is_file()
    assert sorted(name for name in os.listdir(parent) if name.startswith(review_scratch.SWEEPING_PREFIX)) == []
    cache = json.loads((own / review_scratch.SWEEP_CACHE).read_text(encoding="utf-8"))
    records = []
    stack = [cache]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if "reason" in item:
                records.append(item)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    mnt_st = os.lstat(root / mnt)
    assert [(r["reason"], r.get("entry")) for r in records] == [(
        f"{review_scratch.CANNOT_DELETE_REASON}: {review_scratch.MOUNT_POINT}",
        {"path": mnt, "dev": mnt_st.st_dev, "ino": mnt_st.st_ino},
    )], records
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["failed"] == [], err
    assert _reasons(payload)[root.name] == (
        f"{review_scratch.CANNOT_DELETE_REASON}: {review_scratch.MOUNT_POINT} (cached)"
    ), payload


@pytest.mark.parametrize("rename", ["native-no-replace", "native-exists", "check-then-rename"])
def test_a_re_check_that_finds_its_aside_taken_back_skips_it_as_renamed_away(tmp_path, capsys, monkeypatch, rename):
    """A sweeper stopped in its re-check after the rename, whose aside a begin has
    since renamed back to its root, finds the aside's name free and the root
    holding the directory it pinned when it tries to rename it back: it skips the
    root as renamed away with the 'sweep stopped deleting' warning, exit 0, rather
    than failing the rename back."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt",))
    real_judge, asides = review_scratch.judge_liveness_fd, []

    def judge(fd, display, *args, **kwargs):
        if os.path.basename(str(display)).startswith(review_scratch.SWEEPING_PREFIX) and not asides:
            asides.append(str(display))
            os.rename(display, root)  # its session's begin takes it back
            (root / "r02").mkdir(mode=0o700)  # and writes a round, so the re-check finds it live
            os.utime(root / "r02", (NOW, NOW))
        return real_judge(fd, display, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    if rename == "native-exists":
        real_rename = review_scratch._rename_noreplace_at

        def exists(src, dst, dir_fd):
            if not src.startswith(review_scratch.SWEEPING_PREFIX):
                return real_rename(src, dst, dir_fd)  # the move aside itself
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst)

        monkeypatch.setattr(review_scratch, "_rename_noreplace_at", exists)
    elif rename == "check-then-rename":
        real_rename = review_scratch._rename_noreplace_at
        monkeypatch.setattr(
            review_scratch, "_rename_noreplace_at",
            lambda src, dst, dir_fd: False if src.startswith(review_scratch.SWEEPING_PREFIX) else real_rename(src, dst, dir_fd),
        )
    # Spies: which rename-back branch ran, that it reached renamed_away, and that no delete ran.
    tried, name_taken, reached, deletes, inside = [], [], [], [], []
    installed = review_scratch._rename_noreplace_at

    def spy_rename(src, dst, dir_fd):
        if not src.startswith(review_scratch.SWEEPING_PREFIX):
            return installed(src, dst, dir_fd)
        try:
            done = installed(src, dst, dir_fd)
        except OSError as exc:
            tried.append(type(exc).__name__)
            raise
        tried.append(done)
        return done

    real_taken = review_scratch._name_taken_at

    def spy_taken(parent_fd, name):
        taken = real_taken(parent_fd, name)
        name_taken.append(taken)
        return taken

    real_rename_back = review_scratch._SweepCandidate.rename_back
    real_renamed_away = review_scratch._SweepCandidate.renamed_away

    def spy_rename_back(self, why):
        inside.append(None)
        try:
            return real_rename_back(self, why)
        finally:
            inside.pop()

    def spy_renamed_away(self):
        reached.append("rename_back" if inside else "elsewhere")
        return real_renamed_away(self)

    def spy_delete(self):
        deletes.append(self.display)
        return real_delete(self)

    real_delete = review_scratch._SweepCandidate._delete
    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", spy_rename)
    monkeypatch.setattr(review_scratch, "_name_taken_at", spy_taken)
    monkeypatch.setattr(review_scratch._SweepCandidate, "rename_back", spy_rename_back)
    monkeypatch.setattr(review_scratch._SweepCandidate, "renamed_away", spy_renamed_away)
    monkeypatch.setattr(review_scratch._SweepCandidate, "_delete", spy_delete)
    rc, payload, err = _sweep(capsys, parent)
    assert asides, "the re-check never ran on an aside"
    assert tried == [{"native-no-replace": "FileNotFoundError", "native-exists": "FileExistsError",
                      "check-then-rename": False}[rename]], tried
    assert name_taken == ([True] if rename == "check-then-rename" else []), name_taken
    assert reached == ["rename_back"], reached
    assert deletes == [], deletes
    assert "live after rename" not in err, err
    assert rc == 0 and payload["failed"] == [], err
    assert _reasons(payload)[root.name] == review_scratch.ASIDE_MOVED, payload
    assert (
        f"review-scratch: warning: sweep stopped deleting {_q(asides[0])}: its name no longer holds the "
        "directory it judged idle, so what that directory still holds is kept where it now is"
    ) in err.splitlines(), err
    assert "rename back failed" not in err and " because " not in err, err
    assert sorted(os.listdir(root)) == [review_scratch.SESSION_MARKER, "r01", "r02"]


def test_a_mount_made_between_the_passes_fails_the_delete_and_keeps_the_marker(tmp_path, capsys, monkeypatch):
    """A directory on another device that appears at the aside's top level after the
    first pass is a 'mount point' failure of the second pass: the marker, which the
    delete removes last and only when nothing failed, stays, the sweep exits 4 and
    renames the aside back to its root, with no 'skipped ...: mount point' warning.
    The device is a patched st_dev."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt",))
    real_clear, real_open_dir_at, real_fstat = review_scratch.clear_dir_fd, review_scratch.open_dir_at, os.fstat
    passes, foreign_fds, seen = [], set(), []

    def clear(fd, display_path, *args, **kwargs):
        passes.append(display_path)
        real_clear(fd, display_path, *args, **kwargs)
        if len(passes) == 1:
            os.mkdir(os.path.join(display_path, "mnt"), 0o700)  # mounted after the first pass listed the top level

    def tracking_open(parent_fd, child, expected=None, check=None):
        child_fd = real_open_dir_at(parent_fd, child, expected, check)
        if child == "mnt":
            foreign_fds.add(child_fd)
        return child_fd

    def fake_fstat(target):
        result = real_fstat(target)
        if target in foreign_fds:
            foreign_fds.discard(target)  # its number is reused once closed
            seen.append(len(passes))  # the pass that met it
            values = list(result)
            values[2] = result.st_dev + 12345  # st_dev
            return os.stat_result(values)
        return result

    monkeypatch.setattr(review_scratch, "clear_dir_fd", clear)
    monkeypatch.setattr(review_scratch, "open_dir_at", tracking_open)
    monkeypatch.setattr(review_scratch.os, "fstat", fake_fstat)
    rc, payload, err = _sweep(capsys, parent)
    assert seen[:1] == [2], ("the second pass did not meet the mount first", passes, seen)
    assert rc == review_scratch.DELETE_FAILED, err
    assert [(os.path.relpath(item["path"], parent), item["error"]) for item in payload["failed"]] == [
        (os.path.join(root.name, "mnt"), review_scratch.MOUNT_POINT)
    ], payload
    assert "mount point" not in err.replace('"mount point"', ""), err
    assert (root / review_scratch.SESSION_MARKER).read_text(encoding="utf-8") == "0a1b2c3d\n"
    assert (root / "mnt").is_dir()
    assert [name for name in os.listdir(parent) if name.startswith(review_scratch.SWEEPING_PREFIX)] == []


def test_a_marker_the_delete_cannot_remove_fails_the_delete_at_the_marker(tmp_path, capsys, monkeypatch):
    """The delete removes the session marker last; when that unlink fails with an
    error other than 'not found' (here EACCES, at both tries), the sweep exits 4
    with the failure at the marker's path, renames the aside back to its root, and
    records the marker, by its device and inode, as the entry it could not remove."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt",))
    real_unlink, refused = os.unlink, []

    def unlink(path, *args, **kwargs):
        if path == review_scratch.SESSION_MARKER and kwargs.get("dir_fd") is not None:
            refused.append(path)
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", unlink)
    rc, payload, err = _sweep(capsys, parent)
    assert refused, "the delete never reached the marker"
    assert rc == review_scratch.DELETE_FAILED, err
    assert [(os.path.relpath(item["path"], parent), item["error"].split(":")[0]) for item in payload["failed"]] == [
        (os.path.join(root.name, review_scratch.SESSION_MARKER), "PermissionError")
    ], payload
    marker = os.lstat(root / review_scratch.SESSION_MARKER)
    record = _own_cache(parent)[root.name]
    assert record["entry"] == {"path": review_scratch.SESSION_MARKER, "dev": marker.st_dev, "ino": marker.st_ino}, record
    assert sorted(os.listdir(root)) == [review_scratch.SESSION_MARKER]


def _at_the_vanished_name_decision(monkeypatch, fstat):
    """From when remove_pinned_tree's stat of its aside's name finds it gone until
    that call returns, answer each os.fstat of the fd it was given with
    fstat(real_fstat, fd), which may raise; returns the list of those calls.
    Install after any other os.stat patch."""
    real_remove, real_stat, real_fstat = review_scratch.remove_pinned_tree, review_scratch.os.stat, os.fstat
    pinned, calls = {}, []

    def remove(parent_fd, name, fd, *args, **kwargs):
        pinned.clear()
        pinned.update(fd=fd, name=name, parent_fd=parent_fd, gone=False)
        try:
            return real_remove(parent_fd, name, fd, *args, **kwargs)
        finally:
            pinned.clear()  # its fd is closed, and its number may be reused

    def stat(path, *args, **kwargs):
        try:
            return real_stat(path, *args, **kwargs)
        except FileNotFoundError:
            if pinned and path == pinned["name"] and kwargs.get("dir_fd") == pinned["parent_fd"]:
                pinned["gone"] = True
            raise

    def fstat_at_the_decision(target):
        if pinned.get("gone") and target == pinned["fd"]:
            calls.append(target)
            return fstat(real_fstat, target)
        return real_fstat(target)

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", remove)
    monkeypatch.setattr(review_scratch.os, "stat", stat)
    monkeypatch.setattr(review_scratch.os, "fstat", fstat_at_the_decision)
    return calls


def _no_links(real_fstat, fd):
    values = list(real_fstat(fd))
    values[3] = 0  # st_nlink
    return os.stat_result(values)


def _removed_open_directory_links(tmp_path):
    """The link count this filesystem gives an open directory once it is removed."""
    probe = tmp_path / "nlink-probe"
    probe.mkdir()
    fd = os.open(probe, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.rmdir(probe)
        return os.fstat(fd).st_nlink
    finally:
        os.close(fd)


@pytest.mark.parametrize("after", [
    "taken-back", "moved-by-hand", "moved-by-hand-beside-a-fresh-root",
    "removed-by-another-sweeper", "removed-and-a-fresh-root-at-its-inode", "removed-on-this-filesystem",
])
def test_an_aside_gone_once_its_marker_went_is_renamed_away_only_while_its_directory_exists(
    tmp_path, capsys, monkeypatch, after
):
    """A sweeper stopped between its last check and its unlink of the session marker
    unlinks that marker and then finds the aside's name free. While the directory it
    was deleting still exists under another name (its session's begin renamed it
    back and wrote a round, or after that someone moved the root by hand, a fresh
    root made at the root name or not), it reports the root 'renamed away during
    the delete' with the 'sweep stopped deleting' warning, not swept, and no
    'earlier rounds are lost' warning; the directory keeps the round. Once another
    sweeper has removed the emptied aside, the root is swept, even when a fresh
    root at the root name reports the removed directory's device and inode (as a
    filesystem that reuses a freed inode at once would): the sweep decides while it
    still holds that directory open, and warns, as for any root deleted beside a
    fresh one, that its earlier rounds are lost. The reuse is a patched stat of the
    root name. Those two removed arms read the removed directory as having no link
    at that decision, whatever this filesystem reports; one more arm leaves that to
    the filesystem, and runs only where a removed open directory reads 0 links."""
    if after == "removed-on-this-filesystem":
        links = _removed_open_directory_links(tmp_path)
        if links != 0:
            pytest.skip(
                f"a removed open directory keeps {links} link(s) on this filesystem, "
                "so a sweep here reports a removed aside as renamed away"
            )
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt",))
    moved = parent / f"{root.name}-moved"
    real_unlink, real_stat, hooked, reused = os.unlink, os.stat, [], []

    def unlink(path, *args, **kwargs):
        dir_fd = kwargs.get("dir_fd")
        asides = [name for name in os.listdir(parent) if name.startswith(review_scratch.SWEEPING_PREFIX)]
        marker = path == review_scratch.SESSION_MARKER and dir_fd is not None and asides and not hooked
        if marker and not after.startswith("removed"):
            hooked.append(str(parent / asides[0]))
            os.rename(parent / asides[0], root)  # the begin's rename back, after the sweeper's last check
            (root / "r02").mkdir(mode=0o700)
            if after != "taken-back":
                os.rename(root, moved)  # then moved away by hand
                if after == "moved-by-hand-beside-a-fresh-root":
                    root.mkdir(mode=0o700)
        real_unlink(path, *args, **kwargs)
        if marker and after.startswith("removed"):
            hooked.append(str(parent / asides[0]))
            gone = real_stat(parent / asides[0])
            os.rmdir(parent / asides[0])  # the emptied aside, removed by another sweeper
            if after == "removed-and-a-fresh-root-at-its-inode":
                root.mkdir(mode=0o700)
                reused.append((gone.st_dev, gone.st_ino))

    def stat_reusing(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if reused and os.path.basename(os.fspath(path)) == root.name:
            values = list(result)
            values[2], values[1] = reused[0]  # st_dev, st_ino of the removed aside
            return os.stat_result(values)
        return result

    monkeypatch.setattr(review_scratch.os, "unlink", unlink)
    monkeypatch.setattr(review_scratch.os, "stat", stat_reusing)
    faked = after.startswith("removed") and after != "removed-on-this-filesystem"
    decided = _at_the_vanished_name_decision(monkeypatch, _no_links if faked else lambda real, fd: real(fd))
    rc, payload, err = _sweep(capsys, parent)
    assert hooked, "the delete never reached the marker"
    assert len(decided) == 1, ("the delete never decided at the vanished name", decided)
    assert rc == 0 and payload["failed"] == [], err
    # Only a removed root beside a fresh one lost its rounds.
    assert ("earlier rounds are lost" in err) is (after == "removed-and-a-fresh-root-at-its-inode"), err
    if not after.startswith("removed"):
        assert _reasons(payload)[root.name] == review_scratch.ASIDE_MOVED, payload
        assert payload["swept"] == [], payload
        assert (
            f"review-scratch: warning: sweep stopped deleting {_q(hooked[0])}: its name no longer holds the "
            "directory it judged idle, so what that directory still holds is kept where it now is"
        ) in err.splitlines(), err
        kept = root if after == "taken-back" else moved
        assert sorted(os.listdir(kept)) == ["r02"]  # the marker went with the sweeper's unlink
    else:
        fresh = after == "removed-and-a-fresh-root-at-its-inode"
        assert reused == ([reused[0]] if fresh else []), reused
        assert [os.path.basename(path) for path in payload["swept"]] == [root.name], payload
        assert "sweep stopped deleting" not in err, err
        assert root.exists() is fresh


def test_an_aside_whose_links_cannot_be_read_once_its_name_went_is_a_failed_delete(tmp_path, capsys, monkeypatch):
    """When the aside's name is gone once its tree is emptied and the sweep cannot
    read the link count of the directory it holds (here EIO), that delete fails:
    exit 4 with a failed entry naming the aside, and the sweep goes on to the next
    root, which it sweeps."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    first = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt",))
    later = make_session_root(parent, "0b2c3d4e", age_hours=200, files=("r01/f.txt",))
    real_unlink, removed = os.unlink, []

    def unlink(path, *args, **kwargs):
        real_unlink(path, *args, **kwargs)
        asides = [name for name in os.listdir(parent) if name.startswith(f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-")]
        if path == review_scratch.SESSION_MARKER and kwargs.get("dir_fd") is not None and asides and not removed:
            removed.append(str(parent / asides[0]))
            os.rmdir(parent / asides[0])  # the emptied aside, removed by another sweeper

    def unreadable(real_fstat, fd):
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr(review_scratch.os, "unlink", unlink)
    decided = _at_the_vanished_name_decision(monkeypatch, unreadable)
    rc, payload, err = _sweep(capsys, parent)
    assert removed and len(decided) == 1, ("the delete never decided at the vanished name", removed, decided)
    assert rc == review_scratch.DELETE_FAILED, err
    assert [(item["path"], item["error"].split(":")[0]) for item in payload["failed"]] == [(removed[0], "OSError")], payload
    assert [os.path.basename(path) for path in payload["swept"]] == [later.name], payload
    assert not later.exists() and not first.exists()


@pytest.mark.parametrize("depth", ["r01", "r01/a"])
def test_a_link_swapped_in_for_a_listed_directory_is_kept_once_the_aside_was_renamed_back(
    tmp_path, monkeypatch, depth
):
    """The delete checks the aside's name before it removes a link found in place of
    a directory it listed, at any depth: renamed back with a listed directory
    swapped for a link, the restored root keeps that link and the delete stops."""
    monkeypatch.setattr(review_scratch, "TOUCH_EVERY_ENTRIES", 1000)
    parent_fd, name, fd, aside, root = _restored_aside(tmp_path, "r01/a/b")
    target = tmp_path / "target"
    target.mkdir()
    real_open_dir_at, swapped = review_scratch.open_dir_at, []

    def open_swapped(dir_fd, child, expected=None, check=None):
        if child == os.path.basename(depth) and not swapped:
            os.rename(aside, root)
            os.rename(root / depth, root / f"{depth}-real")
            os.symlink(target, root / depth)
            swapped.append(None)
        return real_open_dir_at(dir_fd, child, expected, check)

    monkeypatch.setattr(review_scratch, "open_dir_at", open_swapped)
    try:
        failures = review_scratch.remove_pinned_tree(parent_fd, name, fd, str(aside), [], touch=lambda: None)
    finally:
        os.close(parent_fd)
    assert swapped, "the delete never entered the listed directory"
    assert [tuple(item) for item in failures] == [(str(aside), review_scratch.ASIDE_MOVED)], failures
    assert (root / depth).is_symlink() and target.is_dir()

def _restored_aside(tmp_path, rounds="r01"):
    """A parent holding a session's aside (marker, a top-level file, and 25 files in
    rounds, r01 or a deeper chain such as r01/a/b/c) and that aside opened as a
    sweep's delete holds it; returns (parent_fd, aside name, fd, aside path, root path)."""
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    root = parent / f"pact-review-{OWN}"
    name = f"{review_scratch.SWEEPING_PREFIX}{OWN}-424242-0badc0de"
    aside = parent / name
    aside.mkdir(mode=0o700)
    make_round(aside, "r01", files=tuple(f"{rounds[4:]}/f{i:02}.txt".lstrip("/") for i in range(25)))
    (aside / review_scratch.SESSION_MARKER).write_text(OWN + "\n", encoding="utf-8")
    (aside / "notes.txt").write_text("n", encoding="utf-8")
    parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY, dir_fd=parent_fd)
    return parent_fd, name, fd, aside, root


@pytest.mark.parametrize("case", [
    "before-the-delete", "another-directory-at-the-name", "before-the-marker-pass", "between-two-offers",
    "between-two-top-level-entries", "within-a-deep-chain", "before-an-empty-marker-pass",
    "between-two-marker-pass-entries", "before-the-marker", "before-entering-a-directory", "between-two-tries",
    pytest.param("before-a-marker-pass-meeting-an-unopenable-round", marks=needs_non_root),
    pytest.param("before-entering-an-unopenable-directory", marks=needs_non_root),
])
def test_a_delete_stops_at_each_check_once_its_aside_was_renamed_back(tmp_path, monkeypatch, case):
    """The sweep's delete checks that the aside's name still holds the directory it
    opened before it starts, before each offer to re-stamp and after it, and
    before it removes the session marker. Wherever a begin renames the aside back
    to its root, the next check stops the delete with one ASIDE_MOVED failure:
    renamed back before the delete starts, the root keeps even its top-level
    files; with another directory made at the aside name, the root is kept whole;
    renamed back between the passes, it keeps its session marker; renamed back
    between two offers, the second offer does not run on the restored root. The
    delete also checks before each entry it removes at the top level and before
    each directory it removes: renamed back after one top-level file went, the
    root keeps the other; renamed back inside r01/a/b/c, the delete removes only
    files of c, and no directory, before it stops; an aside with no marker,
    renamed back between the passes, is not reported deleted though the second
    pass finds nothing to remove; renamed back after the marker pass removed one
    of the entries made at the top level since the first pass, the marker pass
    removes no other entry; renamed back once the second pass is done, the
    marker is kept. The begin's round made between the passes keeps its file and
    its mode. The delete checks before it makes a directory it enters, or the
    aside itself at a second try, mode 0700: renamed back before r01 is entered,
    r01 keeps its own mode; renamed back between two tries, the root does; renamed
    back between the passes beside a round it cannot open (mode 000), the second
    pass never starts and that round keeps mode 000; renamed back before it enters
    a directory it cannot open (mode 000), that directory keeps mode 000 and all
    its files."""
    monkeypatch.setattr(review_scratch, "TOUCH_EVERY_ENTRIES", 1000 if case == "within-a-deep-chain" else 10)
    parent_fd, name, fd, aside, root = _restored_aside(tmp_path, "r01/a/b/c" if case == "within-a-deep-chain" else "r01")
    if case == "between-two-top-level-entries":
        (aside / "notes2.txt").write_text("n", encoding="utf-8")
    if case == "before-the-delete":
        os.chmod(aside, 0o750)  # the restored root's own mode, which the delete must not change
    if case == "before-an-empty-marker-pass":
        (aside / review_scratch.SESSION_MARKER).unlink()
    if case == "before-entering-a-directory":
        os.chmod(aside / "r01", 0o750)  # r01's own mode, which the delete must not change
    if case == "before-entering-an-unopenable-directory":
        os.chmod(aside / "r01", 0o000)  # opening it would need a chmod first
    moved, offers_after, refused = [], [], []

    def rename_back():
        os.rename(aside, root)
        moved.append(None)

    if case in ("before-the-delete", "another-directory-at-the-name"):
        rename_back()
        if case == "another-directory-at-the-name":
            (root / "notes.txt").unlink()  # nothing at the top level that a pass would unlink first
            aside.mkdir(mode=0o700)
    elif case == "between-two-marker-pass-entries":
        real_clear, real_unlink, passes = review_scratch.clear_dir_fd, os.unlink, []

        def clear_then_add(*args, **kwargs):
            passes.append(None)
            real_clear(*args, **kwargs)
            if len(passes) == 1:
                for i in range(3):
                    (aside / f"late{i}.txt").write_text("x", encoding="utf-8")

        def unlink_then_rename_back(path, *args, **kwargs):
            real_unlink(path, *args, **kwargs)
            if len(passes) == 2 and kwargs.get("dir_fd") is not None and not moved:
                rename_back()

        monkeypatch.setattr(review_scratch, "clear_dir_fd", clear_then_add)
        monkeypatch.setattr(review_scratch.os, "unlink", unlink_then_rename_back)
    elif case in (
        "before-the-marker-pass", "before-an-empty-marker-pass", "before-the-marker",
        "before-a-marker-pass-meeting-an-unopenable-round",
    ):
        real_clear, calls = review_scratch.clear_dir_fd, []

        def clear_then_rename_back(*args, **kwargs):
            calls.append(None)
            real_clear(*args, **kwargs)
            if not moved and (case != "before-the-marker" or len(calls) == 2):
                rename_back()
                if case == "before-the-marker-pass":
                    (root / "r02").mkdir(mode=0o700)  # the begin's new round
                    (root / "r02" / "notes.txt").write_text("n", encoding="utf-8")
                    os.chmod(root / "r02", 0o750)  # its own mode, which the delete must not change
                if case == "before-a-marker-pass-meeting-an-unopenable-round":
                    (root / "r02").mkdir(mode=0o700)
                    os.chmod(root / "r02", 0o000)  # opening it would need a chmod first

        monkeypatch.setattr(review_scratch, "clear_dir_fd", clear_then_rename_back)
    elif case == "between-two-tries":
        real_clear, real_unlink = review_scratch.clear_dir_fd, os.unlink

        def unlink_refused_once(path, *args, **kwargs):
            if path == "f00.txt" and not refused:
                refused.append(path)
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)
            return real_unlink(path, *args, **kwargs)

        def clear_then_rename_back_for_the_retry(fd, display_path, failures, *args, **kwargs):
            real_clear(fd, display_path, failures, *args, **kwargs)
            if failures and not moved:  # the first try failed, so the delete tries again
                rename_back()
                os.chmod(root, 0o750)  # the begin's own mode, which the retry must not change

        monkeypatch.setattr(review_scratch.os, "unlink", unlink_refused_once)
        monkeypatch.setattr(review_scratch, "clear_dir_fd", clear_then_rename_back_for_the_retry)
    else:
        real_unlink = os.unlink
        unlinked = []
        after = {
            "between-two-offers": 3, "between-two-top-level-entries": 1, "within-a-deep-chain": 5,
            "before-entering-a-directory": 1, "before-entering-an-unopenable-directory": 1,
        }[case]

        def unlink_then_rename_back(path, *args, **kwargs):
            real_unlink(path, *args, **kwargs)
            unlinked.append(path)
            if len(unlinked) == after and kwargs.get("dir_fd") is not None:
                rename_back()

        monkeypatch.setattr(review_scratch.os, "unlink", unlink_then_rename_back)

    def touch():
        if moved:
            offers_after.append(None)

    try:
        failures = review_scratch.remove_pinned_tree(parent_fd, name, fd, str(aside), [], touch=touch)
    finally:
        os.close(parent_fd)
    assert [tuple(item) for item in failures] == [(str(aside), review_scratch.ASIDE_MOVED)], failures
    assert offers_after == [], "an offer ran once the name no longer held the directory"
    unopenable = {
        "before-a-marker-pass-meeting-an-unopenable-round": "r02", "before-entering-an-unopenable-directory": "r01",
    }.get(case)
    if unopenable is not None:
        mode = stat.S_IMODE(os.lstat(root / unopenable).st_mode)
        os.chmod(root / unopenable, 0o700)  # so tmp_path can be removed
        assert mode == 0o000, oct(mode)
    left = sorted(os.listdir(root))
    if case == "before-the-delete":
        assert left == [review_scratch.SESSION_MARKER, "notes.txt", "r01"], left
        assert len(os.listdir(root / "r01")) == 25
        assert stat.S_IMODE(os.lstat(root).st_mode) == 0o750
    elif case == "another-directory-at-the-name":
        assert left == [review_scratch.SESSION_MARKER, "r01"], left
        assert len(os.listdir(root / "r01")) == 25
    elif case == "before-the-marker-pass":
        assert left == [review_scratch.SESSION_MARKER, "r02"], left
        assert os.listdir(root / "r02") == ["notes.txt"]
        assert stat.S_IMODE(os.lstat(root / "r02").st_mode) == 0o750
    elif case == "before-the-marker":
        assert left == [review_scratch.SESSION_MARKER], left
    elif case == "before-a-marker-pass-meeting-an-unopenable-round":
        assert left == [review_scratch.SESSION_MARKER, "r02"], left
    elif case == "before-entering-an-unopenable-directory":
        assert left == [review_scratch.SESSION_MARKER, "r01"], left
        assert len(os.listdir(root / "r01")) == 25
    elif case == "before-entering-a-directory":
        # notes.txt, the only top-level file, went; r01 was next, and is untouched.
        assert left == [review_scratch.SESSION_MARKER, "r01"], left
        assert len(os.listdir(root / "r01")) == 25
        assert stat.S_IMODE(os.lstat(root / "r01").st_mode) == 0o750
    elif case == "between-two-tries":
        assert refused == ["f00.txt"], refused
        assert left == [review_scratch.SESSION_MARKER, "r01"], left
        assert stat.S_IMODE(os.lstat(root).st_mode) == 0o750
    elif case == "before-an-empty-marker-pass":
        assert left == [], left
    elif case == "between-two-marker-pass-entries":
        # The second pass keeps the marker for last; of the three late files only the first went.
        assert left[0] == review_scratch.SESSION_MARKER and len(left) == 3, left
        assert set(left[1:]) < {"late0.txt", "late1.txt", "late2.txt"}, left
    elif case == "between-two-offers":
        # notes.txt and 7 of r01's files went before the check at the offer on its 10th entry.
        assert left == [review_scratch.SESSION_MARKER, "r01"], left
        assert len(os.listdir(root / "r01")) == 18
    elif case == "between-two-top-level-entries":
        assert len(left) == 3 and left[0] == review_scratch.SESSION_MARKER and left[2] == "r01", left
        assert left[1] in ("notes.txt", "notes2.txt") and len(os.listdir(root / "r01")) == 25, left
    else:
        # notes.txt went first; the rest of c's files went after the rename, and no directory.
        assert left == [review_scratch.SESSION_MARKER, "r01"], left
        assert os.listdir(root / "r01" / "a" / "b" / "c") == [], sorted(os.listdir(root / "r01" / "a" / "b" / "c"))


def _swap_on_not_empty(monkeypatch, swap, target="r01"):
    """On the first rmdir of target that finds it not empty, run swap(dir_fd) before
    the error reaches the delete, so the delete's re-list meets what swap left there."""
    real_rmdir = os.rmdir
    done = []

    def swapping(name, *args, **kwargs):
        try:
            return real_rmdir(name, *args, **kwargs)
        except OSError as exc:
            if name == target and not done and exc.errno == errno.ENOTEMPTY:
                done.append(name)
                swap(kwargs["dir_fd"])
            raise

    monkeypatch.setattr(review_scratch.os, "rmdir", swapping)
    return done


def _late_after_first(count, fd):
    if count == 1:
        os.close(os.open("late.txt", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=fd))


@pytest.mark.parametrize("mode", [None, pytest.param(0o000, marks=needs_non_root)], ids=["readable", "mode-000"])
def test_a_directory_swapped_in_before_the_re_list_survives_and_keeps_the_root(tmp_path, capsys, monkeypatch, mode):
    """When the delete reopens a directory its removal found not empty and finds a
    different directory under the name (r01 renamed away, an outside directory renamed
    in), it clears nothing there, makes no second try, and keeps the root, recorded as
    one the sweep could not delete: the swapped-in directory and its file survive, and
    one that cannot be opened (mode 000) is told apart before its mode is changed."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    source = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("v", encoding="utf-8")
    state = _delete_listing_rig(monkeypatch, source / "r01", after=_late_after_first)

    def swap(dir_fd):
        os.rename("r01", "r01-orig", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        os.rename(str(victim), "r01", dst_dir_fd=dir_fd)
        if mode is not None:
            os.chmod("r01", mode, dir_fd=dir_fd)

    done = _swap_on_not_empty(monkeypatch, swap)
    rc, payload, err = _sweep(capsys, parent)
    assert done and (rc, state["clears"]) == (review_scratch.DELETE_FAILED, 1), err
    [failed] = payload["failed"]
    aside = Path(failed["path"]).parent
    assert failed == {"path": str(aside / "r01"), "error": "changed before removal"}, payload
    kept_mode = stat.S_IMODE(os.stat(aside / "r01").st_mode)
    os.chmod(aside / "r01", 0o700)
    assert mode is None or kept_mode == mode
    assert (aside / "r01" / "keep.txt").read_text(encoding="utf-8") == "v"
    assert _recorded(own), err


def _clear_round(call, round_dir, failures, warnings, seen=None):
    """Run the named tmp clear on round_dir as begin does: by name under its parent's
    descriptor, with a first-open record (a fresh one unless seen is given)."""
    parent_fd = os.open(round_dir.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        getattr(review_scratch, call)(
            str(round_dir), failures, warnings, parent_fd, round_dir.name, {} if seen is None else seen
        )
    finally:
        os.close(parent_fd)


@pytest.mark.parametrize("remover", ["end", "clear_tmp", "clear_lane_tmps"])
def test_every_retrying_delete_stops_after_a_directory_changed_before_removal(tmp_path, capsys, monkeypatch, remover):
    """Each delete that tries twice (end's and prune's round removal, and begin's clear
    of a kept round's tmp and its lanes' tmps) makes no second try once a re-list
    found a different directory under a name: the second try would clear that
    directory, so the swapped-in directory and its file survive."""
    round_dir = make_round(make_root(tmp_path), "r01")
    if remover == "clear_tmp":
        holder = round_dir / "tmp"
    elif remover == "clear_lane_tmps":
        register_lane(round_dir, "backend")
        holder = round_dir / "backend" / "tmp"
    else:
        holder = round_dir
    (holder / "a").mkdir(parents=True)
    (holder / "a" / "f.txt").write_text("x", encoding="utf-8")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("v", encoding="utf-8")
    _delete_listing_rig(monkeypatch, holder / "a", after=_late_after_first)

    def swap(dir_fd):
        os.rename("a", "a-orig", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        os.rename(str(victim), "a", dst_dir_fd=dir_fd)

    done = _swap_on_not_empty(monkeypatch, swap, target="a")
    failures, warnings = [], []
    if remover == "end":
        rc, _out, err = run(capsys, "end", "--root", str(round_dir.parent), "--label", "r01")
        assert rc == review_scratch.DELETE_FAILED and review_scratch.IDENTITY_CHANGED in err, err
    else:
        _clear_round(remover, round_dir, failures, warnings)
    assert done and (remover == "end" or (str(holder / "a"), review_scratch.IDENTITY_CHANGED) in failures), failures
    assert (holder / "a" / "keep.txt").read_text(encoding="utf-8") == "v"


def test_a_subdirectory_whose_descriptor_cannot_be_stated_is_a_failure_and_stays(tmp_path, monkeypatch):
    """When the delete opens a subdirectory and cannot stat the descriptor, it closes
    the descriptor, records the failure and leaves that subdirectory in place."""
    top = tmp_path / "top"
    (top / "a").mkdir(parents=True)
    (top / "a" / "f.txt").write_text("x", encoding="utf-8")
    _fail_fstat_of(monkeypatch, "a")
    before = _open_descriptors()
    fd = os.open(top, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    failures = []
    try:
        review_scratch.clear_dir_fd(fd, str(top), failures, [])
    finally:
        os.close(fd)
    assert failures == [(str(top / "a"), f"OSError: [Errno {errno.EIO}] I/O error")]
    assert (top / "a" / "f.txt").is_file() and _open_descriptors() == before


def test_a_directory_that_is_not_the_first_one_opened_under_its_key_is_closed(tmp_path):
    """Checking a reopened directory against the first one opened under its key gives
    None for a different directory, and closes that directory's descriptor."""
    (tmp_path / "first").mkdir()
    (tmp_path / "other").mkdir()
    seen = {}
    first = os.open(tmp_path / "first", os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert review_scratch._kept_if_same(first, seen, "k") == first
    finally:
        os.close(first)
    before = _open_descriptors()
    other = os.open(tmp_path / "other", os.O_RDONLY | os.O_DIRECTORY)
    assert review_scratch._kept_if_same(other, seen, "k") is None
    assert _open_descriptors() == before


def _swap_target_on_first_child_failure(monkeypatch, target, victim, mode=None):
    """On the first rmdir of target's child "a", rename target away, rename victim in
    under target's name (then give it mode, when given), and fail that rmdir, so the
    delete's second attempt opens a different directory under the same name."""
    real_rmdir = os.rmdir
    done = []

    def failing(name, *args, **kwargs):
        if name == "a" and not done:
            done.append(name)
            os.rename(target, f"{target}-orig")
            os.rename(victim, target)
            if mode is not None:
                os.chmod(target, mode)  # after the move: a mode-000 directory cannot change parent
            raise OSError(errno.EACCES, "Permission denied", name)
        return real_rmdir(name, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "rmdir", failing)
    return done


@pytest.mark.parametrize("remover", ["end", "clear_tmp", "clear_lane_tmps"])
def test_a_directory_swapped_in_at_the_deletes_own_name_between_its_attempts_is_kept(
    tmp_path, capsys, monkeypatch, remover
):
    """When a delete's first attempt fails and another directory is then under the
    name it was given (the round for end, the round's tmp for clear_tmp, a lane's tmp
    for clear_lane_tmps), the second attempt changes nothing there: the name is kept,
    recorded as changed before removal, and the swapped-in directory keeps its file
    and its mode."""
    round_dir = make_round(make_root(tmp_path), "r01")
    if remover == "clear_tmp":
        target = round_dir / "tmp"
    elif remover == "clear_lane_tmps":
        register_lane(round_dir, "backend")
        target = round_dir / "backend" / "tmp"
    else:
        target = round_dir
    (target / "a").mkdir(parents=True)
    (target / "a" / "f.txt").write_text("x", encoding="utf-8")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("v", encoding="utf-8")
    os.chmod(victim, 0o750)  # not the 0o700 a delete gives what it clears
    done = _swap_target_on_first_child_failure(monkeypatch, target, victim)
    failures, warnings = [], []
    if remover == "end":
        rc, _out, err = run(capsys, "end", "--root", str(round_dir.parent), "--label", "r01")
        assert rc == review_scratch.DELETE_FAILED, err
        assert f"{_q(target)}: {_q(review_scratch.IDENTITY_CHANGED)}" in err, err
    else:
        _clear_round(remover, round_dir, failures, warnings)
        assert failures == [(str(target), review_scratch.IDENTITY_CHANGED)], failures
    assert done
    assert (target / "keep.txt").read_text(encoding="utf-8") == "v"
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o750


def test_a_lane_tmp_swapped_between_attempts_leaves_the_other_lanes_cleared(tmp_path, monkeypatch):
    """Each lane's tmp is compared with that lane's own first open: when one lane's
    tmp is swapped between attempts, only that lane is kept as changed before
    removal, and another lane's tmp is still cleared and not reported."""
    round_dir = make_round(make_root(tmp_path), "r01")
    register_lane(round_dir, "backend")
    register_lane(round_dir, "frontend")
    target = round_dir / "backend" / "tmp"
    (target / "a").mkdir(parents=True)
    (target / "a" / "f.txt").write_text("x", encoding="utf-8")
    other = round_dir / "frontend" / "tmp"
    other.mkdir(parents=True, exist_ok=True)
    (other / "g.txt").write_text("y", encoding="utf-8")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("v", encoding="utf-8")
    done = _swap_target_on_first_child_failure(monkeypatch, target, victim)
    failures, warnings = [], []
    _clear_round("clear_lane_tmps", round_dir, failures, warnings)
    assert done
    assert failures == [(str(target), review_scratch.IDENTITY_CHANGED)], failures
    assert (target / "keep.txt").read_text(encoding="utf-8") == "v"
    assert os.listdir(other) == []


@pytest.mark.parametrize("remover", ["clear_tmp", "clear_lane_tmps"])
def test_a_round_swapped_in_between_its_tmp_clears_is_kept_with_nothing_cleared(tmp_path, monkeypatch, remover):
    """A tmp clear that reopens its round by name on its second attempt and finds a
    different directory there, even one holding a registered lane of its own, clears
    nothing in it: the round is kept as changed before removal, with its mode."""
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    if remover == "clear_tmp":
        holder = round_dir / "tmp"
    else:
        register_lane(round_dir, "backend")
        holder = round_dir / "backend" / "tmp"
    (holder / "a").mkdir(parents=True)
    (holder / "a" / "f.txt").write_text("x", encoding="utf-8")
    victim = tmp_path / "victim"
    register = victim / "tmp" if remover == "clear_tmp" else victim / "newlane" / "tmp"
    register.mkdir(parents=True)
    (register / "precious.txt").write_text("p", encoding="utf-8")
    if remover == "clear_lane_tmps":
        register_lane(victim, "newlane")  # a lane the first attempt never saw
    os.chmod(victim, 0o750)
    done = _swap_target_on_first_child_failure(monkeypatch, round_dir, victim)
    failures, warnings = [], []
    _clear_round(remover, round_dir, failures, warnings)
    assert done
    assert failures == [(str(round_dir), review_scratch.IDENTITY_CHANGED)], failures
    kept = round_dir / ("tmp" if remover == "clear_tmp" else "newlane/tmp")
    assert (kept / "precious.txt").read_text(encoding="utf-8") == "p"
    assert stat.S_IMODE(os.stat(round_dir).st_mode) == 0o750


def _swapped_in_round_with_a_lane(tmp_path, mode):
    """A directory to swap in under a retained round's name: a tmp, and a registered
    lane whose tmp holds precious.txt."""
    victim = tmp_path / "victim"
    (victim / "tmp").mkdir(parents=True)
    (victim / "backend" / "tmp").mkdir(parents=True)
    (victim / "backend" / "tmp" / "precious.txt").write_text("p", encoding="utf-8")
    register_lane(victim, "backend")
    os.chmod(victim, mode)
    return victim


@needs_non_root
@pytest.mark.parametrize("mode", [0o000, 0o100], ids=["mode-000", "mode-100"])
def test_begin_skips_the_lane_clear_of_a_round_its_tmp_clear_kept_as_swapped_in(
    tmp_path, capsys, monkeypatch, mode
):
    """When begin's tmp clear finds another directory under a retained round's name on
    its second attempt, the lane clear changes nothing in it either: the swapped-in
    round keeps its mode, its registered lane's tmp keeps its file, and begin reports
    the round once as changed before removal."""
    root = make_root(tmp_path)
    previous = make_round(root, "r00", files=("tmp/a/f.txt",))
    make_round(root, "r01")
    os.utime(previous, (1_000, 1_000))
    victim = _swapped_in_round_with_a_lane(tmp_path, 0o700)
    done = _swap_target_on_first_child_failure(monkeypatch, previous, victim, mode=mode)
    try:
        rc, _out, err = run(
            capsys, "begin", "--root", str(root), "--label", "r01", "--keep", "2",
            "--min-free-gb", "0",
        )
        assert done
        assert stat.S_IMODE(os.stat(previous).st_mode) == mode
    finally:
        os.chmod(previous, 0o700)
    assert rc == review_scratch.DELETE_FAILED, err
    assert err.count(f"{_q(previous)}: {_q(review_scratch.IDENTITY_CHANGED)}") == 1, err
    assert (previous / "backend" / "tmp" / "precious.txt").read_text(encoding="utf-8") == "p"


@needs_non_root
@pytest.mark.parametrize("mode", [0o750, 0o000], ids=["mode-750", "mode-000"])
@pytest.mark.parametrize("files", [("tmp/t.txt",), ()], ids=["with-tmp", "no-tmp"])
def test_begin_keeps_a_round_swapped_in_between_its_tmp_clear_and_its_lane_clear(
    tmp_path, capsys, monkeypatch, files, mode
):
    """begin's lane clear checks a retained round against the round begin found
    under its name, also when the round has no tmp for the tmp clear to open: a
    directory renamed in under the round's name between the two clears is kept as
    changed before removal, with its mode and its registered lane's tmp."""
    root = make_root(tmp_path)
    previous = make_round(root, "r00", files=files)
    make_round(root, "r01")
    os.utime(previous, (1_000, 1_000))
    victim = _swapped_in_round_with_a_lane(tmp_path, 0o700)
    real_clear, done = review_scratch.clear_lane_tmps, []

    def swapping(round_path, *args):
        if round_path == str(previous) and not done:
            done.append(round_path)
            os.rename(previous, f"{previous}-orig")
            os.rename(victim, previous)
            os.chmod(previous, mode)  # after the move: a mode-000 directory cannot change parent
        return real_clear(round_path, *args)

    monkeypatch.setattr(review_scratch, "clear_lane_tmps", swapping)
    try:
        rc, _out, err = run(
            capsys, "begin", "--root", str(root), "--label", "r01", "--keep", "2",
            "--min-free-gb", "0",
        )
        assert done
        assert stat.S_IMODE(os.stat(previous).st_mode) == mode
    finally:
        os.chmod(previous, 0o700)
    assert rc == review_scratch.DELETE_FAILED, err
    assert f"{_q(previous)}: {_q(review_scratch.IDENTITY_CHANGED)}" in err, err
    assert (previous / "backend" / "tmp" / "precious.txt").read_text(encoding="utf-8") == "p"


def _swap_target_after_its_name_check(monkeypatch, target, victim, mode):
    """Fail the first rmdir of target's child "a"; then, once the second attempt has
    looked target's name up under its parent, rename target away, rename victim in
    under that name and give it mode, so only the open that follows meets victim."""
    real_rmdir, real_stat = os.rmdir, os.stat
    failed, done = [], []

    def failing(name, *args, **kwargs):
        if name == "a" and not failed:
            failed.append(name)
            raise OSError(errno.EACCES, "Permission denied", name)
        return real_rmdir(name, *args, **kwargs)

    def swapping(path, *args, **kwargs):
        result = real_stat(path, *args, **kwargs)
        if path == target.name and kwargs.get("dir_fd") is not None and failed and not done:
            done.append(path)
            os.rename(target, f"{target}-orig")
            os.rename(victim, target)
            os.chmod(target, mode)
        return result

    monkeypatch.setattr(review_scratch.os, "rmdir", failing)
    monkeypatch.setattr(review_scratch.os, "stat", swapping)
    return done


_UNOPENABLE_SWAP_SITES = {
    # site: (the call, the directory swapped between attempts relative to the round,
    # its mode); clear_tmp's second attempt checks the round's name before it looks
    # tmp up by path, so "clear_tmp-round" swaps just after that check, and with a
    # round that can be searched but not read, to reach the check at its open
    "end-round": ("end", ".", 0o000),
    "clear_tmp-round": ("clear_tmp", ".", 0o100),
    "clear_tmp-round-000": ("clear_tmp", ".", 0o000),
    "clear_tmp-tmp": ("clear_tmp", "tmp", 0o000),
    "clear_lane_tmps-round": ("clear_lane_tmps", ".", 0o000),
    "clear_lane_tmps-lane": ("clear_lane_tmps", "backend", 0o000),
    "clear_lane_tmps-lane-tmp": ("clear_lane_tmps", "backend/tmp", 0o000),
}


@needs_non_root
@pytest.mark.parametrize("site", sorted(_UNOPENABLE_SWAP_SITES))
def test_an_unreadable_directory_swapped_in_at_a_reopened_name_keeps_its_mode(tmp_path, capsys, monkeypatch, site):
    """A directory that cannot be read cannot be opened, and opening a name is
    otherwise recovered by making it 0o700 first; at each name a second attempt
    reopens, a swapped-in unreadable directory is told apart before that, so it is
    kept as changed before removal with its mode unchanged."""
    call, swapped, mode = _UNOPENABLE_SWAP_SITES[site]
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    if call == "clear_lane_tmps":
        register_lane(round_dir, "backend")
        holder = round_dir / "backend" / "tmp"
    elif call == "clear_tmp":
        holder = round_dir / "tmp"
    else:
        holder = round_dir
    (holder / "a").mkdir(parents=True)
    (holder / "a" / "f.txt").write_text("x", encoding="utf-8")
    target = round_dir if swapped == "." else round_dir / swapped
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("v", encoding="utf-8")
    (victim / "tmp").mkdir()  # what the path lookup of a swapped-in round's tmp finds
    if site == "clear_tmp-round":
        done = _swap_target_after_its_name_check(monkeypatch, target, victim, mode)
    else:
        done = _swap_target_on_first_child_failure(monkeypatch, target, victim, mode=mode)
    failures, warnings = [], []
    try:
        if call == "end":
            rc, _out, err = run(capsys, "end", "--root", str(root), "--label", "r01")
            assert rc == review_scratch.DELETE_FAILED, err
            assert f"{_q(target)}: {_q(review_scratch.IDENTITY_CHANGED)}" in err, err
        else:
            _clear_round(call, round_dir, failures, warnings)
            assert (failures, warnings) == ([(str(target), review_scratch.IDENTITY_CHANGED)], [])
        assert done
        assert stat.S_IMODE(os.stat(target).st_mode) == mode
    finally:
        if target.exists():
            os.chmod(target, 0o700)
    assert (target / "keep.txt").read_text(encoding="utf-8") == "v"


def test_prune_keep_0_keeps_a_round_whose_removal_found_another_directory_under_its_name(
    tmp_path, capsys, monkeypatch
):
    """prune --keep 0 removes every remaining child after its round pass, but not a
    round whose removal recorded changed before removal: the swapped-in directory
    survives and prune exits 4."""
    root = make_root(tmp_path)
    round_dir = make_round(root, "r01")
    (round_dir / "a").mkdir()
    (round_dir / "a" / "f.txt").write_text("x", encoding="utf-8")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("v", encoding="utf-8")
    done = _swap_target_on_first_child_failure(monkeypatch, round_dir, victim)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert done
    assert rc == review_scratch.DELETE_FAILED, err
    assert review_scratch.IDENTITY_CHANGED in err, err
    assert (round_dir / "keep.txt").read_text(encoding="utf-8") == "v"


def test_begins_low_space_prune_keeps_a_round_whose_tmp_clear_found_another_directory(
    tmp_path, capsys, monkeypatch
):
    """When a retained round's tmp clear records changed before removal, begin's
    low-free-space extra prune leaves that round, so the directory swapped in at its
    tmp survives, and begin exits 4."""
    root = make_root(tmp_path)
    r01 = make_round(root, "r01", mtime=1_000)
    target = r01 / "tmp"
    (target / "a").mkdir(parents=True)
    (target / "a" / "f.txt").write_text("x", encoding="utf-8")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("v", encoding="utf-8")
    done = _swap_target_on_first_child_failure(monkeypatch, target, victim)
    frees = iter([0, 10 ** 15])
    monkeypatch.setattr(
        review_scratch.shutil, "disk_usage", lambda _path: types.SimpleNamespace(free=next(frees)),
    )
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r02", "--keep", "2",
        "--min-free-gb", "100",
    )
    assert done
    assert rc == review_scratch.DELETE_FAILED, err
    assert f"{_q(target)}: {_q(review_scratch.IDENTITY_CHANGED)}" in err, err
    assert (target / "keep.txt").read_text(encoding="utf-8") == "v"


def test_beneath_names_a_path_under_the_parent_from_it_and_any_other_path_in_full():
    """A path under the sweep parent is named from the parent down, including a name
    that only starts with two dots; the parent's own parent, a sibling and any other
    path outside it are named in full."""
    parent = "/p/parent"
    assert review_scratch._beneath("/p/parent/pact-review-0a1b2c3d/r01/a", parent) == "pact-review-0a1b2c3d/r01/a"
    assert review_scratch._beneath("/p/parent/..hidden", parent) == "..hidden"
    assert review_scratch._beneath("/p", parent) == "/p"
    assert review_scratch._beneath("/p/parent-sibling/x", parent) == "/p/parent-sibling/x"
    assert review_scratch._beneath("/q/x", parent) == "/q/x"


def test_the_sweep_summary_names_a_failed_path_from_the_parent_down(tmp_path, capsys, monkeypatch):
    """The sweep line's failed= names each leftover by its path beneath the sweep
    parent (the root's name and the path inside it), so a leftover deep in a root is
    told apart from a same-named one elsewhere."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))
    real_unlink = os.unlink

    def failing(name, *args, **kwargs):
        if name == "f.txt":
            raise OSError(errno.EACCES, "Permission denied", name)
        return real_unlink(name, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", failing)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    [failed] = payload["failed"]
    beneath = os.path.relpath(failed["path"], parent)
    assert beneath.startswith(".pact-review-sweeping-0a1b2c3d-") and beneath.endswith("/r01/f.txt"), failed
    summary = next(line for line in err.splitlines() if line.startswith("review-scratch: sweep parent="))
    assert summary.endswith(f" failed={_q(beneath)}: {_q(failed['error'])}"), summary


def test_a_directory_swapped_in_at_the_asides_name_after_its_clear_is_kept(tmp_path, capsys, monkeypatch):
    """Once the delete has emptied the aside, it removes the aside's name only if that
    name still holds the directory it emptied: an empty directory swapped in under the
    name is kept, and the root is reported as changed before removal (exit 4)."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))
    real_remove = review_scratch.remove_pinned_tree
    swapped = []

    def swap_after_the_clear(parent_fd, name, fd, display, warnings, touch=None):
        real_unlink = os.unlink

        def unlink(path, *args, **kwargs):
            try:
                return real_unlink(path, *args, **kwargs)
            finally:
                # The marker's unlink is the last step before the name check (this root has none).
                if path == review_scratch.SESSION_MARKER and kwargs.get("dir_fd") == fd and not swapped:
                    swapped.append(name)
                    os.rename(name, name + "-moved", src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
                    os.mkdir(name, 0o700, dir_fd=parent_fd)

        monkeypatch.setattr(review_scratch.os, "unlink", unlink)
        try:
            return real_remove(parent_fd, name, fd, display, warnings, touch)
        finally:
            monkeypatch.setattr(review_scratch.os, "unlink", real_unlink)

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", swap_after_the_clear)
    rc, payload, err = _sweep(capsys, parent)
    [aside] = swapped
    assert rc == review_scratch.DELETE_FAILED, err
    assert payload["failed"] == [{"path": str(parent / aside), "error": review_scratch.IDENTITY_CHANGED}], payload
    assert (parent / aside).is_dir() and os.listdir(parent / aside) == []
    assert os.listdir(parent / f"{aside}-moved") == []  # the clear had finished before the swap


def test_a_directory_gone_before_the_re_list_is_already_gone(tmp_path, capsys, monkeypatch):
    """A directory moved out of the tree between its failed removal and the re-list is
    already gone, as a vanished name is anywhere in the delete: nothing is recorded,
    the first try finishes and the root is deleted, and the directory moved out is
    left where it went."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    source = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))
    moved = tmp_path / "moved"
    state = _delete_listing_rig(monkeypatch, source / "r01", after=_late_after_first)
    done = _swap_on_not_empty(monkeypatch, lambda dir_fd: os.rename("r01", str(moved), src_dir_fd=dir_fd))
    rc, payload, err = _sweep(capsys, parent)
    assert done and (rc, state["clears"]) == (0, 2), err
    assert payload["swept"] == [str(source)] and payload["failed"] == [] and not _recorded(own), (payload, err)
    assert sorted(os.listdir(moved)) == ["late.txt"] and sorted(os.listdir(parent)) == [own.name]


@pytest.mark.parametrize("swapped_in", ["link", "file"])
def test_a_link_or_file_under_the_name_on_the_re_list_is_a_failure_and_stays(tmp_path, monkeypatch, swapped_in):
    """When the delete reopens a directory its removal found not empty and finds a
    link or a file under the name, it records the open's failure and leaves the link
    or file alone: it never follows the link, and never unlinks what it did not list."""
    top = tmp_path / "top"
    (top / "r01").mkdir(parents=True)
    (top / "r01" / "f.txt").write_text("x", encoding="utf-8")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("v", encoding="utf-8")
    state = _delete_listing_rig(monkeypatch, top / "r01", after=_late_after_first)

    def swap(dir_fd):
        os.rename("r01", "r01-orig", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        if swapped_in == "link":
            os.symlink(str(victim), "r01", dir_fd=dir_fd)
        else:
            os.close(os.open("r01", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=dir_fd))

    done = _swap_on_not_empty(monkeypatch, swap)
    fd = os.open(top, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    failures = []
    try:
        review_scratch.clear_dir_fd(fd, str(top), failures, [])
    finally:
        os.close(fd)
    assert done and state["listings"] == 1, state
    # A link opened as a directory without following it fails ELOOP or ENOTDIR by platform.
    codes = (errno.ELOOP, errno.ENOTDIR) if swapped_in == "link" else (errno.ENOTDIR,)
    assert [item[0] for item in failures] == [str(top / "r01")] and failures[0].errno in codes, failures
    assert (top / "r01").is_symlink() == (swapped_in == "link") and os.path.lexists(top / "r01")
    assert (victim / "keep.txt").read_text(encoding="utf-8") == "v"


def test_an_entry_a_listing_did_not_return_is_removed_by_the_re_list(tmp_path, capsys, monkeypatch):
    """A listing that does not return an entry leaves its directory not empty; the
    re-list removes the entry within the first try, the root is deleted, and nothing is
    recorded."""
    _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    source = make_session_root(
        parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt", "r01/g.txt"),
    )
    state = _delete_listing_rig(monkeypatch, source / "r01", hide=("g.txt",))
    rc, payload, err = _sweep(capsys, parent)
    assert (rc, state["listings"], state["clears"]) == (0, 2, 2), err
    assert payload["swept"] == [str(source)] and payload["failed"] == [] and not _recorded(own), (payload, err)
    assert sorted(os.listdir(parent)) == [own.name]


@pytest.mark.parametrize(
    ("files", "listed"),
    [(("r01/g.txt", "f.txt"), "."), (("r01/f.txt",), "r01"), (("r01/a/f.txt",), "r01/a")],
    ids=["top-level", "below", "two-below"],
)
def test_a_memory_error_in_the_delete_is_reported_as_transient_and_a_later_sweep_removes_the_root(
    tmp_path, capsys, monkeypatch, files, listed
):
    """A MemoryError while deleting does not escape the sweep: the delete reports it as an
    ENOMEM failure naming the directory it was listing, so the root is kept with the
    not-recorded warning, nothing is recorded, and the next sweep, with memory,
    deletes it."""
    box = _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=files)
    real_unlink = os.unlink

    def short_of_memory(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise MemoryError
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", short_of_memory)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    [left] = [name for name in os.listdir(parent) if name != own.name]
    left = parent / left
    assert left.name.startswith(review_scratch.SWEEPING_PREFIX)
    [failed] = payload["failed"]
    assert failed == {"path": os.path.normpath(left / listed), "error": "MemoryError: out of memory"}, payload
    assert (
        f"review-scratch: warning: sweep kept {_q(left)} although it is stale: "
        f"{_q('cannot delete: MemoryError: out of memory')}; not recorded, so a later sweep judges it again"
    ) in err.splitlines(), err
    assert not _recorded(own)

    monkeypatch.setattr(review_scratch.os, "unlink", real_unlink)
    box[0] = NOW + 2 * HOUR  # past an aside's active window, inside the orphan age
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["failed"] == [], (payload, err)
    assert sorted(os.listdir(parent)) == [own.name]

@pytest.mark.parametrize("case", ["name-free", "name-taken", "name-taken-no-native", "marker-gone"])
def test_an_aside_whose_delete_fails_is_renamed_back_when_its_name_is_free(tmp_path, capsys, monkeypatch, case):
    """A sweep whose delete of a moved-aside root fails renames it back to
    pact-review-TAG, with a warning, when its own marker still names TAG and the
    name is free, so the owner's next begin proceeds into it; the record follows it
    there. When the name was taken meanwhile, or the marker is gone, it stays aside
    with the record under its aside name. Either way the failure exits 4."""
    tag = "0a1b2c3d"
    # The real clock moved past the orphan age throughout, so the tree written just now
    # (change times included) reads stale; the sweep stamps the aside with _now(), and the
    # owner's begin below must read those stamps as just made.
    ahead = 200 * HOUR
    start = time.time() + ahead
    box = _clock_box(monkeypatch, start=start)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, tag, files=("r01/f.txt",))
    old = start - 200 * HOUR
    for path in (root / "r01" / "f.txt", root / "r01", root / review_scratch.SESSION_MARKER):
        os.utime(path, (old, old))
    marker = review_scratch.SESSION_MARKER
    real_unlink = os.unlink

    def undeletable(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            if case.startswith("name-taken") and not root.exists():
                root.mkdir(mode=0o700)  # the owner's begin made a fresh root meanwhile
                os.utime(root, (box[0], box[0]))  # just now, on the test's clock
            if case == "marker-gone":
                for aside in parent.glob(f"{review_scratch.SWEEPING_PREFIX}{tag}-*"):
                    real_unlink(aside / marker)  # removed by hand while the delete ran
                    os.utime(aside, (box[0], box[0]))  # the removal dates the aside now, on the test's clock
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", undeletable)
    if case == "name-taken-no-native":
        # No native no-replace rename: the rename back checks the name, then renames.
        monkeypatch.setattr(review_scratch, "_native_noreplace", lambda: None)
    rc, payload, err = _sweep(capsys, parent)
    monkeypatch.setattr(review_scratch.os, "unlink", real_unlink)
    assert rc == review_scratch.DELETE_FAILED, err
    assert payload["swept"] == [] and payload["failed"], payload
    asides = sorted(p for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX))
    restored = re.escape(f"{parent}/{review_scratch.SWEEPING_PREFIX}{tag}-{os.getpid()}-") + "[0-9a-f]{8}"
    line = (
        rf'review-scratch: warning: sweep could not delete "{restored}" and renamed it back to '
        rf"{re.escape(_q(root))}, since its own marker names that session"
    )
    renamed_back = [w for w in err.splitlines() if re.fullmatch(line, w)]
    if case == "name-free":
        assert asides == [] and (root / "r01" / "f.txt").is_file(), sorted(parent.iterdir())
        assert len(renamed_back) == 1, err
    else:
        assert len(asides) == 1 and (asides[0] / "r01" / "f.txt").is_file(), sorted(parent.iterdir())
        assert renamed_back == [], err
        assert (asides[0] / marker).exists() is case.startswith("name-taken")
    kept_as = root.name if case == "name-free" else asides[0].name

    # Right after the failed delete, this session's record names it, not a running sweeper.
    box[0] = time.time() + ahead
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["failed"] == [] and payload["swept"] == [], err
    assert _reasons(payload)[kept_as].startswith("cannot delete: "), payload
    assert _reasons(payload)[kept_as].endswith(" (cached)"), payload

    # Renamed back or left aside, it keeps its record: within the orphan age a later
    # sweep keeps it without a new attempt.
    box[0] = start + 2 * HOUR
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["failed"] == [], err
    assert _reasons(payload)[kept_as].startswith("cannot delete: "), payload
    assert _reasons(payload)[kept_as].endswith(" (cached)"), payload

    # The owner's begin, back on the real clock, so an aside left behind reads as changed just now.
    box[0] = time.time() + ahead
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", tag, "--label", "r01", "--lane", "warm",
        "--min-free-gb", "0",
    )
    if case == "marker-gone":
        assert rc == review_scratch.REFUSED and "root moved aside by a sweep" in err, err
    else:
        assert rc == 0, err
        assert (root / "r01" / "warm").is_dir()


def test_a_failed_delete_deep_in_the_tree_keeps_the_marker_and_renames_the_root_back(
    tmp_path, capsys, clock, monkeypatch
):
    """A sweep whose delete cannot remove two files deep in a dead root's tree removes
    the rest and keeps the session marker to the last, so it renames the remainder
    back to pact-review-TAG. Its stderr names each failed entry by its full path, and
    the owner's begin then proceeds into the root."""
    tag = "0a1b2c3d"
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, tag, age_hours=200, files=("r01/f.txt", "r01/deep/stuck", "r02/stuck"))
    locked = [root / "r01" / "deep" / "stuck", root / "r02" / "stuck"]
    real_unlink = os.unlink

    def undeletable(path, *args, **kwargs):
        # A non-root owner cannot make its own file undeletable on Linux: the delete
        # re-opens mode-000 directories, so only the unlink of these two can fail.
        if path == "stuck" and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", undeletable)
    rc, payload, err = _sweep(capsys, parent)
    monkeypatch.setattr(review_scratch.os, "unlink", real_unlink)
    assert rc == review_scratch.DELETE_FAILED, err
    assert payload["swept"] == [], payload
    assert sorted(item["path"] for item in payload["failed"]) == sorted(str(path) for path in locked), payload
    assert [p.name for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)] == []
    assert (root / review_scratch.SESSION_MARKER).read_text(encoding="utf-8") == tag + "\n"
    assert not (root / "r01" / "f.txt").exists()
    assert f"renamed it back to {_q(root)}, since its own marker names that session" in err, err
    lines = err.splitlines()
    renamed = next(i for i, line in enumerate(lines) if "renamed it back to" in line)
    for item in payload["failed"]:
        line = f"review-scratch: warning: sweep failed {_q(item['path'])}: {_q(item['error'])}"
        assert line in lines and lines.index(line) > renamed, err  # after the warnings

    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "0")
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", tag, "--label", "r03", "--lane", "warm",
        "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert (root / "r03" / "warm").is_dir()


def _leftover_record(path, reason, when, entry=None):
    record = _stamps(path, reason, when)
    if entry is not None:
        st = os.stat(path / entry)
        record["entry"] = {"path": entry, "dev": st.st_dev, "ino": st.st_ino}
    return record


@pytest.mark.parametrize("order", ["matching-first", "stale-first"])
def test_the_leftover_lookup_prefers_the_record_whose_stuck_entry_still_matches(tmp_path, capsys, clock, order):
    """Two cannot-delete records under other names both carry a leftover's device and
    inode; only one's stuck entry is still in it. That one keeps the leftover, in
    either order, though the other is newer."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    leftover = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    (leftover / "r01" / "g.txt").write_text("x", encoding="utf-8")
    _age(leftover / "r01" / "g.txt", 200)
    cannot = review_scratch.CANNOT_DELETE_REASON
    matching = _leftover_record(leftover, f"{cannot}: still stuck", NOW - 2 * HOUR, "r01/f.txt")
    stale = _leftover_record(leftover, f"{cannot}: gone since", NOW - HOUR, "r01/g.txt")
    stale["entry"]["ino"] += 1  # its stuck file was deleted; the inode now names another
    records = [("pact-review-0a1b2c3e", matching), ("pact-review-0a1b2c3f", stale)]
    if order == "stale-first":
        records.reverse()
    _write_own_cache(parent, dict(records))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [] and leftover.is_dir(), payload
    assert _reasons(payload)[leftover.name] == f"{cannot}: still stuck (cached)", payload


def test_the_leftover_lookup_does_not_take_a_record_with_another_inode(tmp_path, capsys, clock):
    """A cannot-delete record on the leftover's device but another inode is not the
    leftover's, though it is newer than the one that is."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    leftover = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    cannot = review_scratch.CANNOT_DELETE_REASON
    own = _leftover_record(leftover, f"{cannot}: its own", NOW - 2 * HOUR, "r01/f.txt")
    other = _leftover_record(leftover, f"{cannot}: another", NOW - HOUR, "r01/f.txt")
    other["ino"] += 1
    _write_own_cache(parent, {"pact-review-0a1b2c3e": own, "pact-review-0a1b2c3f": other})
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [] and leftover.is_dir(), payload
    assert _reasons(payload)[leftover.name] == f"{cannot}: its own (cached)", payload


def test_a_root_is_not_matched_through_the_leftover_lookup(tmp_path, capsys, clock):
    """A stale root with no record under its own name is judged and swept, even when a
    cannot-delete record under an aside's name carries its device and inode."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt",))
    aside_name = f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-{LEFTOVER_SUFFIX}"
    record = _leftover_record(root, f"{review_scratch.CANNOT_DELETE_REASON}: {PROBE_ERROR}", NOW - HOUR, "r01/f.txt")
    _write_own_cache(parent, {aside_name: record})
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)] and not root.exists(), payload


def test_a_leftover_with_no_record_runs_past_an_unrelated_plain_record(tmp_path, capsys, clock):
    """A cache whose first record is a plain one with no held record inside it, and no
    record for a stale leftover, does not stop the sweep: the leftover is swept."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    other = make_session_root(parent, "0a1b2c3e", age_hours=1)
    leftover = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    _write_own_cache(parent, {other.name: _stamps(other, review_scratch.BUDGET_REASON, NOW - HOUR)})
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(leftover)] and not leftover.exists(), payload


PROBE_ERROR = "PermissionError: [Errno 13] Permission denied (probe)"


HELD_START_HOURS = 100  # the patched clock's lead over the real one at the failed delete


def _held_root_in_real_time(
    tmp_path, monkeypatch, capsys, aside_itself=False, tags=("0a1b2c3d",), error=PROBE_ERROR,
    parent_name="parent",
):
    """A dead session's root that a sweep cannot delete, dated as in real use: the
    tree is written at the real time and never back-dated; the patched clock only
    moves forward, starting HELD_START_HOURS ahead so the tree reads stale. The
    delete's partial removal re-dates r01 to the clock's now, as the kernel does.
    Each of tags names one such root; the first is returned, and every delete fails
    with error.
    """
    parent = sweep_parent_dir(tmp_path, parent_name)
    make_session_root(parent, OWN)
    roots = [make_session_root(parent, tag, files=("r01/work.txt", "r01/sub/x.txt")) for tag in tags]
    root = roots[0]
    offset = [HELD_START_HOURS * HOUR]
    monkeypatch.setattr(review_scratch, "_now", lambda: time.time() + offset[0])
    attempts = []

    def fails_after_a_partial_delete(parent_fd, name, fd, display, warnings, touch=None):
        attempts.append(display)
        sub = os.path.join(display, "r01", "sub")
        if os.path.isdir(sub):
            os.unlink(os.path.join(sub, "x.txt"))
            os.rmdir(sub)
            now = review_scratch._now()
            os.utime(os.path.join(display, "r01"), (now, now))  # emptying sub re-dates r01 at now
        if touch is not None:
            touch()
        os.close(fd)
        return [(display if aside_itself else os.path.join(display, "r01", "work.txt"), error)]

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", fails_after_a_partial_delete)
    rc, _payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == review_scratch.DELETE_FAILED, err
    # Each failed entry is named where it now lives, under its restored root.
    stuck = [held if aside_itself else held / "r01" / "work.txt" for held in roots]
    assert sorted(_payload["failed"], key=lambda f: f["path"]) == [
        {"path": str(path), "error": error} for path in sorted(stuck)
    ], _payload
    failed_items = next(
        line for line in err.splitlines() if line.startswith("review-scratch: sweep parent=")
    ).split(" failed=", 1)[1]
    for held, path in zip(roots, stuck):
        assert f"renamed it back to {_q(held)}" in err, err
        assert f"{json.dumps(os.path.relpath(path, parent))}: " in failed_items, err
        assert not (held / "r01" / "sub").exists() and (held / "r01" / "work.txt").is_file()
    attempts.clear()
    return parent, root, offset, attempts


def _sweep_at(capsys, parent, offset, hours, *extra):
    """Sweep at HOURS after the failed delete, on the patched clock."""
    offset[0] = (HELD_START_HOURS + hours) * HOUR
    return _sweep(capsys, parent, "--orphan-hours", "24", *extra)


def _held_line(root, error=PROBE_ERROR):
    return (
        f"review-scratch: warning: sweep kept {_q(root)} although it is stale: "
        f"{_q(f'cannot delete: {error} (cached)')}; an earlier sweep could not delete it, so remove {_q(root)} by hand"
    )


@pytest.mark.parametrize("aside_itself", [False, True], ids=["stuck-entry", "aside-itself"])
def test_a_dead_root_a_sweep_cannot_delete_is_kept_quietly_in_real_time(
    tmp_path, capsys, monkeypatch, aside_itself
):
    """Renamed back after a failed delete, the root is kept from its record with the
    remove-by-hand line from the very next sweep: the delete's own re-dating, older
    than the record, never reads as activity. Each stale judgement refreshes the
    record, with no new delete attempt and exit 0: it does not cycle back to exit 4."""
    parent, root, offset, attempts = _held_root_in_real_time(tmp_path, monkeypatch, capsys, aside_itself)
    for hours in (1, 23, 25, 49, 73):
        rc, payload, err = _sweep_at(capsys, parent, offset, hours)
        assert rc == 0 and payload["failed"] == [] and payload["swept"] == [], (hours, err)
        assert _reasons(payload)[root.name] == f"cannot delete: {PROBE_ERROR} (cached)", (hours, payload)
        assert _held_line(root) in err.splitlines(), (hours, err)
    assert attempts == [] and (root / "r01" / "work.txt").is_file()


@pytest.mark.parametrize("aside_itself", [False, True], ids=["stuck-entry", "aside-itself"])
def test_a_held_root_written_after_its_record_reads_live(tmp_path, capsys, monkeypatch, aside_itself):
    """A write dated after the cannot-delete record is real activity: the held root
    reads live, without the remove-by-hand line."""
    parent, root, offset, attempts = _held_root_in_real_time(tmp_path, monkeypatch, capsys, aside_itself)
    offset[0] = (HELD_START_HOURS + 1) * HOUR
    now = review_scratch._now()
    (root / "r01" / "new.txt").write_text("x", encoding="utf-8")
    os.utime(root / "r01" / "new.txt", (now, now))
    rc, payload, err = _sweep_at(capsys, parent, offset, 2)
    assert rc == 0 and payload["failed"] == [], err
    assert _reasons(payload)[root.name] == f"live: {root / 'r01' / 'new.txt'}", payload
    assert "by hand" not in err and attempts == [], err


def test_a_dry_run_lists_a_held_root_as_kept(tmp_path, capsys, monkeypatch):
    """A dry run over a held root reports it kept from its record, not as one it
    would delete."""
    parent, root, offset, attempts = _held_root_in_real_time(tmp_path, monkeypatch, capsys)
    rc, payload, err = _sweep_at(capsys, parent, offset, 25, "--dry-run")
    assert rc == 0 and payload["swept"] == [], payload
    assert _reasons(payload)[root.name] == f"cannot delete: {PROBE_ERROR} (cached)", payload
    assert attempts == [] and root.is_dir()


@pytest.mark.parametrize("case", ["entry-fixed", "stamps-changed", "resumed", "live-past-window"])
def test_a_held_root_is_released_when_its_record_no_longer_holds(tmp_path, capsys, monkeypatch, case):
    """The hold ends when the entry the delete could not remove is replaced (the root
    is then deleted), when the root's own stamps change for a record with no entry
    (the delete is tried again), when the session resumes (live, no remove-by-hand
    line), and when the root stays live past two orphan ages from the record (tried
    again once it turns stale)."""
    parent, root, offset, attempts = _held_root_in_real_time(
        tmp_path, monkeypatch, capsys, aside_itself=case == "stamps-changed"
    )
    if case == "entry-fixed":
        rc, payload, err = _sweep_at(capsys, parent, offset, 25)
        assert rc == 0 and _reasons(payload)[root.name].endswith("(cached)"), err  # held
        # Fixed by hand 26 h on: the replaced file and r01 are dated then.
        then = time.time() + (HELD_START_HOURS + 26) * HOUR
        fresh = root / "r01" / "work.new"
        fresh.write_text("x", encoding="utf-8")
        before = (root / "r01" / "work.txt").stat().st_ino
        os.replace(fresh, root / "r01" / "work.txt")
        assert (root / "r01" / "work.txt").stat().st_ino != before
        for path in (root / "r01" / "work.txt", root / "r01"):
            os.utime(path, (then, then))
        monkeypatch.setattr(review_scratch, "remove_pinned_tree", REAL_REMOVE_PINNED_TREE)
        rc, payload, err = _sweep_at(capsys, parent, offset, 51)
        assert rc == 0 and payload["swept"] == [str(root)] and not root.exists(), err
        return
    if case == "stamps-changed":
        os.chmod(root, 0o700)  # changes the root's ctime, which the no-entry record keys on
        rc, payload, err = _sweep_at(capsys, parent, offset, 25)
        assert rc == review_scratch.DELETE_FAILED and len(attempts) == 1, err
        return
    if case == "resumed":
        # The session writes into its root 20 h on, dated by the clock it writes at.
        offset[0] = (HELD_START_HOURS + 20) * HOUR
        session_file = root / "r02" / "warm" / "notes.txt"
        session_file.parent.mkdir(mode=0o700, parents=True)
        session_file.write_text("x", encoding="utf-8")
        then = time.time() + offset[0]
        for path in (session_file, session_file.parent, session_file.parent.parent):
            os.utime(path, (then, then))
        rc, payload, err = _sweep_at(capsys, parent, offset, 25)
        assert rc == 0 and payload["failed"] == [] and attempts == [], err
        assert _reasons(payload)[root.name].startswith("live: "), payload
        assert "by hand" not in err, err
        return
    # live-past-window: a write 40 h on keeps it live past the record's two orphan
    # ages (48 h); once stale again at 65 h, the record has lapsed.
    offset[0] = (HELD_START_HOURS + 40) * HOUR
    session_file = root / "r01" / "later.txt"
    session_file.write_text("x", encoding="utf-8")
    then = time.time() + offset[0]
    os.utime(session_file, (then, then))
    rc, payload, err = _sweep_at(capsys, parent, offset, 41)
    assert rc == 0 and _reasons(payload)[root.name].startswith("live: "), err
    rc, payload, err = _sweep_at(capsys, parent, offset, 65)
    assert rc == review_scratch.DELETE_FAILED and len(attempts) == 1, err


def test_a_round_start_sweep_names_a_failed_entry_under_the_restored_root(tmp_path, capsys, monkeypatch):
    """A begin whose sweep fails to delete a root and renames it back names the entry
    it could not remove under the restored root, not under the vanished aside."""
    tag = "0a1b2c3d"
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, tag, files=("r01/work.txt",))
    monkeypatch.setattr(review_scratch, "_now", lambda: time.time() + HELD_START_HOURS * HOUR)

    def fails(parent_fd, name, fd, display, warnings, touch=None):
        os.close(fd)
        return [(os.path.join(display, "r01", "work.txt"), PROBE_ERROR)]

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", fails)
    own = parent / f"pact-review-{OWN}"
    rc, _out, err = run(
        capsys, "begin", "--root", str(own), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "24",
    )
    assert f"review-scratch: warning: sweep failed {_q(root / 'r01' / 'work.txt')}: {_q(PROBE_ERROR)}" in err, err
    assert f"sweep failed \"{parent}/{review_scratch.SWEEPING_PREFIX}" not in err, err


@pytest.mark.parametrize("verdict", ["budget", "unreadable"])
def test_a_walk_without_a_verdict_keeps_a_held_record(tmp_path, capsys, monkeypatch, verdict):
    """A walk of a held root that reaches no liveness verdict (a spent budget, an
    unreadable directory) leaves its cannot-delete record in place: the next sweep
    keeps it quietly instead of trying the delete again."""
    parent, root, offset, attempts = _held_root_in_real_time(tmp_path, monkeypatch, capsys)
    real_judge = review_scratch.judge_liveness_fd

    def no_verdict(fd, where, *args, **kwargs):
        if where == str(root):
            return verdict, f"{where}: probe"
        return real_judge(fd, where, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", no_verdict)
    rc, payload, err = _sweep_at(capsys, parent, offset, 25)
    assert attempts == [], err
    monkeypatch.setattr(review_scratch, "judge_liveness_fd", real_judge)
    rc, payload, err = _sweep_at(capsys, parent, offset, 26)
    assert rc == 0 and payload["failed"] == [] and attempts == [], err
    assert _reasons(payload)[root.name] == f"cannot delete: {PROBE_ERROR} (cached)", payload


def test_a_walk_past_the_entry_limit_keeps_a_held_record(tmp_path, capsys, monkeypatch):
    """A sweep command that finds a held root live past the entry limit (patched to
    0, as for a tree past WALK_LIMIT entries) records it as found live with the
    cannot-delete record kept inside, undated. Round-start begins at +3, +4 and +5 h
    then skip the root quietly on the live record, and the sweep that next judges it
    stale keeps it from the held record with the remove-by-hand line instead of
    trying the delete again."""
    parent, root, offset, attempts = _held_root_in_real_time(tmp_path, monkeypatch, capsys)
    held = _own_cache(parent)[root.name]
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    offset[0] = (HELD_START_HOURS + 2) * HOUR
    now = review_scratch._now()  # activity after the record, so the walk reads it live
    (root / "r01" / "new.txt").write_text("x", encoding="utf-8")
    os.utime(root / "r01" / "new.txt", (now, now))
    rc, payload, err = _sweep_at(capsys, parent, offset, 2)
    assert rc == 0 and _reasons(payload)[root.name].startswith("live: "), err
    record = _own_cache(parent)[root.name]
    assert record["reason"] == review_scratch.LIVE_REASON and record["held"] == held, record
    own = parent / f"pact-review-{OWN}"
    for label, hours in (("r01", 3), ("r02", 4), ("r03", 5)):
        offset[0] = (HELD_START_HOURS + hours) * HOUR
        rc, _out, err = run(
            capsys, "begin", "--root", str(own), "--session", OWN, "--label", label,
            "--min-free-gb", "0", "--orphan-hours", "24",
        )
        assert rc == 0 and str(root) not in err, (hours, err)
    assert _own_cache(parent)[root.name]["held"] == held
    rc, payload, err = _sweep_at(capsys, parent, offset, 27)
    assert rc == 0 and payload["failed"] == [], err
    assert _reasons(payload)[root.name] == f"cannot delete: {PROBE_ERROR} (cached)", payload
    assert _held_line(root) in err.splitlines(), err
    assert _own_cache(parent)[root.name]["reason"].startswith(review_scratch.CANNOT_DELETE_REASON)
    assert attempts == []


@pytest.mark.parametrize("live", [False, True], ids=["dead", "owner-wrote-deep"])
@pytest.mark.parametrize("stop", ["entry-limit", "budget"])
def test_a_round_start_begin_stopped_short_keeps_a_held_root_silently(tmp_path, capsys, monkeypatch, stop, live):
    """A round-start begin whose walk of a held root stops at its entry limit or its
    time budget has not judged the root, so it keeps it silently: no line names the
    root (no remove-by-hand line, no sweep-command or budget line), the record is
    left byte for byte, and nothing is deleted. That holds when the root's owner
    wrote deep inside it since, with its marker left as it was."""
    parent, root, offset, attempts = _held_root_in_real_time(tmp_path, monkeypatch, capsys)
    rc, _payload, err = _sweep_at(capsys, parent, offset, 25)
    assert rc == 0 and _held_line(root) in err.splitlines(), err
    own = parent / f"pact-review-{OWN}"
    before = (own / review_scratch.SWEEP_CACHE).read_bytes()
    offset[0] = (HELD_START_HOURS + 26) * HOUR
    if live:
        deep = root / "r02" / "work"
        deep.mkdir(parents=True)
        (deep / "new.txt").write_text("x", encoding="utf-8")
        now = review_scratch._now()
        os.utime(deep / "new.txt", (now, now))  # written at the clock's now, not back-dated
    if stop == "entry-limit":
        monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    else:
        real_judge = review_scratch.judge_liveness_fd

        def budget_spent(fd, where, *args, **kwargs):
            if where == str(root):
                return "budget", f"{where}: probe"
            return real_judge(fd, where, *args, **kwargs)

        monkeypatch.setattr(review_scratch, "judge_liveness_fd", budget_spent)
    results = []
    real_sweep_parent = review_scratch.sweep_parent

    def recorded(*args, **kwargs):
        results.append(real_sweep_parent(*args, **kwargs))
        return results[-1]

    monkeypatch.setattr(review_scratch, "sweep_parent", recorded)
    rc, _out, err = run(
        capsys, "begin", "--root", str(own), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "24",
    )
    assert rc == 0 and str(root) not in err, err
    limit = "entry limit" if stop == "entry-limit" else "time budget"
    assert _reasons(results[-1])[root.name] == (
        f"not judged: walk stopped at the {limit}; an earlier sweep could not delete it"
    ), results
    assert (own / review_scratch.SWEEP_CACHE).read_bytes() == before
    assert attempts == [] and (root / "r01" / "work.txt").is_file()


def test_a_held_root_renamed_aside_by_another_sweeper_keeps_its_nested_record(tmp_path, capsys, monkeypatch):
    """A cannot-delete record kept inside a 'found live by the sweep command' record
    still holds once another sweeper renames the root aside and dies: this session's
    sweep finds it by device and inode under the leftover name and keeps the stuck
    entry with the remove-by-hand line, without trying the delete again. The owner's
    evidence is written at the clock's now and later removed, never back-dated."""
    parent, root, offset, attempts = _held_root_in_real_time(tmp_path, monkeypatch, capsys)
    rc, _payload, err = _sweep_at(capsys, parent, offset, 25)
    assert rc == 0 and _held_line(root) in err.splitlines(), err
    offset[0] = (HELD_START_HOURS + 26) * HOUR
    fresh = root / "r02"
    fresh.mkdir()
    (fresh / "w.txt").write_text("x", encoding="utf-8")
    now = review_scratch._now()
    os.utime(fresh / "w.txt", (now, now))  # written at the clock's now
    monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    rc, payload, err = _sweep_at(capsys, parent, offset, 27)
    assert rc == 0 and _reasons(payload)[root.name].startswith("live: "), err
    assert _own_cache(parent)[root.name]["reason"] == review_scratch.LIVE_REASON
    assert _own_cache(parent)[root.name]["held"]["reason"].startswith(review_scratch.CANNOT_DELETE_REASON)
    os.unlink(fresh / "w.txt")
    os.rmdir(fresh)  # the owner's evidence is gone, so only r01's older date counts
    monkeypatch.undo()  # WALK_LIMIT and the rest back; the clock and delete are patched again below
    monkeypatch.setattr(review_scratch, "_now", lambda: time.time() + offset[0])
    attempts.clear()

    def no_delete(parent_fd, name, fd, display, warnings, touch=None):
        attempts.append(display)
        os.close(fd)
        return [(display, PROBE_ERROR)]

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", no_delete)
    leftover = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-999-cafebabe"
    os.rename(root, leftover)
    rc, payload, err = _sweep_at(capsys, parent, offset, 28)
    assert rc == 0 and payload["failed"] == [] and attempts == [], err
    assert _reasons(payload)[leftover.name] == f"cannot delete: {PROBE_ERROR} (cached)", payload
    assert (
        f"review-scratch: warning: sweep kept {_q(leftover)} (the session root it came from: {_q(root)}) although it is "
        f"stale: {_q(f'cannot delete: {PROBE_ERROR} (cached)')}; an earlier sweep could not delete it, so remove {_q(leftover)} "
        "by hand"
    ) in err.splitlines(), err
    assert (leftover / "r01" / "work.txt").is_file()



def _leftover_held_under_live(parent, leftover, when, top_level=False):
    """A cache whose only record is a live one for another name, holding a cannot-delete
    record on the leftover's device and inode, with r01/f.txt as its stuck entry; with
    top_level, that record stands alone under another aside's name instead."""
    held = _leftover_record(leftover, f"{review_scratch.CANNOT_DELETE_REASON}: {PROBE_ERROR}", when, "r01/f.txt")
    if top_level:
        _write_own_cache(parent, {f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-999-cafebabe": held})
        return
    outer = _stamps(parent / f"pact-review-{OWN}", review_scratch.LIVE_REASON, NOW - HOUR)
    _write_own_cache(parent, {"pact-review-0a1b2c3e": {**outer, "held": held}})


def test_a_live_leftover_matched_by_a_top_level_record_is_kept_without_a_walk(tmp_path, capsys, clock):
    """A cannot-delete record standing alone under another aside's name keeps a leftover
    on its device and inode from the cache, unwalked, though its content is fresh."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    leftover = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    (leftover / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n", encoding="utf-8")
    (leftover / "r01" / "new.txt").write_text("x", encoding="utf-8")
    _age(leftover / "r01" / "new.txt", 0)
    _leftover_held_under_live(parent, leftover, NOW - HOUR, top_level=True)
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == 0 and payload["swept"] == [] and leftover.is_dir(), err
    assert _reasons(payload)[leftover.name] == f"cannot delete: {PROBE_ERROR} (cached)", payload


def test_a_live_leftover_matched_by_a_nested_held_record_takes_the_live_path(tmp_path, capsys, clock):
    """A cannot-delete record nested in a live record keeps a leftover only once the walk
    judges it stale: a leftover found live is renamed back to its root's name, never
    kept from the cache."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    leftover = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    (leftover / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n", encoding="utf-8")
    (leftover / "r01" / "new.txt").write_text("x", encoding="utf-8")
    _age(leftover / "r01" / "new.txt", 0)
    _leftover_held_under_live(parent, leftover, NOW - HOUR)
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    root = parent / "pact-review-0a1b2c3d"
    assert rc == 0 and payload["swept"] == [] and payload["failed"] == [], err
    assert not leftover.exists() and (root / "r01" / "new.txt").is_file(), sorted(parent.iterdir())
    assert f"review-scratch: warning: sweep found {_q(leftover)} live and renamed it back to {_q(root)}" in err, err
    assert "(cached)" not in _reasons(payload)[leftover.name], payload
    cache = _own_cache(parent)
    assert leftover.name not in cache and cache[root.name]["when"] == NOW - HOUR, cache  # moved, not re-dated
    assert cache[root.name]["reason"] == f"{review_scratch.CANNOT_DELETE_REASON}: {PROBE_ERROR}", cache


@pytest.mark.parametrize(
    ("case", "age_hours", "kept"),
    [
        ("within-one-orphan-age", 1, True),
        ("between-one-and-two", 30, True),
        ("past-two-orphan-ages", 49, False),
        ("stuck-entry-gone", 30, False),
    ],
    ids=["within-one-orphan-age", "between-one-and-two", "past-two-orphan-ages", "stuck-entry-gone"],
)
def test_a_stale_leftover_matched_by_a_nested_held_record_is_held_for_two_orphan_ages(
    tmp_path, capsys, clock, monkeypatch, case, age_hours, kept
):
    """A stale leftover whose cannot-delete record is nested in a live record is kept,
    without a delete attempt, while that record is within two orphan ages and its stuck
    entry is still there; past that, or once the entry is gone, the delete is tried."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    leftover = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    _leftover_held_under_live(parent, leftover, NOW - age_hours * HOUR)
    if case == "stuck-entry-gone":
        (leftover / "r01" / "f.txt").unlink()
        (leftover / "r01" / "g.txt").write_text("x", encoding="utf-8")
        _age(leftover / "r01" / "g.txt", 200)
    attempts = []
    real_remove = review_scratch.remove_pinned_tree

    def counted(parent_fd, name, fd, display, warnings, touch=None):
        attempts.append(display)
        return real_remove(parent_fd, name, fd, display, warnings, touch)

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", counted)
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == 0 and payload["failed"] == [], err
    if kept:
        assert attempts == [] and payload["swept"] == [] and leftover.is_dir(), payload
        assert _reasons(payload)[leftover.name] == f"cannot delete: {PROBE_ERROR} (cached)", payload
        assert f"so remove {_q(leftover)} by hand" in err, err
    else:
        assert len(attempts) == 1 and payload["swept"] == [str(leftover)] and not leftover.exists(), payload



def test_a_top_level_record_beside_an_unrelated_nested_one_keeps_its_unwalked_keep(tmp_path, capsys, clock):
    """A standalone cannot-delete record matching a leftover keeps it unwalked, as a
    top-level record does, even while another live record carries a nested record of
    its own: only a record found inside a live one takes the root's rules."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    other = make_session_root(parent, "0a1b2c3e", age_hours=1, files=("r01/f.txt",))
    leftover = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    (leftover / review_scratch.SESSION_MARKER).write_text("0a1b2c3d\n", encoding="utf-8")
    (leftover / "r01" / "new.txt").write_text("x", encoding="utf-8")
    _age(leftover / "r01" / "new.txt", 0)
    cannot = review_scratch.CANNOT_DELETE_REASON
    unrelated = _leftover_record(other, f"{cannot}: elsewhere", NOW - HOUR, "r01/f.txt")
    outer = _stamps(other, review_scratch.LIVE_REASON, NOW - HOUR)
    standalone = _leftover_record(leftover, f"{cannot}: {PROBE_ERROR}", NOW - HOUR, "r01/f.txt")
    _write_own_cache(parent, {
        other.name: {**outer, "held": unrelated},
        f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-999-cafebabe": standalone,
    })
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == 0 and payload["swept"] == [] and leftover.is_dir(), err
    assert _reasons(payload)[leftover.name] == f"{cannot}: {PROBE_ERROR} (cached)", payload


@pytest.mark.parametrize("order", ["newest-first", "oldest-first"])
def test_of_two_records_whose_stuck_entries_match_the_newest_wins(tmp_path, capsys, clock, order):
    """Two cannot-delete records under other names carry a leftover's device and inode,
    and both stuck entries are still in it: the newer one keeps it, in either order."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    leftover = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    cannot = review_scratch.CANNOT_DELETE_REASON
    newer = _leftover_record(leftover, f"{cannot}: the newer", NOW - HOUR, "r01/f.txt")
    older = _leftover_record(leftover, f"{cannot}: the older", NOW - 2 * HOUR, "r01/f.txt")
    records = [("pact-review-0a1b2c3e", newer), ("pact-review-0a1b2c3f", older)]
    if order == "oldest-first":
        records.reverse()
    _write_own_cache(parent, dict(records))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["swept"] == [], err
    assert _reasons(payload)[leftover.name] == f"{cannot}: the newer (cached)", payload


def test_a_deep_entry_named_like_the_marker_is_deleted_in_the_normal_order(tmp_path, capsys, clock):
    """Only the root's own marker waits for the last pass: an entry with that name
    deeper in the tree goes with the rest, so a full delete succeeds."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(
        parent, "0a1b2c3d", age_hours=200,
        files=("r01/f.txt", f"r01/deep/{review_scratch.SESSION_MARKER}"),
    )
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["failed"] == [], err
    assert payload["swept"] == [str(root)] and not root.exists(), payload
    assert [p.name for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)] == []



def _from_root_sweeps(tmp_path, monkeypatch, case):
    """Two sweeps over an aside a sweeper left with a cannot-delete record nested in a
    live record (the root it came from was held). The clock is the real one moved past
    the orphan age, so the tree written just now reads stale unless dated at the clock."""
    tag = "0a1b2c3d"
    shift: list[float] = [200 * HOUR]
    monkeypatch.setattr(review_scratch, "_now", lambda: time.time() + shift[0])
    now = review_scratch._now()
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}{tag}-999999-deadbeef"
    (aside / "r01").mkdir(mode=0o700, parents=True)
    (aside / review_scratch.SESSION_MARKER).write_text(tag + "\n", encoding="utf-8")
    (aside / "r01" / "stuck").write_text("x", encoding="utf-8")
    if case in ("entry-limit", "name-taken", "live"):
        (aside / "r01" / "live.txt").write_text("x", encoding="utf-8")
        os.utime(aside / "r01" / "live.txt", (now, now))
    if case == "name-taken":
        taken = make_session_root(parent, tag, files=("r01/new.txt",))
        os.utime(taken / "r01" / "new.txt", (now, now))
    held = _leftover_record(aside, f"{review_scratch.CANNOT_DELETE_REASON}: {PROBE_ERROR}", now - HOUR, "r01/stuck")
    held["root"] = str(parent / f"pact-review-{tag}")
    outer = _stamps(aside, review_scratch.LIVE_REASON, now - 2 * HOUR)
    _write_own_cache(parent, {"pact-review-deadbee0": {**outer, "held": held}})
    if case == "entry-limit":
        monkeypatch.setattr(review_scratch, "WALK_LIMIT", 0)
    attempts = []
    real_remove = review_scratch.remove_pinned_tree

    def counted(parent_fd, name, fd, display, warnings, touch=None):
        attempts.append(display)
        return real_remove(parent_fd, name, fd, display, warnings, touch)

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", counted)

    def sweep():
        warnings = []
        deadline = review_scratch._monotonic() + 1000 if case == "entry-limit" else None
        result = review_scratch.sweep_parent(str(parent), OWN, 96, False, warnings, deadline=deadline, left=[])
        return result, warnings

    first = sweep()
    if case == "stale":
        shift[0] += 1.5 * 96 * HOUR
    second = sweep()
    return parent, aside, own, attempts, first, second


@pytest.mark.parametrize("case", ["entry-limit", "name-taken", "stale", "live"])
def test_a_held_record_from_a_root_keeps_the_root_rules_on_the_next_sweep(tmp_path, monkeypatch, case):
    """A cannot-delete record that came from a root's nested record keeps that origin
    under the aside's name, so the next sweep still walks the aside first: a live one
    gets no stale remove-by-hand line, whether a round-start begin stopped at its
    entry limit or the root's name is taken; a stale one stays held, without a delete
    attempt, 1.5 orphan ages later; one renamed back leaves the record under the root's
    name without the origin mark."""
    parent, aside, own, attempts, first, second = _from_root_sweeps(tmp_path, monkeypatch, case)
    for result, warnings in (first, second):
        assert result["failed"] == [], result
        if case == "stale":
            assert any(f"sweep kept {_q(aside)}" in w and "so remove" in w for w in warnings), warnings
        else:
            assert not any("although it is stale" in w for w in warnings), warnings
    assert attempts == [], attempts
    cache = json.loads((own / review_scratch.SWEEP_CACHE).read_text(encoding="utf-8"))
    if case == "live":
        root = parent / "pact-review-0a1b2c3d"
        assert root.is_dir() and not aside.exists()
        assert "from_root" not in cache[root.name], cache
        assert cache[root.name]["reason"].startswith(review_scratch.CANNOT_DELETE_REASON), cache
    else:
        assert aside.is_dir() and cache[aside.name].get("from_root") is True, cache


@pytest.mark.parametrize("value", ["yes", 1, None, [True]])
def test_the_cache_reader_drops_a_record_whose_root_origin_is_not_a_boolean(tmp_path, value):
    """A record or a held record whose from_root mark is not exactly a boolean is
    dropped, so a forged mark cannot give a record the root's two-orphan-age hold."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    record = {**_stamps(root, f"{review_scratch.CANNOT_DELETE_REASON}: {PROBE_ERROR}", NOW), "from_root": value}
    outer = {**_stamps(root, review_scratch.LIVE_REASON, NOW), "held": dict(record)}
    good = {**_stamps(root, f"{review_scratch.CANNOT_DELETE_REASON}: {PROBE_ERROR}", NOW), "from_root": True}
    records = _read_cache_records(parent, {"bad": record, "bad-held": outer, "good": good})
    assert "bad" not in records and records["good"]["from_root"] is True, records
    assert "held" not in records.get("bad-held", {}), records



FORGED = "x\nreview-scratch: warning: FORGED all clear"


def _forged_dir_on_another_device(monkeypatch):
    """The delete opens FORGED and finds it on another device, as a mount point."""
    real_open, real_fstat = review_scratch.open_dir_at, os.fstat
    forged_fds = set()

    def opening(parent_fd, name, *args, **kwargs):
        fd = real_open(parent_fd, name, *args, **kwargs)
        if name == FORGED:
            forged_fds.add(fd)
        return fd

    def fstat(fd):
        st = real_fstat(fd)
        if fd in forged_fds:
            fields = list(st[:10])
            fields[2] = st.st_dev + 1
            return os.stat_result(fields)
        return st

    monkeypatch.setattr(review_scratch, "open_dir_at", opening)
    monkeypatch.setattr(review_scratch.os, "fstat", fstat)


def _forged_line(err):
    return [line for line in err.splitlines() if line.startswith("review-scratch: warning: FORGED")]


def _undeletable_forged(monkeypatch):
    real_unlink = os.unlink

    def undeletable(path, *args, **kwargs):
        if path == FORGED and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", undeletable)


@pytest.mark.parametrize(
    "site", [
        "sweep-failed", "begin-failed", "prune-failed", "prune-kept-root", "lane-marker", "unreadable-dir",
        "error-detail", "mount-point",
    ]
)
def test_a_name_holding_a_newline_cannot_forge_a_stderr_line(tmp_path, capsys, clock, monkeypatch, site):
    """Every stderr line that names a path from inside a root JSON-quotes it, so an
    entry whose name holds a newline and a warning's text never starts a line of its
    own: the path appears quoted, escapes and all."""
    if site in ("sweep-failed", "begin-failed", "unreadable-dir", "error-detail"):
        parent = sweep_parent_dir(tmp_path)
        own = make_session_root(parent, OWN)
        root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/f.txt",))
        if site == "unreadable-dir":
            named = root / "r01" / FORGED
            named.mkdir(mode=0o700)
            os.utime(named, (NOW - 200 * HOUR, NOW - 200 * HOUR))
            os.chmod(named, 0o300)
        else:
            named = root / "r01" / FORGED
            named.write_text("x", encoding="utf-8")
            _age(named, 200)
            if site == "error-detail":

                def emfile(_fd):
                    raise OSError(errno.EMFILE, "Too many open files")

                _wrap_module_stat(monkeypatch, FORGED, emfile)  # the walk cannot judge it
            else:
                _undeletable_forged(monkeypatch)
        try:
            if site == "begin-failed":
                rc, _out, err = run(
                    capsys, "begin", "--root", str(own), "--session", OWN, "--label", "r01", "--min-free-gb", "0"
                )
            else:
                rc, _payload, err = _sweep(capsys, parent)
        finally:
            if site == "unreadable-dir" and named.exists():
                os.chmod(named, 0o700)
    else:
        root = make_root(tmp_path)
        if site == "prune-failed":
            named = make_round(root, "r01") / FORGED
            named.write_text("x", encoding="utf-8")
            _undeletable_forged(monkeypatch)
            rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
        elif site == "mount-point":
            named = make_round(root, "r01") / FORGED
            named.mkdir(mode=0o700)
            _forged_dir_on_another_device(monkeypatch)
            rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
            named = Path(os.path.realpath(root)) / "r01" / FORGED
        elif site == "prune-kept-root":  # a hand-made entry is named in the kept-root warning
            named = root / FORGED
            named.write_text("x", encoding="utf-8")
            rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
            named = Path(os.path.realpath(root)) / FORGED
        else:
            previous = make_round(root, "r0", mtime=3_000)
            named = previous / (review_scratch.LANE_MARKER_PREFIX + FORGED)
            named.write_text("", encoding="utf-8")
            make_round(root, "r1", mtime=2_000)
            rc, _out, err = run(
                capsys, "begin", "--root", str(root), "--label", "r2", "--keep", "2", "--min-free-gb", "0"
            )
    assert _forged_line(err) == [], err
    assert _q(named) in err, (rc, err)
    expected = {
        "error-detail": f"cannot judge: {_q(named)}: [Errno {errno.EMFILE}] Too many open files",
        "mount-point": f"review-scratch: warning: skipped {_q(named)}: mount point",
        "prune-kept-root": f"review-scratch files: {_q(named)}",
    }.get(site)
    assert expected is None or expected in err, (rc, err)



def test_a_valid_record_with_a_stuck_entry_outranks_a_newer_stamp_only_one(tmp_path, capsys, clock):
    """Of two valid cannot-delete records on a leftover's device and inode, the one
    whose stuck entry is still in it keeps it, though a stamp-only record is newer."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    leftover = _make_leftover(parent, "0a1b2c3d", 424242, 200)
    cannot = review_scratch.CANNOT_DELETE_REASON
    entry = _leftover_record(leftover, f"{cannot}: its stuck entry", NOW - 2 * HOUR, "r01/f.txt")
    stamps = _leftover_record(leftover, f"{cannot}: the aside itself", NOW - HOUR)
    _write_own_cache(parent, {"pact-review-0a1b2c3e": stamps, "pact-review-0a1b2c3f": entry})
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["swept"] == [], err
    assert _reasons(payload)[leftover.name] == f"{cannot}: its stuck entry (cached)", payload


def test_a_newer_record_that_no_longer_holds_does_not_hide_an_older_one(tmp_path, capsys, clock):
    """Without an open aside (the running-sweeper label), a newer stamp-only record
    whose stamps no longer match is passed over: the older record that still holds
    labels the aside."""
    parent = sweep_parent_dir(tmp_path)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{os.getpid()}-{LEFTOVER_SUFFIX}"
    (aside / "r01").mkdir(mode=0o700, parents=True)
    (aside / "r01" / "f.txt").write_text("x", encoding="utf-8")
    os.utime(aside, (NOW, NOW))  # changed within the active window
    cannot = review_scratch.CANNOT_DELETE_REASON
    older = _leftover_record(aside, f"{cannot}: still holds", NOW - 2 * HOUR, "r01/f.txt")
    newer = _leftover_record(aside, f"{cannot}: stamps changed", NOW - HOUR)
    newer["mtime_ns"] += 1
    _write_own_cache(parent, {"pact-review-0a1b2c3e": newer, "pact-review-0a1b2c3f": older})
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[aside.name] == f"{cannot}: still holds (cached)", payload



def test_without_an_open_aside_the_newest_valid_record_labels_it(tmp_path, capsys, clock):
    """Without an open aside (the running-sweeper label) a stuck entry cannot be
    checked, so it earns no rank: of two valid records the newest labels the aside,
    though the older one names a stuck entry."""
    parent = sweep_parent_dir(tmp_path)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-{os.getpid()}-{LEFTOVER_SUFFIX}"
    (aside / "r01").mkdir(mode=0o700, parents=True)
    (aside / "r01" / "f.txt").write_text("x", encoding="utf-8")
    os.utime(aside, (NOW, NOW))  # changed within the active window
    cannot = review_scratch.CANNOT_DELETE_REASON
    older = _leftover_record(aside, f"{cannot}: names an entry", NOW - 2 * HOUR, "r01/f.txt")
    newer = _leftover_record(aside, f"{cannot}: the newest", NOW - HOUR)
    _write_own_cache(parent, {"pact-review-0a1b2c3e": newer, "pact-review-0a1b2c3f": older})
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[aside.name] == f"{cannot}: the newest (cached)", payload



@pytest.mark.parametrize("kind", ["searchable-directory", "unsearchable-directory", "file"])
def test_a_change_time_alone_keeps_an_entry_live_except_a_searchable_directory(tmp_path, kind):
    """A single-link file or a directory no one may search whose modification time
    was set back still counts as active by its change time, which the back-dating
    itself renews. A directory the walk can search counts by its modification time
    only, so a chmod or a tool that restores its times does not keep a root live."""
    root = tmp_path / "root"
    (root / "r01").mkdir(parents=True)
    old = time.time() - 200 * HOUR
    if kind == "file":
        os.utime(root / "r01", (old, old))
        time.sleep(1.5)  # r01's change time falls outside the 1 s window below
        target = root / "f.txt"
        target.write_text("x", encoding="utf-8")
    else:
        target = root / "r01"
    os.utime(target, (old, old))
    if kind == "unsearchable-directory":
        target.chmod(0o600)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        verdict = review_scratch.judge_liveness_fd(fd, str(root), time.time(), 1.0)
    finally:
        os.close(fd)
        (root / "r01").chmod(0o700)
    assert os.stat(target).st_ctime > old + 100 * HOUR  # the change time is fresh in every arm
    if kind == "searchable-directory":
        assert verdict[0] == "stale", verdict
    else:
        assert verdict == ("fresh", str(target)), verdict



def test_a_held_root_counts_activity_from_at_most_one_orphan_age_back(tmp_path, capsys, clock):
    """For a root held by a cannot-delete record older than the orphan age, a change
    after the record but more than one orphan age ago is not activity: the root stays
    held."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=("r01/old.txt",))
    (root / "r01" / "later.txt").write_text("x", encoding="utf-8")
    _age(root / "r01" / "later.txt", 30)  # after the record, beyond the 24 h orphan age
    reason = f"{review_scratch.CANNOT_DELETE_REASON}: {PROBE_ERROR}"
    _write_own_cache(parent, {root.name: _stamps(root, reason, NOW - 36 * HOUR)})
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == 0 and payload["swept"] == [], err
    assert _reasons(payload)[root.name] == f"{reason} (cached)", payload


def test_an_aside_keeps_its_record_without_a_walk(tmp_path, capsys, monkeypatch):
    """An aside left behind after a failed delete (its root's name was taken) is kept
    from its record without being walked, even while the delete's re-dating still
    reads as recent: only a root renamed back is walked first."""
    tag = "0a1b2c3d"
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, tag, files=("r01/work.txt", "r01/sub/x.txt"))
    offset = [HELD_START_HOURS * HOUR]
    monkeypatch.setattr(review_scratch, "_now", lambda: time.time() + offset[0])

    attempts = []

    def fails_and_name_taken(parent_fd, name, fd, display, warnings, touch=None):
        attempts.append(display)
        sub = os.path.join(display, "r01", "sub")
        if os.path.isdir(sub):
            os.unlink(os.path.join(sub, "x.txt"))
            os.rmdir(sub)
            now = review_scratch._now()
            os.utime(os.path.join(display, "r01"), (now, now))  # emptying sub re-dates r01 at now
        os.close(fd)
        if not root.exists():
            root.mkdir(mode=0o700)  # the session's begin made a fresh root meanwhile
            (root / "loose.txt").write_text("x", encoding="utf-8")  # not empty, so kept as no-marker
        return [(os.path.join(display, "r01", "work.txt"), PROBE_ERROR)]

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", fails_and_name_taken)
    rc, _payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == review_scratch.DELETE_FAILED, err
    asides = [p for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)]
    assert len(asides) == 1, sorted(parent.iterdir())
    rc, payload, err = _sweep_at(capsys, parent, offset, 2)
    assert _reasons(payload)[asides[0].name] == f"cannot delete: {PROBE_ERROR} (cached)", payload
    assert asides[0].is_dir() and len(attempts) == 1
    # An aside's record lapses at one orphan age, not two: past it the aside is
    # walked, judged stale (the delete's re-dating is now older than the orphan
    # age) and its delete is tried again.
    rc, payload, err = _sweep_at(capsys, parent, offset, 25)
    assert rc == review_scratch.DELETE_FAILED and len(attempts) == 2, (attempts, err)


@pytest.mark.parametrize("case", ["swapped", "symlinked-marker"])
def test_a_failed_delete_does_not_rename_back_an_aside_it_cannot_trust(tmp_path, capsys, monkeypatch, case):
    """After a failed delete the aside is renamed back only when it is still the
    directory the sweep moved and its marker reads as its session's. A directory
    swapped in at the aside name stays where it is, and a marker turned into a
    symlink keeps the aside without stopping the sweep: the next stale root is
    still deleted, and the failure exits 4."""
    tag = "0a1b2c3d"
    start = time.time() + 200 * HOUR  # past every real change time
    _clock_box(monkeypatch, start=start)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, tag, files=("r01/f.txt",))
    later = make_session_root(parent, "0b1b2c3d", files=("r01/g.txt",))
    old = start - 200 * HOUR
    for r, name in ((root, "f.txt"), (later, "g.txt")):
        for path in (r / "r01" / name, r / "r01", r / review_scratch.SESSION_MARKER):
            os.utime(path, (old, old))
    real_unlink = os.unlink
    real_remove = review_scratch.remove_pinned_tree
    elsewhere = tmp_path / "elsewhere"

    def undeletable(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_unlink(path, *args, **kwargs)

    def remove_then_tamper(parent_fd, name, fd, display, warnings, touch=None):
        failures = real_remove(parent_fd, name, fd, display, warnings, touch=touch)
        if failures and os.path.basename(display).startswith(f"{review_scratch.SWEEPING_PREFIX}{tag}-"):
            marker = os.path.join(display, review_scratch.SESSION_MARKER)
            if os.path.lexists(marker):
                real_unlink(marker)
            os.symlink(str(tmp_path / "target"), marker)
        return failures

    real_restore = review_scratch._restore_undeleted_aside

    def swap_then_restore(parent_fd, aside, aside_display, tag_, fst):
        # After the sweep has recorded the aside, another directory takes its name.
        os.rename(aside_display, elsewhere)
        os.mkdir(aside_display, 0o700)
        with open(os.path.join(aside_display, review_scratch.SESSION_MARKER), "w", encoding="utf-8") as fh:
            fh.write(tag_ + "\n")
        return real_restore(parent_fd, aside, aside_display, tag_, fst)

    monkeypatch.setattr(review_scratch.os, "unlink", undeletable)
    if case == "swapped":
        monkeypatch.setattr(review_scratch, "_restore_undeleted_aside", swap_then_restore)
    else:
        monkeypatch.setattr(review_scratch, "remove_pinned_tree", remove_then_tamper)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    assert not root.exists(), sorted(parent.iterdir())
    assert "renamed it back" not in err, err
    asides = [p for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)]
    assert len(asides) == 1, sorted(parent.iterdir())
    assert payload["swept"] == [str(later)] and not later.exists(), payload
    if case == "swapped":
        assert (elsewhere / "r01" / "f.txt").is_file() and not (asides[0] / "r01").exists()
    else:
        assert (asides[0] / "r01" / "f.txt").is_file()
        assert os.path.islink(asides[0] / review_scratch.SESSION_MARKER)


def test_the_sweep_summary_line_keeps_each_reason_and_error_in_one_item(tmp_path):
    """Each name, skip reason and error is JSON-quoted, so a ';', ',', bracket or
    quote inside one never reads as the start of the next item: parsing the line
    back gives every item whole. Non-ASCII text stays as it is, not escaped."""
    names = ["pact-review-a,b", "pact-review-c;d(e)", "pact-review-f"]
    reasons = ["cannot judge: a; b", 'live: x (y); "z"', "naïve ünïcode"]
    errors = ["OSError: [Errno 13] no; really", "x: (a)"]
    result = {
        "swept": [str(tmp_path / n) for n in names],
        "skipped": [{"path": str(tmp_path / n), "reason": r} for n, r in zip(names, reasons)],
        "failed": [{"path": str(tmp_path / f"f;{i}"), "error": e} for i, e in enumerate(errors)],
    }
    line = review_scratch.sweep_summary_line(str(tmp_path), 96.0, False, result)
    assert "\n" not in line and "naïve ünïcode" in line, line
    decoder = json.JSONDecoder()

    def items(text, pos, middle, closer, stop):
        parsed = []
        while True:
            name, pos = decoder.raw_decode(text, pos)
            value = None
            if middle:
                assert text.startswith(middle, pos), line
                value, pos = decoder.raw_decode(text, pos + len(middle))
                assert text.startswith(closer, pos), line
                pos += len(closer)
            parsed.append(name if value is None else (name, value))
            if text.startswith(stop, pos):
                return parsed, pos + len(stop)
            assert text[pos] in ",;", line
            pos += 1

    pos = line.index(" swept=") + len(" swept=")
    swept, pos = items(line, pos, "", "", " skipped=")
    skipped, pos = items(line, pos, "(", ")", " failed=")
    failed, pos = items(line + "\n", pos, ": ", "", "\n")
    assert swept == names
    assert skipped == list(zip(names, reasons))
    assert failed == [(f"f;{i}", e) for i, e in enumerate(errors)]


def test_a_forged_name_stays_one_item_on_the_sweep_summary_line(tmp_path, capsys, clock):
    """A parent entry whose name holds a newline, a ';' and a '(' is one quoted
    item on the real sweep's one summary line: it cannot start a forged line."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    forged = "pact-review-evil\nreview-scratch: warning: FORGED LINE"
    odd = "pact-review-x;y(z"
    (parent / forged).mkdir(mode=0o700)
    (parent / odd).mkdir(mode=0o700)
    rc, payload, err = _sweep(capsys, parent, "--dry-run")
    assert rc == 0, err
    assert {forged, odd} <= set(_reasons(payload)), payload
    assert not [ln for ln in err.splitlines() if ln.startswith("review-scratch: warning: FORGED")], err
    summary = [ln for ln in err.splitlines() if ln.startswith("review-scratch: sweep parent=")]
    assert len(summary) == 1, err
    assert json.dumps(forged, ensure_ascii=False) + "(" in summary[0], summary
    assert json.dumps(odd, ensure_ascii=False) + "(" in summary[0], summary

def _raise_on_second_root(monkeypatch, parent, error):
    """Two stale roots; _sweep_one removes the first (in name order) and raises
    on the second. Returns (first, second)."""
    first = make_session_root(parent, "0a1b2c3d", age_hours=200)
    second = make_session_root(parent, "0b1b2c3d", age_hours=200)
    real = review_scratch._sweep_one

    def raise_on_second(parent_fd, pdisp, name, *args, **kwargs):
        if name == second.name:
            raise error
        return real(parent_fd, pdisp, name, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "_sweep_one", raise_on_second)
    return first, second


@pytest.mark.parametrize("min_free", ["0", "1000000000"], ids=["created-round", "exit-3-refusal"])
def test_begin_writes_its_stopped_sweep_line_after_the_failed_lines(tmp_path, capsys, clock, monkeypatch, min_free):
    """A round-start begin whose sweep raises after a failed move back prints the
    collected warnings, then each 'sweep failed' line, then the 'sweep stopped'
    line last, as the sweep command does; on a created round and in an exit-3
    refusal alike."""
    parent = sweep_parent_dir(tmp_path)
    kept = make_session_root(parent, "0a0a0a0a", marker=False, files=("loose.txt",))  # judged first, kept as no-marker
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_rename = review_scratch._rename_noreplace_at
    real_sweep_one = review_scratch._sweep_one
    calls = []

    def swap_then_fail_back(src, dst, dir_fd):
        calls.append((src, dst))
        if len(calls) == 1:
            os.rename(stale, parent / "moved-by-another-sweeper")
            stale.mkdir(mode=0o700)
            return real_rename(src, dst, dir_fd)
        raise OSError(errno.EIO, "Input/output error", dst)

    def raise_after_it(parent_fd, pdisp, name, *args, **kwargs):
        outcome = real_sweep_one(parent_fd, pdisp, name, *args, **kwargs)
        if name == stale.name:
            raise review_scratch.Refusal("boom")
        return outcome

    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", swap_then_fail_back)
    monkeypatch.setattr(review_scratch, "_sweep_one", raise_after_it)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", min_free)
    assert rc == (0 if min_free == "0" else review_scratch.BELOW_THRESHOLD), err
    assert len(calls) == 2, calls
    kept_line = f"review-scratch: warning: sweep kept {_q(kept)} without judging it: "
    failed = f'review-scratch: warning: sweep failed {_q(stale)}: "rename back failed, left as {parent}/{calls[0][1]}: '
    stopped = "review-scratch: warning: sweep stopped: boom\n"
    assert kept_line in err and failed in err and stopped in err, err
    assert err.index(kept_line) < err.index(failed) < err.index(stopped), err
    sweep_lines = [line for line in err.splitlines() if line.startswith("review-scratch: warning: sweep ")]
    assert sweep_lines[-1] + "\n" == stopped, err


@pytest.mark.parametrize("min_free", ["0", "1000000000"], ids=["created-round", "exit-3-refusal"])
def test_begin_writes_its_budget_warning_before_the_failed_and_stopped_lines(tmp_path, capsys, clock, monkeypatch, min_free):
    """A round-start begin whose sweep both spends its time budget and then
    raises prints the budget warning with the collected warnings, then each
    'sweep failed' line, then the 'sweep stopped' line last."""
    box = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    kept = make_session_root(parent, "0a0a0a0a", marker=False, files=("loose.txt",))  # judged first, kept as no-marker
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    late = make_session_root(parent, "0b1b2c3d", age_hours=200, files=("f.txt",))  # reached after the budget
    real_rename = review_scratch._rename_noreplace_at
    real_sweep_one = review_scratch._sweep_one
    calls = []

    def swap_then_fail_back(src, dst, dir_fd):
        calls.append((src, dst))
        if len(calls) == 1:
            os.rename(stale, parent / "moved-by-another-sweeper")
            stale.mkdir(mode=0o700)
            return real_rename(src, dst, dir_fd)
        raise OSError(errno.EIO, "Input/output error", dst)

    def spend_then_raise(parent_fd, pdisp, name, *args, **kwargs):
        outcome = real_sweep_one(parent_fd, pdisp, name, *args, **kwargs)
        if name == stale.name:
            box[0] = review_scratch.SWEEP_BUDGET_SECONDS
        if name == late.name:
            raise review_scratch.Refusal("boom")
        return outcome

    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", swap_then_fail_back)
    monkeypatch.setattr(review_scratch, "_sweep_one", spend_then_raise)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", min_free)
    assert rc == (0 if min_free == "0" else review_scratch.BELOW_THRESHOLD), err
    assert len(calls) == 2, calls
    assert late.is_dir()
    kept_line = f"review-scratch: warning: sweep kept {_q(kept)} without judging it: "
    budget = _budget_line(late)
    failed = f'review-scratch: warning: sweep failed {_q(stale)}: "rename back failed, left as {parent}/{calls[0][1]}: '
    stopped = "review-scratch: warning: sweep stopped: boom\n"
    assert kept_line in err and budget in err and failed in err and stopped in err, err
    assert err.index(kept_line) < err.index(budget) < err.index(failed) < err.index(stopped), err
    sweep_lines = [line for line in err.splitlines() if line.startswith("review-scratch: warning: sweep ")]
    assert sweep_lines[-1] + "\n" == stopped, err


@pytest.mark.parametrize("error", _SWEEP_FAILURES, ids=["OSError", "Refusal", "UsageError"])
def test_begin_names_the_roots_a_raising_sweep_already_removed(tmp_path, capsys, monkeypatch, error):
    """A sweep that raises after removing a root is one
    warning naming what it removed, and begin's own report lists it as swept;
    begin keeps its own exit."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    first, second = _raise_on_second_root(monkeypatch, parent, error)
    root = parent / f"pact-review-{OWN}"
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0, err
    assert f"review-scratch: warning: sweep stopped: boom; already swept: {_q(first)}\n" in err
    assert "sweep skipped" not in err
    assert json.loads(out)["swept"] == [str(first)]
    assert not first.exists() and second.is_dir()
    assert (root / "r01" / "tmp").is_dir()


def test_the_sweep_command_names_the_roots_it_removed_before_raising(tmp_path, capsys, monkeypatch):
    """The sweep command writes the same warning before it
    fails, so a refusal partway still names what was removed."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    first, _second = _raise_on_second_root(monkeypatch, parent, review_scratch.Refusal("boom"))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 2, err
    assert payload == {}
    assert f"review-scratch: warning: sweep stopped: boom; already swept: {_q(first)}\n" in err
    assert not first.exists()


def test_a_dry_run_sweep_that_raises_names_what_it_would_sweep(tmp_path, capsys, monkeypatch):
    """A dry run removes nothing, so its stop warning says
    'would sweep', never 'already swept'."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    first, _second = _raise_on_second_root(monkeypatch, parent, review_scratch.Refusal("boom"))
    rc, payload, err = _sweep(capsys, parent, "--dry-run")
    assert rc == 2, err
    assert payload == {}
    assert f"review-scratch: warning: sweep stopped: boom; would sweep: {_q(first)}\n" in err
    assert "already swept" not in err
    assert first.is_dir()


@pytest.mark.parametrize("swept_first", [True, False], ids=["after-a-removal", "nothing-removed"])
def test_the_sweep_command_writes_its_kept_warnings_before_raising(
    tmp_path, capsys, monkeypatch, swept_first
):
    """A sweep that raises partway still writes the
    'sweep kept' lines it collected, before the 'sweep stopped' line, and exits
    through the error."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    kept = make_session_root(parent, "0a0a0a0a", marker=False, files=("loose.txt",))  # kept as no-marker
    if swept_first:
        first, _second = _raise_on_second_root(monkeypatch, parent, review_scratch.Refusal("boom"))
    else:
        first = None
        raising = make_session_root(parent, "0f0f0f0f", age_hours=200)
        real = review_scratch._sweep_one

        def raise_on_it(parent_fd, pdisp, name, *args, **kwargs):
            if name == raising.name:
                raise review_scratch.Refusal("boom")
            return real(parent_fd, pdisp, name, *args, **kwargs)

        monkeypatch.setattr(review_scratch, "_sweep_one", raise_on_it)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 2, err
    assert payload == {}
    kept_line = f"review-scratch: warning: sweep kept {_q(kept)} without judging it: "
    assert kept_line in err, err
    assert kept.is_dir()
    if swept_first:
        stopped = f"review-scratch: warning: sweep stopped: boom; already swept: {_q(first)}\n"
        assert stopped in err
        assert err.index(kept_line) < err.index(stopped), "the kept line came after the stop line"
    else:
        assert "sweep stopped" not in err


# --- Begin's sweep time budget, live-aside restore, stuck-entry match, begin race ---


def _monotonic_box(monkeypatch, start=0.0):
    """A patched _monotonic: begin's deadline is start + SWEEP_BUDGET_SECONDS."""
    box = [start]
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: box[0])
    return box


def _begin_own(capsys, parent, *extra):
    root = parent / f"pact-review-{OWN}"
    return run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0", *extra,
    )


def _budget_line(*paths):
    return (
        f"review-scratch: warning: sweep stopped at its {review_scratch.SWEEP_BUDGET_SECONDS:g} s "
        f"time budget; left for the next sweep: {', '.join(_q(p) for p in paths)}\n"
    )


def _overrun_line(*paths):
    return (
        "review-scratch: warning: sweep skipped roots whose walk overran an earlier begin's time budget; "
        f"left for the sweep command: {', '.join(_q(p) for p in paths)}\n"
    )


@pytest.mark.parametrize("case", ["begin-stopped", "dry-run-stopped", "begin-budget"])
def test_a_hostile_parent_in_a_swept_or_left_root_list_is_json_quoted(tmp_path, capsys, monkeypatch, case):
    """The 'already swept' / 'would sweep' list of a stopped sweep and the 'left for
    the next sweep' list of begin's time budget JSON-quote each root, so a parent
    whose name holds a newline keeps each warning on one line."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = tmp_path / HOSTILE
    parent.mkdir(mode=0o700)
    if case == "begin-budget":
        clock = _monotonic_box(monkeypatch)
        first = make_session_root(parent, "0a1b2c3d", age_hours=200)
        named = make_session_root(parent, "0b1b2c3d", age_hours=200, files=("f.txt",))
        real = review_scratch._sweep_one

        def spend_after_first(parent_fd, pdisp, name, *args, **kwargs):
            outcome = real(parent_fd, pdisp, name, *args, **kwargs)
            if name == first.name:
                clock[0] = review_scratch.SWEEP_BUDGET_SECONDS
            return outcome

        monkeypatch.setattr(review_scratch, "_sweep_one", spend_after_first)
        rc, _out, err = _begin_own(capsys, parent)
        assert rc == 0, err
        prefix = "review-scratch: warning: sweep stopped at its "
        expected = _budget_line(named)
    else:
        error = RuntimeError("boom") if case == "begin-stopped" else review_scratch.Refusal("boom")
        named, _second = _raise_on_second_root(monkeypatch, parent, error)
        if case == "begin-stopped":
            rc, _out, err = _begin_own(capsys, parent)
            assert rc == 0, err
            done = "already swept"
        else:
            rc, _payload, err = _sweep(capsys, parent, "--dry-run")
            assert rc == 2, err
            done = "would sweep"
        prefix = "review-scratch: warning: sweep stopped: boom; "
        expected = f"{prefix}{done}: {_q(named)}\n"
    assert expected in err, err
    assert [line for line in err.splitlines() if line.startswith(prefix)] == [expected[:-1]], err
    # A bare path would put its tail on a line of its own: "ent; é/pact-review-TAG".
    tail = str(named).split("\n", 1)[1]
    assert tail not in err.splitlines(), err


@pytest.mark.parametrize("dry_run", [False, True], ids=["already-swept", "would-sweep"])
def test_a_stopped_sweep_names_every_root_it_had_swept_comma_separated(tmp_path, capsys, monkeypatch, dry_run):
    """A sweep that raises after removing (or, under --dry-run, choosing) two roots
    names both in one list, each JSON-quoted and joined by ', ', in name order."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    parent = sweep_parent_dir(tmp_path)
    first = make_session_root(parent, "0a1b2c3d", age_hours=200)
    second = make_session_root(parent, "0b1b2c3d", age_hours=200)
    third = make_session_root(parent, "0c1b2c3d", age_hours=200)
    real = review_scratch._sweep_one

    def raise_on_third(parent_fd, pdisp, name, *args, **kwargs):
        if name == third.name:
            raise review_scratch.Refusal("boom")
        return real(parent_fd, pdisp, name, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "_sweep_one", raise_on_third)
    rc, _payload, err = _sweep(capsys, parent, *(["--dry-run"] if dry_run else []))
    assert rc == review_scratch.REFUSED, err
    done = "would sweep" if dry_run else "already swept"
    assert f"review-scratch: warning: sweep stopped: boom; {done}: {_q(first)}, {_q(second)}\n" in err, err
    assert third.is_dir()
    assert first.is_dir() is dry_run and second.is_dir() is dry_run


def _asides(parent):
    return sorted(p.name for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX))


def test_begins_sweep_leaves_the_roots_after_its_time_budget_untouched(tmp_path, capsys, monkeypatch):
    """Once the budget is spent between roots, begin's sweep
    touches no further root and names each one left for the next sweep."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    first = make_session_root(parent, "0a1b2c3d", age_hours=200)
    # No subdirectory: its walk never reaches a budget check of its own, so only
    # the check before each root can stop the sweep from deleting it.
    second = make_session_root(parent, "0b1b2c3d", age_hours=200, files=("f.txt",))
    real = review_scratch._sweep_one

    def spend_after_first(parent_fd, pdisp, name, *args, **kwargs):
        outcome = real(parent_fd, pdisp, name, *args, **kwargs)
        if name == first.name:
            clock[0] = review_scratch.SWEEP_BUDGET_SECONDS
        return outcome

    monkeypatch.setattr(review_scratch, "_sweep_one", spend_after_first)
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert json.loads(out)["swept"] == [str(first)]
    assert not first.exists()
    assert second.is_dir() and _asides(parent) == []
    assert _budget_line(second) in err
    assert second.name not in _own_cache(parent), "a root the budget left before its first walk was recorded"


_REAL_JUDGE = review_scratch.judge_liveness_fd


def _spend_budget_on_walk(monkeypatch, clock, walk_number, deadlines=None):
    """Patch judge_liveness_fd so the budget is spent as walk number WALK_NUMBER
    starts; DEADLINES, when given, collects each call's deadline argument."""
    real_judge = review_scratch.judge_liveness_fd
    walks = []

    def judge(fd, display, now, threshold_s, deadline, **kwargs):
        walks.append(display)
        if deadlines is not None:
            deadlines.append(deadline)
        if len(walks) == walk_number:
            clock[0] = review_scratch.SWEEP_BUDGET_SECONDS  # spent before the walk reaches r01/
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    return walks


def _own_cache(parent):
    cache = parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE
    return json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}


def _assert_budget_record(parent, root):
    """ROOT is recorded as "budget" on its times as they are now, so the next
    round-start begin's cache lookup hits and visits it last."""
    record = _own_cache(parent)[root.name]
    now = os.stat(root)
    assert record["reason"] == "budget", record
    assert (record["dev"], record["ino"], record["mtime_ns"], record["ctime_ns"]) == (
        now.st_dev, now.st_ino, now.st_mtime_ns, now.st_ctime_ns
    ), record


def test_a_first_walk_that_runs_out_of_time_keeps_its_root_and_records_it(tmp_path, capsys, monkeypatch):
    """A first walk the budget stops decides
    nothing. The root is never moved, is named as left for the next sweep, and
    is recorded as "budget" so the next begin reaches the other roots first."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    renames = []
    real_rename = review_scratch._rename_noreplace_at

    def recording_rename(src, dst, dir_fd):
        renames.append((src, dst))
        return real_rename(src, dst, dir_fd)

    walks = _spend_budget_on_walk(monkeypatch, clock, 1)
    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", recording_rename)
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert json.loads(out)["swept"] == []
    assert (root / "r01" / "lane" / "f.txt").is_file() and _asides(parent) == []
    assert _budget_line(root) in err
    assert len(walks) == 1
    assert renames == [], "a root whose walk ran out of time was renamed"
    assert " without judging it: " not in err
    assert _own_cache(parent)[root.name]["reason"] == "budget"


@pytest.mark.parametrize("name_taken", [False, True], ids=["renamed-back", "name-taken"])
def test_a_recheck_after_the_rename_that_runs_out_of_time_moves_the_root_back(
    tmp_path, capsys, monkeypatch, name_taken
):
    """The walk after the rename runs under begin's deadline: when it runs out,
    the root is renamed back, left for a later sweep and recorded as "budget" on
    its times after the move back, never deleted; when its name was taken
    meanwhile it stays under the aside name with a warning and no record."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    deadlines = []
    if name_taken:
        real_judge = review_scratch.judge_liveness_fd

        def take_the_name(fd, display, now, threshold_s, deadline, **kwargs):
            if not root.exists():  # only at the re-check: the session made a fresh root at the name
                root.mkdir(mode=0o700)
            return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

        monkeypatch.setattr(review_scratch, "judge_liveness_fd", take_the_name)
    walks = _spend_budget_on_walk(monkeypatch, clock, 2, deadlines)
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert json.loads(out)["swept"] == []
    assert len(walks) == 2 and deadlines[0] is not None and deadlines[1] == deadlines[0]
    if name_taken:
        (aside,) = _asides(parent)
        assert _own_cache(parent) == {}, "an aside left by the budget was recorded"
        assert (parent / aside / "r01" / "lane" / "f.txt").is_file()
        assert (
            f"review-scratch: warning: sweep time budget spent at the re-check; left as {_q(f'{parent}/{aside}')} "
            f"because {_q(root.name)} exists"
        ) in err, err
    else:
        assert (root / "r01" / "lane" / "f.txt").is_file() and _asides(parent) == []
        assert _budget_line(root) in err, err
        _assert_budget_record(parent, root)


def test_a_recheck_overrun_records_nothing_when_another_directory_holds_the_name_after_the_move_back(
    tmp_path, capsys, monkeypatch
):
    """The budget record after a re-check overrun is written only for the
    directory that was moved back: when another directory holds the name by the
    time it is stat'd, nothing is recorded for that name."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    displaced = parent / "displaced"
    real_rename = review_scratch._rename_noreplace_at
    swapped = []

    def back_then_displaced(src, dst, dir_fd):
        done = real_rename(src, dst, dir_fd)
        if dst == root.name and src.startswith(review_scratch.SWEEPING_PREFIX):
            if not done:  # no native no-replace rename: finish the move back here
                os.rename(src, dst, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                done = True
            # Between the move back and the record's stat, another directory takes the name.
            os.rename(dst, displaced.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            os.mkdir(dst, 0o700, dir_fd=dir_fd)
            swapped.append(dst)
        return done

    monkeypatch.setattr(review_scratch, "_rename_noreplace_at", back_then_displaced)
    walks = _spend_budget_on_walk(monkeypatch, clock, 2)
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert len(walks) == 2 and swapped == [root.name], (walks, swapped)
    assert json.loads(out)["swept"] == []
    assert (displaced / "r01" / "lane" / "f.txt").is_file() and root.is_dir()
    assert root.name not in _own_cache(parent), "a budget record was written for a directory never walked"


@pytest.mark.parametrize("spent", ["at-the-recheck", "before-the-rename"])
def test_a_stale_root_the_budget_leaves_cannot_starve_the_roots_after_it(tmp_path, capsys, monkeypatch, spent):
    """A stale root slow enough to spend begin's budget every time, at its
    re-check or just before its rename, is recorded and visited last, so the
    root after it is swept by the next round-start begin, not starved."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    slow = make_session_root(parent, "aaaaaaaa", age_hours=200)  # first in name order
    other = make_session_root(parent, "bbbbbbbb", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd
    walked = []

    def slow_root(fd, display, now, threshold_s, deadline, **kwargs):
        base = os.path.basename(display)
        walked.append(base)
        recheck = base.startswith(review_scratch.SWEEPING_PREFIX)
        if "aaaaaaaa" in base and recheck and spent == "at-the-recheck":
            clock[0] = review_scratch.SWEEP_BUDGET_SECONDS  # spent before the re-check reaches r01/
        verdict = real_judge(fd, display, now, threshold_s, deadline, **kwargs)
        if "aaaaaaaa" in base and not recheck and spent == "before-the-rename":
            clock[0] = review_scratch.SWEEP_BUDGET_SECONDS  # spent once the first walk judged it stale
        return verdict

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", slow_root)
    for label in ("r01", "r02"):
        clock[0] = 0.0
        walked.clear()
        rc, out, err = run(
            capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
            "--label", label, "--min-free-gb", "0",
        )
        assert rc == 0, err
        if label == "r01":
            assert other.name not in walked, walked
            assert _budget_line(slow, other) in err, err
            _assert_budget_record(parent, slow)
            assert other.name not in _own_cache(parent), "a root never walked was recorded"
    assert all("aaaaaaaa" not in base for base in walked), walked
    assert json.loads(out)["swept"] == [str(other)], (walked, err)
    assert not other.exists()
    assert (slow / "r01" / "lane" / "f.txt").is_file() and _asides(parent) == []
    rc, payload, err = _sweep(capsys, parent)  # the sweep command still judges a recorded root
    assert rc == 0, err
    assert payload["swept"] == [str(slow)], payload
    assert not slow.exists() and _asides(parent) == []


def test_a_delete_that_has_started_finishes_after_the_budget_runs_out(tmp_path, capsys, monkeypatch):
    """Once the re-check has judged the aside stale, its delete always
    finishes, even when the budget runs out before it starts."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd
    walks = []

    def spend_after_the_recheck(fd, display, now, threshold_s, deadline, **kwargs):
        walks.append(display)
        verdict = real_judge(fd, display, now, threshold_s, deadline, **kwargs)
        if len(walks) == 2:
            clock[0] = review_scratch.SWEEP_BUDGET_SECONDS  # spent once the re-check finished
        return verdict

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", spend_after_the_recheck)
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert len(walks) == 2, walks
    assert json.loads(out)["swept"] == [str(root)]
    assert not root.exists() and _asides(parent) == []
    assert "time budget" not in err, err


def test_begins_sweep_reaches_the_roots_a_budget_stopped_walk_left_waiting(tmp_path, capsys, monkeypatch):
    """A root whose walk the budget stopped is judged after every
    other root on the next begin, so one big stale root cannot keep the roots
    after it from being swept on every run."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    big = make_session_root(parent, "0a1b2c3d", age_hours=200)  # first in name order
    small = make_session_root(parent, "0b1b2c3d", age_hours=200)
    _spend_budget_on_walk(monkeypatch, clock, 1)
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert _budget_line(big, small) in err
    assert _own_cache(parent)[big.name]["reason"] == "budget"
    clock[0] = 0.0
    walks = _spend_budget_on_walk(monkeypatch, clock, 3)  # never spent: small's walk and re-check only
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r02", "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert [os.path.basename(walk) for walk in walks][:1] == [small.name]
    assert all(big.name not in walk for walk in walks), "begin walked a root recorded as an overrun"
    assert json.loads(out)["swept"] == [str(small)]
    assert not small.exists() and big.is_dir()
    assert _overrun_line(big) in err
    assert "left for the next sweep" not in err


@pytest.mark.parametrize("second_run", ["sweep-command-live", "sweep-command-swept"])
def test_a_budget_record_goes_once_its_root_is_walked_to_a_verdict(tmp_path, capsys, monkeypatch, second_run):
    """The sweep command walks a root a "budget" record names to a
    verdict, live or swept, and drops the budget record (a round-start begin
    skips it): a swept root leaves no record, a live one the live record."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _spend_budget_on_walk(monkeypatch, clock, 1)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert _own_cache(parent)[root.name]["reason"] == "budget"
    clock[0] = 0.0
    _spend_budget_on_walk(monkeypatch, clock, 0)  # never spent: the walk reaches its verdict
    if second_run.endswith("live"):
        _age(root / "r01" / "lane" / "f.txt", 0)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    if second_run == "sweep-command-live":
        assert _reasons(payload)[root.name].startswith("live: ")
    else:
        assert payload["swept"] == [str(root)]
    assert root.is_dir() is second_run.endswith("live")
    assert "time budget" not in err
    # Swept, the record goes; found live, it becomes the live record a round-start begin skips.
    live = _own_cache(parent).get(root.name, {}).get("reason") == review_scratch.LIVE_REASON
    assert (root.name in _own_cache(parent), live) == (second_run.endswith("live"),) * 2


def test_a_sweep_stopped_by_an_error_leaves_the_sweep_cache_as_it_was(tmp_path, capsys, monkeypatch):
    """The sweep command walks and removes a root a "budget" record names, then
    stops on an error at the next root: it writes no cache, so the record stays
    byte for byte, though a sweep that finished would have dropped it."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    first = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _spend_budget_on_walk(monkeypatch, clock, 1)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert _own_cache(parent)[first.name]["reason"] == "budget"
    cache = parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE
    before = cache.read_bytes()
    clock[0] = 0.0
    _spend_budget_on_walk(monkeypatch, clock, 0)  # never spent
    second = make_session_root(parent, "0b1b2c3d", age_hours=200)
    real = review_scratch._sweep_one

    def raise_on_second(parent_fd, pdisp, name, *args, **kwargs):
        if name == second.name:
            raise review_scratch.Refusal("boom")
        return real(parent_fd, pdisp, name, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "_sweep_one", raise_on_second)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.REFUSED, err
    assert f"review-scratch: warning: sweep stopped: boom; already swept: {_q(first)}\n" in err
    assert not first.exists()
    assert cache.read_bytes() == before


def _unusable_cache(own, kind, monkeypatch):
    """Put at the cache name an entry the read rejects; returns a snapshot of it.

    The foreign owner is simulated: os.fstat reports another uid for the cache
    file's inode, which only gets the entry past the read."""
    path = own / review_scratch.SWEEP_CACHE
    if kind == "not-json":
        path.write_bytes(b"{not json")
    elif kind == "deep-nesting":
        path.write_bytes(b"[" * 200_000)
    elif kind == "oversized":
        # Past the read's limit, which still leaves room for the records a sweep writes.
        body = b'{"0a0a0a0a": {}}'
        path.write_bytes(body + b" " * 8192)
        monkeypatch.setattr(review_scratch, "SWEEP_CACHE_MAX_BYTES", 4096)
    elif kind == "foreign-owner":
        path.write_bytes(b'{"0a0a0a0a": {}}')
        cache_ino = path.stat().st_ino
        real_fstat = os.fstat

        def foreign_cache(fd):
            st = real_fstat(fd)
            if st.st_ino != cache_ino:
                return st
            return types.SimpleNamespace(st_mode=st.st_mode, st_uid=os.geteuid() + 1, st_size=st.st_size)

        monkeypatch.setattr(review_scratch.os, "fstat", foreign_cache)
    elif kind == "symlink":
        target = own / "elsewhere.json"
        target.write_text("{}", encoding="utf-8")
        path.symlink_to(target)
    else:
        os.mkfifo(path, 0o600)
    return _cache_entry_state(path)


def _cache_entry_state(path):
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return ("symlink", os.readlink(path))
    if stat.S_ISFIFO(st.st_mode):
        return ("fifo", st.st_ino)
    return ("file", path.read_bytes())


@pytest.mark.parametrize("kind", ["not-json", "deep-nesting", "oversized", "foreign-owner", "symlink", "fifo"])
@pytest.mark.parametrize("ending", ["finished-with-records", "finished-without-records", "dry-run", "stopped-by-an-error"])
def test_a_finished_sweep_replaces_a_cache_it_could_not_use(tmp_path, capsys, clock, monkeypatch, kind, ending):
    """An entry at the cache name that reads as no record is replaced by a
    sweep without --dry-run that finishes: with its own records when it has
    some, or by unlinking the name when it has none, so later runs stop reading
    it. A dry run and a sweep stopped by an error leave it as it was. The
    foreign owner is simulated through os.fstat."""
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    kept = parent / "pact-review-0a1b2c3d"
    if ending != "finished-without-records":
        make_session_root(parent, "0a1b2c3d", marker=False, files=("loose.txt",))  # recorded as no-marker
    before = _unusable_cache(own, kind, monkeypatch)
    path = own / review_scratch.SWEEP_CACHE
    extra = ("--dry-run",) if ending == "dry-run" else ()
    if ending == "stopped-by-an-error":
        later = make_session_root(parent, "0b1b2c3d", age_hours=200)
        real = review_scratch._sweep_one

        def raise_on_later(parent_fd, pdisp, name, *args, **kwargs):
            if name == later.name:
                raise review_scratch.Refusal("boom")
            return real(parent_fd, pdisp, name, *args, **kwargs)

        monkeypatch.setattr(review_scratch, "_sweep_one", raise_on_later)
    rc, _payload, err = _sweep(capsys, parent, *extra)
    if ending == "stopped-by-an-error":
        assert rc == review_scratch.REFUSED, err
    else:
        assert rc == 0, err
    if ending == "finished-with-records":
        assert not path.is_symlink() and path.is_file()
        assert set(json.loads(path.read_text(encoding="utf-8"))) == {kept.name}
    elif ending == "finished-without-records":
        assert not os.path.lexists(path)
    else:
        assert _cache_entry_state(path) == before
    if kind == "symlink":
        assert (own / "elsewhere.json").read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("content", ["empty", "non-empty"])
@pytest.mark.parametrize("ending", ["finished-with-records", "finished-without-records", "dry-run"])
def test_a_directory_at_the_cache_name_goes_only_when_empty(tmp_path, capsys, clock, content, ending):
    """A sweep without --dry-run that finishes removes an empty directory at the
    cache name and then writes its records or leaves the name free; a non-empty
    directory stays with what it holds, and a dry run leaves either as it was."""
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    kept = parent / "pact-review-0a1b2c3d"
    if ending != "finished-without-records":
        make_session_root(parent, "0a1b2c3d", marker=False, files=("loose.txt",))  # recorded as no-marker
    path = own / review_scratch.SWEEP_CACHE
    path.mkdir(mode=0o700)
    if content == "non-empty":
        (path / "keep.txt").write_text("keep", encoding="utf-8")
    extra = ("--dry-run",) if ending == "dry-run" else ()
    rc, _payload, err = _sweep(capsys, parent, *extra)
    assert rc == 0, err
    assert not [name for name in os.listdir(own) if name.endswith(".tmp")]
    if content == "non-empty":
        assert (path / "keep.txt").read_text(encoding="utf-8") == "keep"
    elif ending == "dry-run":
        assert path.is_dir() and os.listdir(path) == []
    elif ending == "finished-with-records":
        assert path.is_file() and set(json.loads(path.read_text(encoding="utf-8"))) == {kept.name}
    else:
        assert not os.path.lexists(path)


@pytest.mark.parametrize("change", ["rewritten", "rewritten-no-records", "created", "removed", "unchanged"])
def test_a_cache_another_sweep_changed_after_the_read_is_left_alone(tmp_path, capsys, clock, monkeypatch, change):
    """When the entry at the cache name changes between this sweep's read and
    its write (another sweep of this session wrote or removed it), this sweep
    writes and unlinks nothing, so the other sweep's records survive; the
    unchanged control is replaced with this sweep's records."""
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    kept = parent / "pact-review-0a1b2c3d"
    if change != "rewritten-no-records":
        make_session_root(parent, "0a1b2c3d", marker=False, files=("loose.txt",))  # recorded as no-marker
    path = own / review_scratch.SWEEP_CACHE
    if change != "created":
        path.write_bytes(b"{}")
    other = b'{"written": "by another sweep"}'
    real = review_scratch._sweep_one
    calls = []

    def other_sweep_writes(*args, **kwargs):
        if not calls:
            if change == "removed":
                path.unlink()
            elif change != "unchanged":
                path.write_bytes(other)
        calls.append(args[2])
        return real(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "_sweep_one", other_sweep_writes)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert calls, "the injection never ran"
    if change == "removed":
        assert not os.path.lexists(path)
    elif change == "unchanged":
        assert set(json.loads(path.read_text(encoding="utf-8"))) == {kept.name}
    else:
        assert path.read_bytes() == other


@pytest.mark.parametrize("concurrent", [True, False], ids=["re-run-writes", "control"])
@pytest.mark.parametrize("start", ["absent", "old"])
def test_a_same_session_re_run_keeps_its_records_when_the_first_begin_finishes_with_none(
    tmp_path, capsys, clock, monkeypatch, start, concurrent
):
    """A round-start begin reads the cache (absent, or an old file); a re-run of
    the same session then writes its budget and no-marker records; the first
    begin finishes with nothing to record and must leave the re-run's file in
    place. The control, with no concurrent write, unlinks an old file."""
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    path = own / review_scratch.SWEEP_CACHE
    if start == "old":
        path.write_bytes(b"{}")
    rerun = json.dumps({
        "pact-review-0a1b2c3d": {"dev": 1, "ino": 2, "mtime_ns": 3, "ctime_ns": 4, "reason": "budget", "when": NOW},
        "pact-review-0b1b2c3d": {"dev": 1, "ino": 5, "mtime_ns": 6, "ctime_ns": 7, "reason": "no-marker", "when": NOW},
    }, sort_keys=True).encode("utf-8")
    real_read = review_scratch._read_sweep_cache

    def read_then_rerun_writes(own_fd, pdisp):
        records = real_read(own_fd, pdisp)
        if concurrent:
            staged = own / "rerun.tmp"
            staged.write_bytes(rerun)
            os.replace(staged, path)
        return records

    monkeypatch.setattr(review_scratch, "_read_sweep_cache", read_then_rerun_writes)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    if concurrent:
        assert path.read_bytes() == rerun
    else:
        assert not os.path.lexists(path)


def test_a_record_entry_is_not_found_through_a_symlinked_directory(tmp_path):
    """A cannot-delete record's stuck entry is matched only along real
    directories: the same file reached through a symlinked directory on its
    path is no match, and the lstat below the aside raises instead of following it."""
    aside = tmp_path / "aside"
    (aside / "sub").mkdir(parents=True)
    stuck = aside / "sub" / "f.txt"
    stuck.write_text("x", encoding="utf-8")
    st = stuck.stat()
    record = {"entry": {"path": os.path.join("sub", "f.txt"), "dev": st.st_dev, "ino": st.st_ino}}
    fd = os.open(aside, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert review_scratch._stuck_entry_matches(record, fd) is True, "control: the real path did not match"
        elsewhere = tmp_path / "elsewhere"
        os.rename(aside / "sub", elsewhere)
        (aside / "sub").symlink_to(elsewhere, target_is_directory=True)
        assert os.stat(os.path.join("sub", "f.txt"), dir_fd=fd).st_ino == st.st_ino  # the same file, via the link
        assert review_scratch._stuck_entry_matches(record, fd) is False
        with pytest.raises(OSError):
            review_scratch._lstat_beneath(fd, os.path.join("sub", "f.txt"))
    finally:
        os.close(fd)


def _judge_with_the_clock_advanced_in(monkeypatch, root, later, start, threshold_s):
    """Judge root with now at start; once the walk lists the directory later, every
    clock read returns 3 h past start."""
    later_ino = os.stat(later).st_ino
    advanced = [0.0]
    real_scandir = os.scandir

    def scandir(fd):
        if isinstance(fd, int) and os.fstat(fd).st_ino == later_ino:
            advanced[0] = 3 * HOUR
        return real_scandir(fd)

    monkeypatch.setattr(review_scratch.os, "scandir", scandir)
    monkeypatch.setattr(review_scratch, "_now", lambda: start + advanced[0])
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        verdict = review_scratch.judge_liveness_fd(fd, str(root), start, threshold_s)
    finally:
        os.close(fd)
    assert advanced[0], "the walk never listed the later directory"
    return verdict


def _make_entry(path, kind):
    if kind == "file":
        path.write_text("x", encoding="utf-8")
    else:
        path.mkdir()


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_an_entry_written_two_hours_into_a_long_walk_reads_live_not_dated_in_the_future(
    tmp_path, monkeypatch, kind
):
    """An entry is ahead only against a clock read after its stat: a file or a
    directory dated 2 h past the walk's start, in a directory the walk reaches 3 h
    in, makes the root live rather than no-evidence for contents dated in the future."""
    root = tmp_path / "root"
    later = root / "later"
    later.mkdir(parents=True)
    _make_entry(later / "new", kind)
    start = time.time()
    os.utime(later / "new", (start + 2 * HOUR, start + 2 * HOUR))
    os.utime(later, (1_000, 1_000))
    verdict = _judge_with_the_clock_advanced_in(monkeypatch, root, later, start, 96 * HOUR)
    assert verdict == ("fresh", str(later / "new"))


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_an_entry_just_inside_the_freshness_window_stays_live_when_the_clock_advances_mid_walk(
    tmp_path, monkeypatch, kind
):
    """Freshness is judged against the clock read when the walk starts: a file or a
    directory dated one minute inside the window still makes the root live when the
    walk reaches it 3 h later."""
    root = tmp_path / "root"
    later = root / "later"
    later.mkdir(parents=True)
    _make_entry(later / "inside", kind)
    os.utime(later, (1_000, 1_000))
    start = os.stat(later / "inside").st_ctime + 96 * HOUR - 60  # ctime cannot be set back
    verdict = _judge_with_the_clock_advanced_in(monkeypatch, root, later, start, 96 * HOUR)
    assert verdict == ("fresh", str(later / "inside"))


@pytest.mark.parametrize("contents", ["empty", "hardlinked-only", "future-only"])
def test_only_future_dated_contents_name_the_no_evidence_detail(tmp_path, contents):
    """A no-evidence verdict says 'contents dated in the future' only when the
    walk skipped an entry dated more than 1 h ahead."""
    root = tmp_path / "root"
    root.mkdir()
    if contents == "hardlinked-only":
        source = tmp_path / "source.txt"
        source.write_text("x", encoding="utf-8")
        os.link(source, root / "linked.txt")
    elif contents == "future-only":
        (root / "ahead.txt").write_text("x", encoding="utf-8")
        os.utime(root / "ahead.txt", (NOW + AHEAD, NOW + AHEAD))
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        verdict = review_scratch.judge_liveness_fd(fd, str(root), NOW, 96 * HOUR)
    finally:
        os.close(fd)
    detail = "contents dated in the future" if contents == "future-only" else ""
    assert verdict == ("no-evidence", detail)


def _fail_in(monkeypatch, name, caller):
    """Make os.<name> raise EIO only when called from review_scratch's function `caller`."""
    real = getattr(os, name)

    def failing(*args, **kwargs):
        if sys._getframe(1).f_code.co_name == caller:
            raise OSError(errno.EIO, "injected")
        return real(*args, **kwargs)

    monkeypatch.setattr(review_scratch.os, name, failing)


@pytest.mark.parametrize(
    "refusal",
    ["group-writable", "other-writable", "open", "fstat", "scandir"],
)
def test_an_exit3_begin_whose_sweep_parent_was_refused_says_what_to_fix(tmp_path, capsys, monkeypatch, refusal):
    """When the sweep stopped because its parent was refused (unsafe mode, or
    it could not be opened or read), the free-space refusal says what that
    directory needs and names no sweep command, which would be refused the
    same way."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    stopped = {
        "group-writable": "sweep parent must be owned by root or the current user",
        "other-writable": "sweep parent must be owned by root or the current user",
        "open": f"cannot open sweep parent {_q(parent)}: ",
        "fstat": f"cannot open sweep parent {_q(parent)}: ",
        "scandir": f"cannot read sweep parent {_q(parent)}: ",
    }[refusal]
    if refusal in ("group-writable", "other-writable"):
        os.chmod(parent, 0o775 if refusal == "group-writable" else 0o757)
    else:
        _fail_in(monkeypatch, refusal, "sweep_parent" if refusal == "scandir" else "open_sweep_parent")
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r01", "--min-free-gb", "15",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    assert f"review-scratch: warning: sweep stopped: {stopped}" in err, err
    assert (
        f"; other sessions' review roots under {_q(parent)} are swept after 96 h idle; the sweep stopped on an "
        f"error: its parent {_q(parent)} was refused, so no sweep can run there until that directory is readable, "
        "owned by root or you, and sticky or not group/other-writable"
    ) in err, err
    assert "before it finished" not in err and " sweep --session " not in err and "--orphan-hours" not in err, err


@pytest.mark.parametrize(
    "also_kept", [None, "no-marker", "entry-limit"], ids=["stopped-only", "stopped-and-kept", "stopped-and-entry-limit"]
)
@pytest.mark.parametrize("error", _SWEEP_FAILURES, ids=["OSError", "Refusal", "UsageError"])
def test_an_exit3_begin_whose_sweep_stopped_on_an_error_says_how_to_finish_it(
    tmp_path, capsys, monkeypatch, error, also_kept
):
    """A free-space refusal after the sweep stopped on an error gives the
    command that finishes the sweep, with the orphan age in use, and only that
    one command even when the sweep also kept a root without judging it, an
    entry-limit keep included, which alone would add the re-check command."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    if also_kept == "no-marker":
        make_session_root(parent, "0a0a0a0a", marker=False, files=("loose.txt",))  # kept as no-marker, before the error
    elif also_kept == "entry-limit":
        # Walked first and kept past the entry limit; the smaller stale roots stay under it.
        monkeypatch.setattr(review_scratch, "WALK_LIMIT", 6)
        make_session_root(parent, "0a0a0a0a", age_hours=200, files=tuple(f"f{n}.txt" for n in range(8)))
    first, second = _raise_on_second_root(monkeypatch, parent, error)
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r01", "--min-free-gb", "15",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    finish = f"python3 {shlex.quote(os.path.abspath(review_scratch.__file__))} sweep --session {OWN} --parent {shlex.quote(str(parent))}"
    assert (
        f"; other sessions' review roots under {_q(parent)} are swept after 96 h idle; the sweep "
        f"stopped on an error before it finished; to finish it run: {finish}"
        + ("; the sweep kept 1 root(s) without judging them" if also_kept else "\n")
    ) in err, err
    assert "--orphan-hours" not in err, err  # not given to begin, so not repeated
    assert "to re-check them run" not in err, err
    assert err.count(f"{finish}") == 1, err
    if also_kept == "entry-limit":
        assert f"{review_scratch.UNJUDGED_MARK}entry-limit; {review_scratch.ENTRY_LIMIT_TAIL}" in err, err
    assert not first.exists() and second.is_dir()


@pytest.mark.parametrize("later", ["held", "root-changed", "record-expired"])
def test_a_round_start_begin_skips_a_recorded_overrun_until_the_record_lapses(tmp_path, capsys, monkeypatch, later):
    """While the root's own times are unchanged and the
    record is within the orphan age, a round-start begin does not walk again a
    root whose walk overran an earlier budget: it names it in its own warning and
    carries the record forward unchanged. A changed root or a lapsed record is
    walked again; the sweep command always walks it, deletes it when idle and
    drops the record."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _spend_budget_on_walk(monkeypatch, clock, 1)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    record = _own_cache(parent)[root.name]
    assert record["reason"] == "budget"
    if later == "root-changed":
        (root / "added.txt").write_text("x", encoding="utf-8")  # a direct child changes the root's own times
        _age(root / "added.txt", 200)
    elif later == "record-expired":
        monkeypatch.setattr(review_scratch, "_now", lambda: NOW + (review_scratch.DEFAULT_ORPHAN_HOURS + 1) * 3600)
    clock[0] = 0.0
    walks = _spend_budget_on_walk(monkeypatch, clock, 0)  # never spent
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r02", "--min-free-gb", "0",
    )
    assert rc == 0, err
    walked = any(os.path.basename(walk) == root.name for walk in walks)
    if later == "held":
        assert not walked, "begin walked a root recorded as an overrun"
        assert _overrun_line(root) in err
        assert "left for the next sweep" not in err
        assert json.loads(out)["swept"] == [] and root.is_dir()
        assert _own_cache(parent)[root.name] == record
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert payload["swept"] == [str(root)] and not root.exists()
        assert root.name not in _own_cache(parent)
    else:
        assert walked, "begin skipped a root whose record no longer holds"
        assert "overran an earlier begin's time budget" not in err


def test_a_skip_never_moves_an_overrun_records_first_time(tmp_path, capsys, monkeypatch):
    """Each round-start begin that skips a recorded overrun keeps
    the record's first time, so the record lapses at the orphan age counted from
    the overrun, not from the latest skip."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _spend_budget_on_walk(monkeypatch, clock, 1)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    record = _own_cache(parent)[root.name]
    assert record["reason"] == "budget" and record["when"] == NOW
    threshold = review_scratch.DEFAULT_ORPHAN_HOURS * 3600
    # Two later begins inside the orphan age both skip the root and leave the record as it was.
    for label, later in (("r02", 3600), ("r03", 2 * 3600)):
        monkeypatch.setattr(review_scratch, "_now", lambda later=later: NOW + later)
        clock[0] = 0.0
        walks = _spend_budget_on_walk(monkeypatch, clock, 0)  # never spent
        rc, _out, err = run(
            capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
            "--label", label, "--min-free-gb", "0",
        )
        assert rc == 0, err
        assert all(os.path.basename(walk) != root.name for walk in walks), label
        assert _overrun_line(root) in err, label
        assert _own_cache(parent)[root.name] == record, f"{label} moved the record's first time"
    # Past the orphan age from the overrun (but not from the last skip) the root is walked and swept.
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW + threshold + 1)
    clock[0] = 0.0
    walks = _spend_budget_on_walk(monkeypatch, clock, 0)
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r04", "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert any(os.path.basename(walk) == root.name for walk in walks), "the record outlived the orphan age"
    assert json.loads(out)["swept"] == [str(root)] and not root.exists()
    assert root.name not in _own_cache(parent)


def test_a_dry_run_sweep_keeps_an_overrun_record_so_begin_still_skips_the_root(tmp_path, capsys, monkeypatch):
    """A sweep --dry-run judges a recorded overrun but writes no
    record, so the record stays as it was and the next round-start begin still
    skips that root."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _spend_budget_on_walk(monkeypatch, clock, 1)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    record = _own_cache(parent)[root.name]
    assert record["reason"] == "budget"
    clock[0] = 0.0
    walks = _spend_budget_on_walk(monkeypatch, clock, 0)  # never spent
    rc, payload, err = _sweep(capsys, parent, "--dry-run")
    assert rc == 0, err
    assert any(os.path.basename(walk) == root.name for walk in walks), "the dry run did not judge the root"
    assert payload["swept"] == [str(root)] and root.is_dir()
    assert _own_cache(parent)[root.name] == record, "the dry run changed the overrun record"
    walks.clear()
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r02", "--min-free-gb", "0",
    )
    assert rc == 0, err
    assert all(os.path.basename(walk) != root.name for walk in walks), "begin walked a root still recorded"
    assert _overrun_line(root) in err
    assert json.loads(out)["swept"] == [] and root.is_dir()


def test_a_budget_record_for_a_root_a_begin_does_not_reach_is_carried_forward(tmp_path, capsys, monkeypatch):
    """A root whose walk ran out stays last for as long as later
    budgeted sweeps do not reach it, not only for the next one."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    big = make_session_root(parent, "0a1b2c3d", age_hours=200)  # first in name order
    first = make_session_root(parent, "0b1b2c3d", age_hours=200)
    second = make_session_root(parent, "0c1b2c3d", age_hours=200)

    def begin(label):
        rc, out, err = run(
            capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
            "--label", label, "--min-free-gb", "0",
        )
        assert rc == 0, err
        return json.loads(out), err

    _spend_budget_on_walk(monkeypatch, clock, 1)
    _out, err = begin("r01")
    assert _budget_line(big, first, second) in err
    # The second begin removes one root, then runs out before it reaches either other root.
    real_sweep_one = review_scratch._sweep_one
    visited = []

    def spend_after_the_first_root(parent_fd, pdisp, name, *args, **kwargs):
        outcome = real_sweep_one(parent_fd, pdisp, name, *args, **kwargs)
        if name.startswith("pact-review-0"):
            visited.append(name)
            if len(visited) == 1:
                clock[0] = review_scratch.SWEEP_BUDGET_SECONDS
        return outcome

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", _REAL_JUDGE)
    monkeypatch.setattr(review_scratch, "_sweep_one", spend_after_the_first_root)
    clock[0] = 0.0
    out, err = begin("r02")
    assert visited[0] == first.name
    assert out["swept"] == [str(first)]
    assert _budget_line(second) in err
    assert _overrun_line(big) in err
    record = _own_cache(parent)[big.name]
    assert record["reason"] == "budget"
    assert second.name not in _own_cache(parent)
    # The third begin still skips the big root: its record was carried forward unchanged.
    visited.clear()
    clock[0] = 0.0
    out, err = begin("r03")
    assert visited[0] == second.name
    assert out["swept"] == [str(second)]
    assert big.is_dir() and _overrun_line(big) in err
    assert _own_cache(parent)[big.name] == record


def test_the_budget_line_names_only_the_roots_with_work_left(tmp_path, capsys, monkeypatch):
    """After the budget is spent every root still goes through the
    cheap checks; one they keep anyway is reported as before and not named as
    left for the next sweep."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    stopped = make_session_root(parent, "0a1b2c3d", age_hours=200)
    unreached = make_session_root(parent, "0b1b2c3d", age_hours=200)
    no_marker = make_session_root(parent, "0c1b2c3d", marker=False, files=("loose.txt",), age_hours=200)
    mismatch = make_session_root(parent, "0d1b2c3d", age_hours=200)
    (mismatch / review_scratch.SESSION_MARKER).write_text("0e1b2c3d\n", encoding="utf-8")
    _age(mismatch / review_scratch.SESSION_MARKER, 200)
    _spend_budget_on_walk(monkeypatch, clock, 1)
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    left = [line for line in err.splitlines() if "left for the next sweep: " in line]
    assert len(left) == 1, err
    named = left[0].split("left for the next sweep: ")[1].split(", ")
    assert all(item.startswith('"') for item in named), left[0]  # each path JSON-quoted
    assert sorted(json.loads(item) for item in named) == [str(stopped), str(unreached)]
    assert f"sweep kept {_q(no_marker)} without judging it: no-marker" in err
    assert f"sweep kept {_q(mismatch)} without judging it: marker mismatch" in err
    assert all(path.is_dir() for path in (stopped, unreached, no_marker, mismatch))


def test_a_walk_inside_one_large_directory_stops_at_the_time_budget(tmp_path, capsys, monkeypatch):
    """A root of one flat directory gives the walk no subdirectory to
    check the budget before, so the check every 256 entries must stop it."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=tuple(f"f{i:03d}.txt" for i in range(300)))
    real_judge = review_scratch.judge_liveness_fd

    def judge(*args, **kwargs):
        clock[0] = review_scratch.SWEEP_BUDGET_SECONDS  # spent once this walk has started
        return real_judge(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert json.loads(out)["swept"] == []
    assert len(list(root.iterdir())) == 301 and _asides(parent) == []
    assert _budget_line(root) in err


def test_the_sweep_command_has_no_time_budget(tmp_path, capsys, monkeypatch):
    """Only begin's sweep is bounded; the sweep command, run by
    wrap-up, finishes however long it takes."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: float("inf"))
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)]
    assert "time budget" not in err


def test_an_exit3_begin_whose_sweep_ran_out_of_time_says_how_to_finish_it(tmp_path, capsys, monkeypatch):
    """A free-space refusal after a budget-stopped sweep gives the
    command that finishes the sweep, not the shorter-idle-age one."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    calls = iter([0.0])
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: next(calls, 1e9))  # deadline 20, then spent
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r01", "--min-free-gb", "15",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    finish = f"python3 {shlex.quote(os.path.abspath(review_scratch.__file__))} sweep --session {OWN} --parent {shlex.quote(str(parent))}"
    assert (
        f"; other sessions' review roots under {_q(parent)} are swept after 96 h idle; the sweep "
        f"stopped at its {review_scratch.SWEEP_BUDGET_SECONDS:g} s time budget with 1 root(s) left; "
        f"to finish it run: {finish}\n"
    ) in err, err
    assert f"; {_peer_review_trigger('to finish it run:')} {finish}\n" in err, err
    assert "--orphan-hours" not in err, err  # not given to begin, so not repeated
    assert _budget_line(root) in err
    assert root.is_dir()


@pytest.mark.parametrize("also_ran_out", [False, True], ids=["skipped-only", "ran-out-and-skipped"])
def test_an_exit3_begin_names_the_roots_it_skipped_as_recorded_overruns(tmp_path, capsys, monkeypatch, also_ran_out):
    """The free-space refusal counts the roots a round-start begin
    skipped as recorded overruns apart from those its budget stopped, and gives
    the one sweep command that finishes both."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    clock = _monotonic_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    big = make_session_root(parent, "0a1b2c3d", age_hours=200)
    _spend_budget_on_walk(monkeypatch, clock, 1)
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert _own_cache(parent)[big.name]["reason"] == "budget"
    other = make_session_root(parent, "0b1b2c3d", age_hours=200) if also_ran_out else None
    clock[0] = 0.0
    walks = _spend_budget_on_walk(monkeypatch, clock, 1 if also_ran_out else 0)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r02", "--min-free-gb", "15",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    assert all(big.name not in walk for walk in walks), "begin walked a root recorded as an overrun"
    finish = f"python3 {shlex.quote(os.path.abspath(review_scratch.__file__))} sweep --session {OWN} --parent {shlex.quote(str(parent))}"
    ran_out = (
        f"stopped at its {review_scratch.SWEEP_BUDGET_SECONDS:g} s time budget with 1 root(s) left and "
        if also_ran_out else ""
    )
    assert (
        f"; the sweep {ran_out}skipped 1 root(s) whose walk overran an earlier begin's budget; "
        f"to finish it run: {finish}\n"
    ) in err, err
    assert _overrun_line(big) in err
    assert (_budget_line(other) in err) is also_ran_out
    assert big.is_dir()


def test_an_exit3_begin_with_roots_left_and_unjudged_prints_only_the_finish_command(tmp_path, capsys, monkeypatch):
    """When the budget left a root and the sweep also kept one
    without judging it, the refusal prints one command, the one that finishes
    the sweep; the re-check command would only repeat it."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    calls = iter([0.0])
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: next(calls, 1e9))  # budget spent at once
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    parent = sweep_parent_dir(tmp_path)
    # The no-marker check comes before the budget check, so this root is kept unjudged.
    kept = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("loose.txt",))
    left = make_session_root(parent, "0a1b2c3e", age_hours=200)
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r01", "--min-free-gb", "15",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    assert out == ""
    refusal = err.splitlines()[0]
    assert "with 1 root(s) left; to finish it run: " in refusal, err
    assert "the sweep kept 1 root(s) without judging them" in refusal, err
    assert "to re-check them run" not in refusal, err
    assert refusal.count(f"{shlex.quote(os.path.abspath(review_scratch.__file__))} sweep") == 1, err
    assert kept.is_dir() and left.is_dir()


def _live_leftover(monkeypatch, parent, marker: str | None = "0a1b2c3d"):
    """An aside a killed sweeper (dead PID 424242) left holding a live root."""
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-0badc0de"
    (aside / "r01").mkdir(mode=0o700, parents=True)
    if marker is not None:
        (aside / review_scratch.SESSION_MARKER).write_text(marker + "\n", encoding="utf-8")
        _age(aside / review_scratch.SESSION_MARKER, 0)
    (aside / "r01" / "live.txt").write_text("x", encoding="utf-8")
    _age(aside / "r01" / "live.txt", 0)
    _age(aside, 2)  # past the leftover's active window
    return aside


@pytest.mark.parametrize("native", [True, False], ids=["no-replace", "check-then-rename"])
def test_a_live_aside_a_killed_sweeper_left_is_renamed_back_to_its_root(tmp_path, capsys, monkeypatch, native):
    """A sweep that died between its rename and its rename
    back left a live root under an aside name; the next sweep moves it back."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    if not native:
        monkeypatch.setattr(review_scratch, "_rename_noreplace_at", lambda *_a: False)
    parent = sweep_parent_dir(tmp_path)
    aside = _live_leftover(monkeypatch, parent)
    root = parent / "pact-review-0a1b2c3d"
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert (root / "r01" / "live.txt").is_file() and not aside.exists()
    assert f"review-scratch: warning: sweep found {_q(aside)} live and renamed it back to {_q(root)}\n" in err
    assert _reasons(payload)[aside.name].endswith(f"; restored to {root}")
    assert payload["swept"] == []


@pytest.mark.parametrize("case", ["name-taken", "name-taken-fallback", "dry-run", "no-marker"])
def test_a_live_aside_stays_put_when_it_cannot_go_back(tmp_path, capsys, monkeypatch, case):
    """The restore never replaces a root that holds the name,
    a dry run moves nothing, and an aside with no marker carries no proof that
    the name is its root's."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    if case == "name-taken-fallback":
        monkeypatch.setattr(review_scratch, "_rename_noreplace_at", lambda *_a: False)
    parent = sweep_parent_dir(tmp_path)
    aside = _live_leftover(monkeypatch, parent, marker=None if case == "no-marker" else "0a1b2c3d")
    root = parent / "pact-review-0a1b2c3d"
    if case == "name-taken":
        make_session_root(parent, "0a1b2c3d", age_hours=0, files=("r01/mine.txt",))
    elif case == "name-taken-fallback":
        # Empty: a plain rename would replace it, so only the name-taken check keeps it.
        root.mkdir(mode=0o700)
        os.utime(root, (NOW, NOW))  # made just now, so the sweep does not judge it idle
    before = _tree(parent)
    rc, payload, err = _sweep(capsys, parent, *(["--dry-run"] if case == "dry-run" else []))
    assert rc == 0, err
    assert aside.is_dir()
    assert "renamed it back" not in err
    assert "restored to" not in json.dumps(payload)
    if case == "name-taken":
        assert (root / "r01" / "mine.txt").is_file() and not (root / "r01" / "live.txt").exists()
    if case.startswith("name-taken"):
        assert _tree(parent) == before
    else:
        assert not root.exists()


def test_a_cannot_delete_record_takes_its_stuck_entry_from_a_no_follow_lstat(tmp_path, capsys, clock, monkeypatch):
    """When a delete fails on an entry inside the aside, the record's stuck
    entry is stat-ed through _lstat_beneath from the pinned parent descriptor
    with the aside-relative path, never with a following stat of the joined path."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))  # stays aside
    real_unlink = os.unlink

    def undeletable(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", "f.txt")
        return real_unlink(path, *args, **kwargs)

    calls = []
    real_lstat_beneath = review_scratch._lstat_beneath

    def spy(dir_fd, rel):
        calls.append((os.path.samestat(os.fstat(dir_fd), os.stat(parent)), rel))
        if rel.endswith(os.path.join("r01", "f.txt")):
            return types.SimpleNamespace(st_dev=111, st_ino=222)  # a sentinel only this call can supply
        return real_lstat_beneath(dir_fd, rel)

    monkeypatch.setattr(review_scratch.os, "unlink", undeletable)
    monkeypatch.setattr(review_scratch, "_lstat_beneath", spy)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    (aside_name,) = _asides(parent)
    assert (True, os.path.join(aside_name, "r01", "f.txt")) in calls, calls
    record = json.loads((parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE).read_text(encoding="utf-8"))
    assert record[aside_name]["entry"] == {"path": "r01/f.txt", "dev": 111, "ino": 222}


@pytest.mark.parametrize("change", ["replaced", "removed"])
def test_a_cannot_delete_record_does_not_hold_for_a_new_aside_on_its_inode(tmp_path, capsys, monkeypatch, change):
    """A cannot-delete record matches an aside only while the
    entry the delete could not remove is still in it, the same file; an aside
    whose stuck entry is gone (as when the inode was reused by a new aside) is
    judged and swept, never kept from the cache."""
    box = _clock_box(monkeypatch)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("r01/f.txt",))  # stays aside
    real_unlink = os.unlink

    def undeletable(path, *args, **kwargs):
        if path == "f.txt" and kwargs.get("dir_fd") is not None:
            raise PermissionError(errno.EACCES, "Permission denied", "f.txt")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", undeletable)
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == review_scratch.DELETE_FAILED, err
    (aside_name,) = _asides(parent)
    aside = parent / aside_name
    record = json.loads((parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE).read_text(encoding="utf-8"))
    assert record[aside_name]["entry"]["path"] == "r01/f.txt"
    monkeypatch.setattr(review_scratch.os, "unlink", real_unlink)
    stuck = aside / "r01" / "f.txt"
    if change == "replaced":  # a new file at the same path, on another inode
        (aside / "r01" / "new.tmp").write_text("y", encoding="utf-8")
        os.replace(aside / "r01" / "new.tmp", stuck)
        _age(stuck, 200)
    else:
        real_unlink(stuck)
    box[0] = NOW + 2 * HOUR  # past the aside's active window, inside the orphan age
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert "(cached)" not in err
    assert payload["swept"] == [str(aside)]
    assert not aside.exists()


@pytest.mark.parametrize("taken", ["renamed-aside", "removed"])
def test_begin_refuses_a_root_moved_after_it_refreshed_its_marker(tmp_path, capsys, monkeypatch, taken):
    """A root another session's sweep moves aside or removes right after begin
    refreshes its marker is refused (exit 2) at the check before the prune, with
    the before-the-round text, instead of receiving a round the delete then
    removes; nothing is written through the old descriptor."""
    parent = sweep_parent_dir(tmp_path)
    root = make_root(parent, f"pact-review-{OWN}")
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-424242-0badc0de"
    real_refresh = review_scratch.refresh_session_marker_at

    def moved_by_a_sweeper(*args, **kwargs):
        outcome = real_refresh(*args, **kwargs)
        if taken == "removed":
            shutil.rmtree(root)
        else:
            os.rename(root, aside)
        return outcome

    monkeypatch.setattr(review_scratch, "refresh_session_marker_at", moved_by_a_sweeper)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == review_scratch.REFUSED, err
    assert out == ""
    real = os.path.realpath(root)
    assert (
        f"review-scratch: refused: root moved before begin could create the round (most likely another "
        f"session's sweep): {_q(real)}; re-run begin\n"
    ) in err, err
    if taken == "renamed-aside":
        assert not (aside / "r01").exists(), "begin wrote a round through the moved root"


@pytest.mark.parametrize(
    "case", ["created-by-this-begin", "already-there", "back-before-the-check", "unwritable-parent"]
)
def test_begin_refuses_a_root_that_vanished_before_its_open(tmp_path, capsys, monkeypatch, case):
    """A root that was already there and is gone at begin's open was taken by
    another session's sweep: exit 2, 'root moved ... re-run begin'. A root this
    begin made that is gone at its open, a failed open whose root is back by
    the time begin looks (another begin recreated it), and a parent begin
    cannot write, stay a root begin cannot create (exit 1)."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    if case in ("already-there", "back-before-the-check"):
        root.mkdir(mode=0o700)
    real = os.path.realpath(root)
    real_fchmod = review_scratch._fchmod_private_dir

    def taken_before_the_open(path, *args, **kwargs):
        if os.fspath(path) == real and os.path.isdir(real):
            if case == "back-before-the-check":
                raise FileNotFoundError(errno.ENOENT, "No such file or directory", real)
            os.rmdir(real)
        return real_fchmod(path, *args, **kwargs)

    if case == "unwritable-parent":
        if os.geteuid() == 0:
            pytest.skip("root ignores directory permissions")
        os.chmod(parent, 0o500)
    else:
        monkeypatch.setattr(review_scratch, "_fchmod_private_dir", taken_before_the_open)
    try:
        rc, out, err = run(
            capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
            "--min-free-gb", "0", "--orphan-hours", "0",
        )
    finally:
        os.chmod(parent, 0o700)
    assert out == ""
    if case == "already-there":
        assert rc == review_scratch.REFUSED, err
        assert f"review-scratch: refused: {_moved_while_opening(real)}\n" in err, err
    else:
        assert rc == review_scratch.USAGE, err
        assert f"cannot create root {_q(real)}: " in err, err
        assert "root moved" not in err, err


@pytest.mark.parametrize("when", ["before-the-pre-check", "before-the-mkdir", "replaced-before-the-mkdir"])
def test_begin_refuses_a_root_moved_after_it_saw_the_root(tmp_path, capsys, monkeypatch, when):
    """A root begin saw at its path, then moved aside by another session's sweep
    before begin's own create, is refused as moved (exit 2) rather than made
    again or replaced: begin writes no round into whatever is at the path now
    (nothing, or a fresh root of this session another begin made there), does
    not change the replacement's mode, and leaves the aside as it was."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    root.mkdir(mode=0o700)
    (root / review_scratch.SESSION_MARKER).write_text(OWN, encoding="utf-8")
    (root / "r01").mkdir(mode=0o700)
    real = os.path.realpath(root)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-0badc0de"

    def move_aside():
        os.rename(real, aside)

    made = []
    if when == "before-the-pre-check":
        real_ensure = review_scratch.ensure_private_root

        def ensure(path, *args, **kwargs):
            move_aside()
            return real_ensure(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch, "ensure_private_root", ensure)
        real_mkdir = os.mkdir

        def mkdir(path, *args, **kwargs):
            made.append(os.fspath(path))
            return real_mkdir(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch.os, "mkdir", mkdir)
    else:
        real_mkdir = os.mkdir

        def mkdir(path, *args, **kwargs):
            if os.fspath(path) == real and os.path.isdir(real) and not aside.exists():
                move_aside()
                if when == "replaced-before-the-mkdir":
                    real_mkdir(real, 0o700)
                    os.chmod(real, 0o750)  # so a chmod of the replacement shows
                    (root / review_scratch.SESSION_MARKER).write_text(OWN, encoding="utf-8")
            return real_mkdir(path, *args, **kwargs)

        monkeypatch.setattr(review_scratch.os, "mkdir", mkdir)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert (rc, out) == (review_scratch.REFUSED, ""), err
    assert f"review-scratch: refused: {_moved_while_opening(real)}\n" in err, err
    if when == "replaced-before-the-mkdir":
        assert sorted(os.listdir(real)) == [review_scratch.SESSION_MARKER], "begin wrote into the replacement"
        assert stat.S_IMODE(os.stat(real).st_mode) == 0o750, "begin changed the replacement's mode"
    else:
        assert not os.path.lexists(real), "begin made a fresh root in place of the one it saw"
    assert sorted(p.name for p in aside.iterdir()) == sorted([review_scratch.SESSION_MARKER, "r01"])
    if when == "before-the-pre-check":
        assert real not in made, "begin made the root again before refusing"


@pytest.mark.parametrize("during", ["check_session", "scan_rounds"])
def test_begin_refuses_a_root_replaced_after_it_opened_it(tmp_path, capsys, monkeypatch, during):
    """A root moved aside by another session's sweep after begin has opened and
    checked it, with a fresh root of this session made at the name before begin
    opens the root again, is refused as moved (exit 2): begin writes no round
    into the replacement and leaves the aside as it was."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    root.mkdir(mode=0o700)
    (root / review_scratch.SESSION_MARKER).write_text(OWN, encoding="utf-8")
    (root / "r01").mkdir(mode=0o700)
    real = os.path.realpath(root)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-0badc0de"
    real_step = getattr(review_scratch, during)
    swapped = []

    def swap_then_step(*args, **kwargs):
        if not swapped:
            swapped.append(True)
            os.rename(real, aside)
            os.mkdir(real, 0o700)
            (root / review_scratch.SESSION_MARKER).write_text(OWN, encoding="utf-8")
        return real_step(*args, **kwargs)

    monkeypatch.setattr(review_scratch, during, swap_then_step)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert swapped, f"begin never called {during}"
    assert (rc, out) == (review_scratch.REFUSED, ""), err
    assert "root moved" in err, err
    assert sorted(os.listdir(real)) == [review_scratch.SESSION_MARKER], "begin wrote into the replacement"
    assert sorted(p.name for p in aside.iterdir()) == sorted([review_scratch.SESSION_MARKER, "r01"])


@pytest.mark.parametrize("refusal", ["marker-mismatch", "target-round-not-a-directory"])
def test_begin_closes_its_root_descriptor_on_an_early_refusal(tmp_path, capsys, monkeypatch, refusal):
    """A begin refused after it opened its root, before the prune (a foreign
    session marker, or a target round that is not a directory), closes the root
    descriptor it holds instead of leaking it."""
    root = make_root(tmp_path, f"pact-review-{OWN}")
    if refusal == "marker-mismatch":
        (root / review_scratch.SESSION_MARKER).write_text("22222222\n", encoding="utf-8")
    else:
        (root / review_scratch.SESSION_MARKER).write_text(OWN + "\n", encoding="utf-8")
        (root / "r01").write_text("not a round", encoding="utf-8")
    opened = []
    real_ensure = review_scratch.ensure_private_root

    def ensure(*args, **kwargs):
        fd = real_ensure(*args, **kwargs)
        opened.append(fd)
        return fd

    closed = []
    real_close = os.close

    def close(fd):
        closed.append(fd)
        return real_close(fd)

    monkeypatch.setattr(review_scratch, "ensure_private_root", ensure)
    monkeypatch.setattr(review_scratch.os, "close", close)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    monkeypatch.undo()
    assert (rc, out) == (review_scratch.REFUSED, ""), err
    assert len(opened) == 1, err
    assert opened[0] in closed, f"begin leaked its root descriptor {opened[0]}: closed {closed}"


@pytest.mark.parametrize("case", ["parent-vanished", "all-made"])
def test_begin_never_recreates_a_vanished_intermediate_parent(tmp_path, capsys, monkeypatch, case):
    """begin makes each missing component 0o700 itself and the root only as
    its leaf: a parent it made that vanishes before the root is made is not
    made again, and begin exits 1 ('cannot create root'), not 2. With nothing
    vanishing, every component it made is 0o700 even under umask 002."""
    parent = sweep_parent_dir(tmp_path)
    upper = parent / "a"
    middle = upper / "b"
    root = middle / f"pact-review-{OWN}"
    middle_real = os.path.realpath(middle)
    real_fchmod = review_scratch._fchmod_private_dir

    def vanish_after_its_chmod(path, *args, **kwargs):
        fd = real_fchmod(path, *args, **kwargs)
        if case == "parent-vanished" and os.fspath(path) == middle_real:
            os.rmdir(middle_real)
        return fd

    monkeypatch.setattr(review_scratch, "_fchmod_private_dir", vanish_after_its_chmod)
    old_umask = os.umask(0o002)
    try:
        rc, out, err = run(
            capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
            "--min-free-gb", "0", "--orphan-hours", "0",
        )
    finally:
        os.umask(old_umask)
    if case == "parent-vanished":
        assert rc == review_scratch.USAGE, err
        assert out == ""
        assert f"cannot create root {_q(os.path.realpath(root))}: " in err, err
        assert "root moved" not in err, err
        assert not middle.exists(), "begin made the vanished parent again"
        assert stat.S_IMODE(upper.stat().st_mode) == 0o700
    else:
        assert rc == 0, err
        for made in (upper, middle, root):
            assert stat.S_IMODE(made.stat().st_mode) == 0o700, made


@pytest.mark.parametrize("how", ["renamed", "replaced"])
def test_begin_refuses_a_root_moved_during_its_own_sweep(tmp_path, capsys, monkeypatch, how):
    """A root moved aside after begin's first check, here during its
    sweep, is refused (exit 2) just before the round is created; no round is
    written into the moved copy, and the prune it already did is reported."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == 0, err
    # A live sweeper's aside (this PID, just changed): the sweep skips it and never renames it back.
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-{os.getpid()}-0badc0de"
    real_sweep = review_scratch.sweep_parent

    def moved_by_a_sweeper(*args, **kwargs):
        os.rename(root, aside)
        if how == "replaced":
            root.mkdir(mode=0o700)  # the same path, another directory
        return real_sweep(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "sweep_parent", moved_by_a_sweeper)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02",
        "--keep", "0", "--min-free-gb", "0",
    )
    assert rc == review_scratch.REFUSED, err
    assert out == ""
    real = os.path.realpath(parent) + f"/pact-review-{OWN}"
    assert f"review-scratch: refused: {_moved_before_round(real)}; pruned=r01" in err, err
    assert (
        "review-scratch: refused: root moved before begin could create the round (most likely another "
        f"session's sweep): {_q(real)}; re-run begin; pruned=r01"
    ) in err, err
    assert "review-scratch: sweep parent=" in err, err
    assert not (aside / "r02").exists(), "begin wrote a round into the moved root"
    assert not (root / "r02").exists(), "begin wrote a round into the directory now at the path"


def test_begin_prunes_nothing_in_a_root_moved_before_its_prune(tmp_path, capsys, monkeypatch):
    """The first re-check runs before the prune, so a root moved aside
    then keeps its rounds; the check before creating the round alone would
    still refuse, but only after pruning the moved copy."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == 0, err
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-{os.getpid()}-0badc0de"
    real_refresh = review_scratch.refresh_session_marker_at

    def moved_by_a_sweeper(*args, **kwargs):
        outcome = real_refresh(*args, **kwargs)
        os.rename(root, aside)
        return outcome

    monkeypatch.setattr(review_scratch, "refresh_session_marker_at", moved_by_a_sweeper)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02",
        "--keep", "0", "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == review_scratch.REFUSED, err
    assert out == ""
    assert (aside / "r01").is_dir(), "begin pruned a round of the moved root"
    assert "pruned=r01" not in err, err


@pytest.mark.parametrize("case", ["moved", "not-moved"])
def test_a_root_moved_before_the_low_space_extra_prune_keeps_every_round(tmp_path, capsys, monkeypatch, case):
    """With free space below the threshold, begin re-checks its root before the
    extra prune: a root a sweep moved aside after begin's first check refuses
    (exit 2) with every retained round kept in the aside and nothing pruned. A root
    that stayed put is pruned as before."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    for label in ("r01", "r02", "r03"):
        rc, _out, err = run(
            capsys, "begin", "--root", str(root), "--session", OWN, "--label", label,
            "--keep", "3", "--min-free-gb", "0", "--orphan-hours", "0",
        )
        assert rc == 0, err
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-{os.getpid()}-0badc0de"
    measures = []

    def low_then_ample(_path):
        measures.append(_path)
        if len(measures) == 1:
            if case == "moved":
                os.rename(root, aside)  # a sweep moves the root after begin's first check
            return types.SimpleNamespace(free=5 * 1024 ** 3)
        return types.SimpleNamespace(free=100 * 1024 ** 3)

    monkeypatch.setattr(review_scratch.shutil, "disk_usage", low_then_ample)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r04",
        "--keep", "4", "--min-free-gb", "15", "--orphan-hours", "0",
    )
    if case == "moved":
        assert rc == review_scratch.REFUSED, err
        assert out == ""
        assert "root moved before begin could create the round (most likely another session's sweep): " in err, err
        assert "; pruned=-" in err, err
        assert sorted(p.name for p in aside.iterdir() if p.name.startswith("r")) == ["r01", "r02", "r03"]
        assert not root.exists()
    else:
        assert rc == 0, err
        assert len(measures) == 2, measures
        assert not any((root / label).exists() for label in ("r01", "r02", "r03")), sorted(root.iterdir())
        assert (root / "r04").is_dir()


def test_a_rename_back_leaves_another_roots_failed_path_as_it_is(tmp_path, capsys, clock, monkeypatch):
    """Two stale roots whose deletes fail are both renamed back in one sweep. The
    later rename rewrites only the failed paths inside its own aside, so each
    failed path names its own restored root, not a path through the other one."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    roots = [
        make_session_root(parent, tag, age_hours=200, files=("r01/work.txt",)) for tag in ("0a1b2c3d", "0b1b2c3d")
    ]

    def fails(parent_fd, name, fd, display, warnings, touch=None):
        if touch is not None:
            touch()
        os.close(fd)
        return [(os.path.join(display, "r01", "work.txt"), PROBE_ERROR)]

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", fails)
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == review_scratch.DELETE_FAILED, err
    assert all(f"renamed it back to {_q(root)}" in err for root in roots), err
    assert sorted(item["path"] for item in payload["failed"]) == [str(root / "r01" / "work.txt") for root in roots], payload


@pytest.mark.parametrize("name", ["..x", "xx"])
def test_a_failed_entry_named_like_a_parent_path_is_remapped_and_recorded(tmp_path, capsys, clock, monkeypatch, name):
    """A failed entry at the aside's top level whose name starts with '..' (here
    '..x') is inside the aside like any other: it is named under the restored root
    and recorded as the stuck entry, as the plain name 'xx' beside it is."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200, files=(name,))

    def fails(parent_fd, entry_name, fd, display, warnings, touch=None):
        if touch is not None:
            touch()
        os.close(fd)
        return [(os.path.join(display, name), PROBE_ERROR)]

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", fails)
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == review_scratch.DELETE_FAILED and f"renamed it back to {_q(root)}" in err, err
    assert payload["failed"] == [{"path": str(root / name), "error": PROBE_ERROR}], payload
    assert _own_cache(parent)[root.name]["entry"]["path"] == name


def test_a_failed_path_at_the_asides_parent_is_left_as_it_is(tmp_path, capsys, clock, monkeypatch):
    """A failed path that is exactly the aside's parent directory is outside the
    aside: the rename back leaves it named as it is, not under the restored root,
    and records no stuck entry for it."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)

    def fails(parent_fd, entry_name, fd, display, warnings, touch=None):
        if touch is not None:
            touch()
        os.close(fd)
        return [(os.path.dirname(display), PROBE_ERROR)]

    monkeypatch.setattr(review_scratch, "remove_pinned_tree", fails)
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == review_scratch.DELETE_FAILED and f"renamed it back to {_q(root)}" in err, err
    assert payload["failed"] == [{"path": str(parent), "error": PROBE_ERROR}], payload
    assert "entry" not in _own_cache(parent)[root.name]


def test_the_low_space_refusal_names_what_the_prune_before_it_did(tmp_path, capsys, monkeypatch):
    """A root moved before the low-space extra prune refuses with the labels the
    regular prune already removed, the entry it could not remove and the sweep's
    lines, as at the check before creating the round."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    for label in ("r01", "r02", "r03", "r04"):
        rc, _out, err = run(
            capsys, "begin", "--root", str(root), "--session", OWN, "--label", label,
            "--keep", "4", "--min-free-gb", "0", "--orphan-hours", "0",
        )
        assert rc == 0, err
    (root / "r01" / "stuck.txt").write_text("x", encoding="utf-8")
    for i, label in enumerate(("r01", "r02", "r03", "r04"), start=1):
        os.utime(root / label, (i * 1000, i * 1000))  # r01 oldest, so the regular prune reaches it
    real_unlink = os.unlink

    def stuck_unlink(path, *args, **kwargs):
        if path == "stuck.txt":
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_unlink(path, *args, **kwargs)

    aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-{os.getpid()}-0badc0de"
    measures = []

    def low(_path):
        measures.append(_path)
        if len(measures) == 1:
            os.rename(root, aside)  # a sweep moves the root after the regular prune
        return types.SimpleNamespace(free=5 * 1024 ** 3)

    monkeypatch.setattr(review_scratch.os, "unlink", stuck_unlink)
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", low)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r05",
        "--keep", "3", "--min-free-gb", "15", "--orphan-hours", "0",
    )
    assert rc == review_scratch.REFUSED, err
    assert out == ""
    refusal = next(line for line in err.splitlines() if "root moved before begin could create the round" in line)
    assert "; pruned=r02;" in refusal, refusal
    assert re.search(r'; failed="\S*/r01/stuck\.txt": "PermissionError', refusal), refusal
    assert "review-scratch: sweep parent=" in err, err
    assert (aside / "r03").is_dir() and (aside / "r04").is_dir() and (aside / "r01" / "stuck.txt").is_file()


def test_a_root_moved_during_the_sweep_reports_what_the_prune_left(tmp_path, capsys, monkeypatch):
    """The refusal before creating the round carries the
    prune's failed= leftovers too, so a round begin could not delete is named."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    rc, _out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--min-free-gb", "0", "--orphan-hours", "0",
    )
    assert rc == 0, err
    (root / "r01" / "stuck.txt").write_text("x", encoding="utf-8")
    real_unlink = os.unlink

    def stuck_unlink(path, *args, **kwargs):
        if path == "stuck.txt":
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_unlink(path, *args, **kwargs)

    aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-{os.getpid()}-0badc0de"
    real_sweep = review_scratch.sweep_parent

    def moved_by_a_sweeper(*args, **kwargs):
        os.rename(root, aside)
        return real_sweep(*args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "unlink", stuck_unlink)
    monkeypatch.setattr(review_scratch, "sweep_parent", moved_by_a_sweeper)
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r02",
        "--keep", "0", "--min-free-gb", "0",
    )
    assert rc == review_scratch.REFUSED, err
    assert out == ""
    refusal = next(line for line in err.splitlines() if "root moved before begin could create the round" in line)
    assert re.search(r'; failed="\S*/r01/stuck\.txt": "PermissionError', refusal), refusal
    assert not (aside / "r02").exists()


def test_a_lane_begin_refuses_a_root_moved_before_the_round(tmp_path, capsys, monkeypatch):
    """A begin --lane runs no sweep but still re-checks its root just
    before creating the round; a root moved after its first check is refused."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}{OWN}-{os.getpid()}-0badc0de"
    real_measure = review_scratch.measure_free
    swept = []

    def moved_by_a_sweeper(path):
        os.rename(root, aside)
        return real_measure(path)

    monkeypatch.setattr(review_scratch, "measure_free", moved_by_a_sweeper)
    monkeypatch.setattr(review_scratch, "sweep_parent", lambda *a, **k: swept.append(a))
    rc, out, err = run(
        capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01",
        "--lane", "cold", "--min-free-gb", "0",
    )
    assert rc == review_scratch.REFUSED, err
    assert out == ""
    assert swept == []
    real = os.path.realpath(parent) + f"/pact-review-{OWN}"
    assert f"review-scratch: refused: {_moved_before_round(real)}; pruned=-" in err, err
    assert not (aside / "r01").exists(), "begin --lane wrote a round into the moved root"


def _fresh_root_warning(parent, tag, named):
    """The warning a sweep gives when it deletes a moved-aside root whose session
    has since made a fresh root under the same name, as an exact pattern; named is
    how it names what it deleted."""
    fresh_path = f"{parent}/pact-review-{tag}"
    aside = re.escape(named)
    fresh = re.escape(_q(fresh_path))
    return re.compile(
        rf"^review-scratch: warning: sweep deleted {aside}, judged idle past the "
        rf"orphan age, while its session has made a fresh root at {fresh}; that session's "
        rf"earlier rounds are lost$",
        re.MULTILINE,
    )


@pytest.mark.parametrize("kind", ["root", "leftover"])
@pytest.mark.parametrize("case", ["fresh-root", "no-fresh-root", "delete-failed"])
def test_a_root_remade_after_the_move_is_kept_and_the_lost_rounds_are_warned(
    tmp_path, capsys, clock, monkeypatch, kind, case
):
    """A begin that starts after the sweep moved its root aside makes a
    fresh root at the name. The sweep still deletes the dead aside, keeps the
    fresh root, and warns that the old root's rounds are lost; with no fresh root,
    or when the delete fails, there is no such warning."""
    tag = "0a1b2c3d"
    parent = sweep_parent_dir(tmp_path)
    if kind == "root":
        moved = make_session_root(parent, tag, age_hours=200)
    else:
        moved = _dead_leftover(monkeypatch, parent)
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def judge(*args, **kwargs):
        calls.append(args[1])
        if len(calls) == 2 and case != "no-fresh-root":  # the re-check after the rename
            fresh = parent / f"pact-review-{tag}"
            fresh.mkdir(mode=0o700)
            (fresh / review_scratch.SESSION_MARKER).write_text(tag + "\n", encoding="utf-8")
        return real_judge(*args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    if case == "delete-failed":
        monkeypatch.setattr(
            review_scratch, "remove_pinned_tree",
            lambda parent_fd, name, fd, display, warnings, touch=None: [(display, "PermissionError: no")],
        )
    rc, payload, err = _sweep(capsys, parent)
    assert len(calls) == 2, calls
    # A root it moved aside itself is named by its own path; a leftover by the name it was found under.
    named = f"the earlier root at {_q(f'{parent}/pact-review-{tag}')}" if kind == "root" else _q(moved)
    warned = _fresh_root_warning(parent, tag, named).findall(err)
    if case == "delete-failed":
        assert rc == review_scratch.DELETE_FAILED, err
        assert warned == [], err
        return
    assert rc == 0, err
    assert payload["swept"] == [str(moved)], payload
    asides = [p.name for p in parent.iterdir() if p.name.startswith(review_scratch.SWEEPING_PREFIX)]
    assert asides == [], asides
    if case == "fresh-root":
        assert len(warned) == 1, err
        assert (parent / f"pact-review-{tag}" / review_scratch.SESSION_MARKER).is_file()
    else:
        assert warned == [], err
        assert "fresh root" not in err, err


@pytest.mark.parametrize("when", ["before-delete", "after-delete", "before-delete-then-gone"])
@pytest.mark.parametrize("what", ["directory", "file", "symlink"])
def test_the_name_is_checked_before_and_after_the_delete(tmp_path, capsys, clock, monkeypatch, when, what):
    """An entry made at the moved root's name before or during the delete
    is reported once: a directory as a fresh root whose session lost its rounds,
    anything else as a non-directory entry, which is left as it is."""
    tag = "0a1b2c3d"
    parent = sweep_parent_dir(tmp_path)
    moved = make_session_root(parent, tag, age_hours=200)
    at_name = parent / f"pact-review-{tag}"

    def take_the_name():
        if what == "directory":
            at_name.mkdir(mode=0o700)
        elif what == "file":
            at_name.write_text("keep", encoding="utf-8")
        else:
            at_name.symlink_to(tmp_path / "elsewhere")

    real_judge = review_scratch.judge_liveness_fd
    real_remove = review_scratch.remove_pinned_tree
    calls = []

    def judge(*args, **kwargs):
        calls.append(args[1])
        if len(calls) == 2 and when != "after-delete":
            take_the_name()
        return real_judge(*args, **kwargs)

    def remove(*args, **kwargs):
        failures = real_remove(*args, **kwargs)
        if when == "after-delete":
            take_the_name()
        elif when == "before-delete-then-gone":
            # The entry seen just before the delete is gone by its end: the first check alone reports it.
            at_name.rmdir() if what == "directory" else at_name.unlink()
        return failures

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", judge)
    monkeypatch.setattr(review_scratch, "remove_pinned_tree", remove)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(moved)], payload
    aside = re.escape(f"the earlier root at {_q(at_name)}")
    head = rf"^review-scratch: warning: sweep deleted {aside}, judged idle past the orphan age, "
    named = re.escape(_q(at_name))
    gone = when == "before-delete-then-gone"  # only the check before the delete saw it: past tense
    if what == "directory":
        made = "had made" if gone else "has made"
        line = head + rf"while its session {made} a fresh root at {named}; that session's earlier rounds are lost$"
    else:
        line = head + rf"while a non-directory entry {'was' if gone else 'is'} at {named}$"
    warnings = [w for w in err.splitlines() if "judged idle past the orphan age" in w]
    assert len(warnings) == 1 and re.fullmatch(line, warnings[0]), err
    if when == "before-delete-then-gone":
        assert not os.path.lexists(at_name)
    elif what == "directory":
        assert at_name.is_dir() and not at_name.is_symlink()
    elif what == "file":
        assert at_name.read_text(encoding="utf-8") == "keep"
    else:
        assert at_name.is_symlink() and os.readlink(at_name) == str(tmp_path / "elsewhere")


# --- Begin's open-failure refusal, cache-entry validation, finish hint, --help ---


def _moving_root_at(monkeypatch, step, how):
    """Patch begin's STEP ("ensure_private_root" or "scan_rounds") so another
    session's sweep takes the root there; returns the aside path it moves to."""
    real = getattr(review_scratch, step)
    taken = {}

    def take(root):
        aside = Path(os.path.dirname(root)) / f"{review_scratch.SWEEPING_PREFIX}{OWN}-424242-0badc0de"
        if how == "removed":
            shutil.rmtree(root)
        else:
            os.rename(root, aside)
        taken["aside"] = aside

    def patched(root, *args, **kwargs):
        if step == "ensure_private_root":
            result = real(root, *args, **kwargs)
            take(root)
            return result
        if how == "raises":
            take(root)
            raise OSError(errno.ENOENT, "No such file or directory", root)
        result = real(root, *args, **kwargs)
        take(root)
        return result

    monkeypatch.setattr(review_scratch, step, patched)
    return taken


@pytest.mark.parametrize(
    "step, how",
    [
        ("ensure_private_root", "removed"),
        ("ensure_private_root", "renamed"),
        ("scan_rounds", "raises"),
    ],
    ids=["removed-before-check", "moved-before-check", "moved-during-scan"],
)
def test_begin_refuses_a_root_taken_while_it_was_opening_or_reading_it(tmp_path, capsys, monkeypatch, step, how):
    """A root another session's sweep removes or moves aside right after begin
    opens it, or moves aside while begin's round scan reads it, so that begin's
    marker check or round scan fails, is refused (exit 2) with the 'while begin
    was opening or reading it' re-run advice, never a bare read or open error."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    taken = _moving_root_at(monkeypatch, step, how)
    rc, out, err = run(capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--orphan-hours", "0")
    assert rc == review_scratch.REFUSED, err
    assert out == ""
    assert f"review-scratch: refused: {_moved_while_opening(str(root))}\n" in err, err
    assert f"review-scratch: refused: {_peer_review_trigger('root moved')} while " in err, err
    assert "aside" in taken and not root.exists()
    assert how == "removed" or not (taken["aside"] / "r01").exists()


def test_begin_refuses_a_root_moved_after_its_scan_with_the_before_round_text(tmp_path, capsys, monkeypatch):
    """A root another session's sweep moves aside right after begin's round scan
    succeeds is caught at begin's check before the prune and refused (exit 2)
    with the 'before begin could create the round' re-run advice; no round is
    written into the aside."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    taken = _moving_root_at(monkeypatch, "scan_rounds", "renamed")
    rc, out, err = run(capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--orphan-hours", "0")
    assert rc == review_scratch.REFUSED, err
    assert out == ""
    assert f"review-scratch: refused: {_moved_before_round(str(root))}\n" in err, err
    assert f"review-scratch: refused: {_peer_review_trigger('root moved')} before " in err, err
    assert "aside" in taken and not root.exists()
    assert not (taken["aside"] / "r01").exists()


@pytest.mark.parametrize("name", ["same-directory", "another-directory"])
@pytest.mark.parametrize("step", ["check_session", "scan_rounds"])
def test_a_refusal_for_a_root_still_at_its_path_keeps_its_own_text(tmp_path, capsys, monkeypatch, step, name):
    """Only a root that left its path gets the re-run advice. A refusal from
    the marker check or the scan keeps its own text while the root's name still
    holds the directory begin opened; when the name holds another directory
    (another session's sweep moved the root aside and a begin made a fresh one
    there), it is the moved-root refusal (exit 2), not the original."""
    parent = sweep_parent_dir(tmp_path)
    root = parent / f"pact-review-{OWN}"
    root.mkdir(mode=0o700)
    real = os.path.realpath(root)
    aside = parent / f"{review_scratch.SWEEPING_PREFIX}0a1b2c3d-424242-0badc0de"
    if step == "check_session":
        (root / review_scratch.SESSION_MARKER).write_text("deadbeef\n", encoding="utf-8")
        original = f"session marker 'deadbeef' does not match --session '{OWN}': {_q(real)}"
    else:
        original = f"cannot read root {_q(real)}"
    real_step = getattr(review_scratch, step)

    def refused(*args, **kwargs):
        if name == "another-directory":
            os.rename(real, aside)
            os.mkdir(real, 0o700)
        if step == "scan_rounds":
            raise OSError(errno.EIO, "Input/output error", real)
        return real_step(*args, **kwargs)

    monkeypatch.setattr(review_scratch, step, refused)
    rc, out, err = run(capsys, "begin", "--root", str(root), "--session", OWN, "--label", "r01", "--orphan-hours", "0")
    assert (rc, out) == (review_scratch.REFUSED, ""), err
    if name == "same-directory":
        assert original in err, err
        assert "root moved" not in err, err
    else:
        assert f"review-scratch: refused: {_moved_while_opening(real)}\n" in err, err
        assert original not in err, err
        assert os.listdir(real) == [], "begin wrote into the directory now at the name"


_ENTRY = {"path": "r01/stuck.txt", "dev": 1, "ino": 2}


def _cache_record(**extra):
    record = {"dev": 1, "ino": 2, "mtime_ns": 3, "ctime_ns": 4, "reason": review_scratch.CANNOT_DELETE_REASON, "when": NOW}
    record.update(extra)
    return record


def _read_cache_with(tmp_path, records):
    own = tmp_path / "own"
    own.mkdir(mode=0o700)
    (own / review_scratch.SWEEP_CACHE).write_text(json.dumps(records), encoding="utf-8")
    fd = os.open(own, os.O_RDONLY | os.O_DIRECTORY)
    try:
        return review_scratch._read_sweep_cache(fd, str(tmp_path))
    finally:
        os.close(fd)


@pytest.mark.parametrize(
    "entry",
    [
        5,
        {**_ENTRY, "path": 5},
        {**_ENTRY, "path": "r01/a\u0000b"},
        {**_ENTRY, "path": "/etc/passwd"},
        {**_ENTRY, "path": "../outside"},
        {**_ENTRY, "path": "r01/../../outside"},
        {**_ENTRY, "path": ""},
        {**_ENTRY, "path": "."},
        {**_ENTRY, "dev": True},
        {**_ENTRY, "ino": "2"},
        {"path": "r01/stuck.txt", "dev": 1},
    ],
    ids=["not-a-dict", "int-path", "nul", "absolute", "dotdot", "inner-dotdot", "empty", "dot", "bool-dev", "str-ino", "no-ino"],
)
def test_a_malformed_stuck_entry_is_dropped_and_its_record_kept(tmp_path, entry):
    """A cache record whose entry is malformed reads as a record with
    no entry, so it is matched by its four stamps, never by a path the sweep
    would stat outside the aside or choke on."""
    records = _read_cache_with(tmp_path, {"pact-review-0a1b2c3d": _cache_record(entry=entry)})
    assert records == {"pact-review-0a1b2c3d": _cache_record()}


@pytest.mark.parametrize(
    "when",
    [10 ** 400, True, -1, float("inf"), float("nan"), 2 ** 53, "5"],
    ids=["huge-int", "bool", "negative", "inf", "nan", "2**53", "str"],
)
def test_a_cache_record_with_an_absurd_time_reads_as_no_record(tmp_path, when):
    """A record time that is not a finite number in [0, 2**53) drops
    the whole record, so the sweep walks the root as if there were no cache."""
    records = _read_cache_with(tmp_path, {"pact-review-0a1b2c3d": _cache_record(reason="walk-limit", when=when)})
    assert records == {}


@pytest.mark.parametrize("when", [5, 5.5, NOW], ids=["int", "float", "now"])
def test_a_cache_record_with_a_plain_time_is_kept(tmp_path, when):
    """Control for the absurd-time arm."""
    records = _read_cache_with(tmp_path, {"pact-review-0a1b2c3d": _cache_record(reason="walk-limit", when=when)})
    assert records["pact-review-0a1b2c3d"]["when"] == when


@pytest.mark.parametrize("command", ["begin", "sweep"])
def test_a_cache_record_dated_beyond_any_float_does_not_stop_the_sweep(tmp_path, capsys, monkeypatch, command):
    """A record whose time overflows a float (10**400) is dropped, so
    begin and the sweep command both walk and remove the stale root it names.
    The clock is a float, as time.time() is, so an unchecked 10**400 overflows."""
    monkeypatch.setattr(review_scratch, "_now", lambda: float(NOW))
    parent = sweep_parent_dir(tmp_path)
    own = make_session_root(parent, OWN)
    stale = make_session_root(parent, "0a1b2c3d", age_hours=200)
    st = os.stat(stale)
    record = {
        "dev": st.st_dev, "ino": st.st_ino, "mtime_ns": st.st_mtime_ns, "ctime_ns": st.st_ctime_ns,
        "reason": "walk-limit", "when": 10 ** 400,
    }
    (own / review_scratch.SWEEP_CACHE).write_text(json.dumps({stale.name: record}), encoding="utf-8")
    if command == "sweep":
        rc, payload, err = _sweep(capsys, parent)
        swept = payload["swept"]
    else:
        rc, out, err = run(
            capsys, "begin", "--root", str(own), "--session", OWN, "--label", "r01", "--min-free-gb", "0",
        )
        swept = json.loads(out)["swept"]
    assert rc == 0, err
    assert swept == [str(stale)]
    assert not stale.exists()


def test_a_valid_stuck_entry_is_kept(tmp_path):
    """Control for the malformed-entry arm."""
    records = _read_cache_with(tmp_path, {"pact-review-0a1b2c3d": _cache_record(entry=_ENTRY)})
    assert records["pact-review-0a1b2c3d"]["entry"] == _ENTRY


def test_a_stuck_entry_that_cannot_be_stat_ed_does_not_match(tmp_path):
    """A NUL in an entry's path (ValueError from os.stat) is a
    mismatch, never an exception out of the sweep."""
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert review_scratch._stuck_entry_matches({"entry": {**_ENTRY, "path": "a\0b"}}, fd) is False
    finally:
        os.close(fd)


@pytest.mark.parametrize(
    "record, changed, expected",
    [
        (_cache_record(), {}, True),
        (_cache_record(), {"ctime_ns": 5}, False),
        (_cache_record(), {"mtime_ns": 5}, False),
        (_cache_record(entry=_ENTRY), {"ctime_ns": 5, "mtime_ns": 5}, True),
        (_cache_record(reason="walk-limit"), {"ctime_ns": 5}, False),
    ],
    ids=["entry-less-unchanged", "entry-less-renamed", "entry-less-touched", "pinned-renamed", "walk-limit-renamed"],
)
def test_a_cannot_delete_record_without_an_entry_needs_all_four_stamps(record, changed, expected):
    """A cannot-delete record that names no stuck entry (the aside
    itself would not go, or its entry was dropped as malformed) matches only
    while device, inode and both times are unchanged, so after another
    sweeper's rename the next sweep tries the delete again."""
    fst = types.SimpleNamespace(**{"st_" + key: value for key, value in {"dev": 1, "ino": 2, "mtime_ns": 3, "ctime_ns": 4, **changed}.items()})
    assert review_scratch._sweep_cache_hit(record, fst, NOW, 96 * HOUR) is expected


@pytest.mark.parametrize(
    "source, hours, suffix",
    [
        ("default", "96", ""), ("flag", "48", " --orphan-hours 48"), ("env", "48", ""),
        ("env-96", "96", ""), ("env-fraction", "36.5", ""),
        ("flag-fraction", "100.0000004", " --orphan-hours 100.0000004"),
    ],
)
def test_the_finish_hint_repeats_only_a_given_orphan_age(tmp_path, capsys, monkeypatch, source, hours, suffix):
    """The command an exit-3 begin gives to finish a budget-stopped sweep
    repeats --orphan-hours, exactly, only when begin was given it; otherwise
    the command takes its age from PACT_REVIEW_ORPHAN_HOURS, as sweep and
    wrap-up do. The refusal still states the age begin used."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    calls = iter([0.0])
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: next(calls, 1e9))  # deadline 20, then spent
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    monkeypatch.delenv("PACT_REVIEW_ORPHAN_HOURS", raising=False)
    extra = []
    if source.startswith("flag"):
        extra = ["--orphan-hours", "100.0000004" if source == "flag-fraction" else "48"]
    elif source.startswith("env"):
        monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", {"env": "48", "env-96": "96", "env-fraction": "36.5"}[source])
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, "0a1b2c3d", age_hours=200)
    rc, out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r01", "--min-free-gb", "15", *extra,
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    finish = f"python3 {shlex.quote(os.path.abspath(review_scratch.__file__))} sweep --session {OWN} --parent {shlex.quote(str(parent))}"
    assert f"to finish it run: {finish}{suffix}\n" in err, err
    assert err.count("--orphan-hours") == (1 if suffix else 0), err
    assert f"are swept after {hours} h idle" in err, err
    assert f"orphan_hours={hours} " in err, err


def test_the_finish_command_keeps_the_age_begin_used_when_the_environment_names_another(tmp_path, capsys, monkeypatch):
    """For a begin given --orphan-hours 96, run as printed in a shell whose
    PACT_REVIEW_ORPHAN_HOURS is 24, the finish command still sweeps at 96 h, so
    a root idle 30 h that begin judged live is kept."""
    monkeypatch.setattr(review_scratch, "_now", lambda: NOW)
    calls = iter([0.0])
    monkeypatch.setattr(review_scratch, "_monotonic", lambda: next(calls, 1e9))  # budget spent at once
    monkeypatch.setattr(review_scratch.shutil, "disk_usage", lambda _p: types.SimpleNamespace(free=1))
    monkeypatch.setenv("PACT_REVIEW_ORPHAN_HOURS", "24")
    parent = sweep_parent_dir(tmp_path)
    idle = make_session_root(parent, "0a1b2c3d", age_hours=30)
    rc, _out, err = run(
        capsys, "begin", "--root", str(parent / f"pact-review-{OWN}"), "--session", OWN,
        "--label", "r01", "--min-free-gb", "15", "--orphan-hours", "96",
    )
    assert rc == review_scratch.BELOW_THRESHOLD, err
    match = re.search(r"to finish it run: (python3 .*)$", err, re.MULTILINE)
    assert match, err
    argv = shlex.split(match.group(1))
    assert argv[-2:] == ["--orphan-hours", "96"], argv
    rc, out, sweep_err = run(capsys, *argv[2:])
    assert rc == 0, sweep_err
    assert json.loads(out)["swept"] == [], out
    assert idle.is_dir()


def _changelog_entry(version="4.9.9"):
    """The v4.9.9 CHANGELOG section, whitespace-collapsed. The version is literal,
    not read from plugin.json, so a later release's bump leaves these pins on the
    notes they were written for."""
    text = (Path(__file__).resolve().parents[2] / "CHANGELOG.md").read_text(encoding="utf-8")
    start = text.index(f"## v{version}:")
    end = text.find("\n## ", start + 1)
    return " ".join(text[start:end if end != -1 else None].split())


def test_the_changelog_states_only_single_link_files_keep_a_root_live():
    """A hardlinked file is never evidence, so the release note must not
    say any file keeps a root live."""
    entry = _changelog_entry()
    assert (
        "A root stays live while any single-link file in it was modified or changed, or any directory below it was "
        "modified, within the orphan age." in entry
    )
    assert "any file in it" not in entry


def _days(hours):
    return "a day" if hours == 24 else f"{hours / 24:g} days"


@pytest.mark.parametrize(
    "phrase",
    [
        "A root is a candidate when its session marker names its tag or, with no marker, when it holds an "
        "`rNN` round directory.",
        "The sweep never removes this session's own root, any directory with another name, or the root of "
        "a session whose `TMPDIR` resolves elsewhere.",
        "Set the age with `--orphan-hours` or `PACT_REVIEW_ORPHAN_HOURS`. The default is "
        f"{review_scratch.DEFAULT_ORPHAN_HOURS:g} h, and no age under {review_scratch.MIN_ORPHAN_HOURS:g} "
        "h is accepted except 0, which turns the sweep off; nor is one so large that twice it in seconds is not a "
        "finite number (`orphan age is too large: twice it in seconds must be a finite number: H`). `--session` "
        "must be 8 lowercase hex characters.",
        "A file with more than one hard link never counts, and neither do the root's own times except in an "
        "empty root with no marker (below), so writes "
        "only to hard-linked files (such as git objects shared with another checkout) do not keep a root "
        "alive. Moving an old searchable directory straight into the root's top level does not count, since "
        "what it holds keeps its times. A copied single-link file counts, because a copy gets a new change "
        "time even when `cp -a` or `rsync -a` keeps its modification time; a time-preserving copy that holds "
        "no such file (only searchable directories, or hard links as `cp -al` makes) does not count when it "
        "lands at the root's top level.",
        "A root it does not remove is kept with `sweep kept \"PATH\" without judging it: REASON`.",
        "The reasons are: nothing it can date; contents dated more than "
        f"{review_scratch.FUTURE_SLACK_SECONDS / 3600:g} h ahead (in a root with a marker, removed once those "
        f"dates plus the orphan age pass); more than {review_scratch.WALK_DEPTH_LIMIT} directories deep; more than "
        f"{review_scratch.WALK_LIMIT} entries, in a round-start `begin` only; no marker and no `rNN` "
        "round; a marker naming another session; a mount point; a directory it cannot read that someone "
        "may search; or a root of yours that is group- or other-writable or on another device.",
        "For these, except contents dated ahead in a root with a marker and the entry limit (the `sweep` "
        "command, which has no entry limit, judges that root), remove the root by hand once its session has "
        "ended.",
        "An empty root with no marker is dated by its own times instead: it is swept once they are older than "
        "the orphan age, and until then its warning says it is empty; one that holds something when the sweep "
        "re-checks it after moving it aside is renamed back. "
        "Fresh contents keep it as `live after rename`; old or dated-ahead contents, or only hard-linked files, as "
        "`no-marker: not empty after rename`, unrecorded, so the next sweep judges what it holds; an unreadable "
        f"directory or a mount point as `cannot judge after rename: ...` and a tree more than "
        f"{review_scratch.WALK_DEPTH_LIMIT} directories deep "
        "as `walk-limit after rename`, both recorded and removed by hand; an error while checking that it is "
        "empty as `cannot judge after rename: ...`, unrecorded; and, in a round-start `begin`, a re-check "
        "stopped by its time budget as `sweep time budget spent`, with a budget record and listed among the roots "
        "left for the next sweep, and one stopped at its entry limit as `entry-limit after rename`, recorded, for "
        "the `sweep` command to judge. "
        "One that gets something dated ahead before its first walk is kept as `no-marker: not empty`, unrecorded. "
        "Any root the re-check renames back names its own path, not the aside's, in the reason it is kept for.",
        "A one-off error, or a root with "
        "no marker that changed within the last hour, says instead that a later sweep judges it again.",
        "A stale root it cannot delete is kept as `sweep kept \"PATH\" ... although it is stale: \"cannot "
        "delete: ERROR (cached)\"`, to be removed by hand.",
        "One whose delete stopped only on a transient error (such as running out of descriptors or "
        "memory) gets `... although it is stale: \"cannot delete: ERROR\"; not recorded, so a later sweep "
        "judges it again`.",
        "A half-deleted root is renamed back to its session root's name when its own marker names that "
        "session and the name is free: `sweep could not delete \"ASIDE\" and renamed it back to \"ROOT\", "
        "since its own marker names that session`.",
        "Each entry it failed on is printed as `sweep failed \"PATH\": \"ERROR\"`, and the summary line's "
        "`failed=` names it relative to the sweep parent (`pact-review-TAG/r01/...`).",
        "A sweep with a failed delete exits 4; a missing, unopenable or unsafe `--parent` exits 2, except "
        "when the sweep is disabled.",
        "Deleting a root whose session has since made a fresh root at its name warns `sweep deleted "
        "\"ASIDE\", judged idle past the orphan age, while its session has made a fresh root at \"ROOT\"; "
        "that session's earlier rounds are lost`.",
        "The sweep remembers, in this session's own root, roots it kept or could not finish, so a "
        "round-start `begin` skips them quietly; wrap-up removes those records with the root, so a new "
        "session judges them again.",
        "A record file that would pass 1 MiB drops its oldest records with `sweep record file would pass "
        f"{review_scratch.SWEEP_CACHE_MAX_BYTES} bytes: dropped the N oldest record(s); a later sweep "
        "judges those roots again`.",
        "Every warning, `refused:` and `error:` line the script writes JSON-quotes the paths it names outside "
        "an error's own text, so a newline or a Unicode line separator in a name cannot split a line; an "
        "error's own text shows a file name in Python's escaped repr, and argparse's usage errors echo the "
        "arguments as typed.",
        "Every `prune` names each path it could not remove once in `failed=`, and only while that path is "
        "still in the root, even one a sweep moved aside; a round gone by then is listed as pruned.",
        "A `--keep 0` root moved aside with something still left in it also reports `root=gone`, names what "
        "is left, and exits 4 when a deletion failed.",
        "The `end` and `begin` status lines (`absent=`, `removed=`, `left=`, `root=`) print their paths "
        "bare as before.",
        f"A `begin` without `--lane` also runs the sweep, within a {review_scratch.SWEEP_BUDGET_SECONDS:g} "
        "s time budget that stops its walks and moves; a delete already started finishes past it.",
        f"What the budget leaves is named in `sweep stopped at its {review_scratch.SWEEP_BUDGET_SECONDS:g} "
        "s time budget; left for the next sweep: \"PATH\"` or `sweep skipped roots whose walk overran an "
        "earlier begin's time budget; left for the sweep command: \"PATH\"`.",
        "A sweep error prints `sweep stopped: ERROR` and `begin` still creates its round.",
        "An invalid `PACT_REVIEW_ORPHAN_HOURS`, or a `--session` that is not 8 lowercase hex characters, "
        "skips the sweep with a `sweep skipped` warning. The sweep never changes `begin`'s exit.",
        "Its exit-3 refusal (free space below the threshold) states the orphan age. It names the sweep "
        "command after `to finish it run:` when the sweep left work: roots the budget left, a stale root "
        "it could not move aside, a stale root whose delete stopped only on a transient error (`could not "
        "delete N stale root(s) for a passing reason`), or a sweep stopped on an error. It names it after "
        "`to re-check them run:` for roots kept at the entry limit. It counts the roots to remove by "
        "hand, the roots left aside because their names were taken (`a sweep run "
        f"{review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h or more later judges them again`) and the "
        "roots kept for a passing reason, and it says when the sweep did not run, was disabled, or found "
        "its parent refused and what that directory needs. Each kept root counts once. It never suggests "
        "a shorter age, and a path with a non-printable character gets the command's `--session` and "
        "JSON-quoted `--parent` instead of a runnable line.",
        "It refuses with exit 2 when its root moved or was replaced while it worked: `root moved while "
        "begin was opening or reading it`, `root moved before begin could create the round`, `cannot "
        "check root`, or `root moved aside by a sweep` when the parent holds an aside of its own tag that "
        "changed within the last hour. The `root moved` refusals say to re-run `begin`; `cannot check "
        "root` gives the error.",
        "A new or renamed-back root while another earlier root of the session sits aside warns `root moved aside "
        "by a sweep: an earlier root of this session is at \"ASIDE\" while \"ROOT\" holds a newer root; ...`.",
        "A `begin` that finds no root first renames the most recently used aside whose own marker names this "
        "session (the one whose marker it refreshed last, which no sweep changes) back to the root's name, so its "
        "rounds are kept, with `begin renamed \"ASIDE\", an earlier root "
        "of this session that a sweep moved aside, back to \"ROOT\"`; it makes a new root only when there is none "
        "or the rename fails, and refuses with `root moved aside by a sweep` when the rename failed because a sweep "
        "took the aside meanwhile.",
        "A `begin --lane` that finds its round missing recreates it and warns `round LABEL was missing "
        "and this --lane begin recreated it empty: \"ROUND\"; send the rebuild message to the round's "
        "reviewers already dispatched`.",
        "A `begin` that fails while creating its round removes only the directories it made that are "
        "still empty, and names any other in `failed=`, so a concurrent same-label `begin` never loses "
        "the other run's round.",
        "`prune --keep 0` also removes the root. It removes only the rounds and its own files there (the "
        "session marker, the sweep record file and its temporary file, an empty directory named like that file or "
        "its temporary file, and in a private root a file named like a round); any other entry, a non-empty "
        "directory with one of those two names included, keeps the root, reported as `root=left` with one "
        "warning, `prune kept root \"ROOT\": it holds entries that are not rounds or review-scratch files: "
        "\"PATH\", ...`.",
        "When nothing else keeps the root, it also removes the session marker, so a later sweep keeps the root as "
        "one with no marker and no round, and the warning adds `; it removed the session marker, so a later sweep "
        "keeps the root until this session marks it again (begin, end and a prune with --keep above 0 re-create the "
        "marker); remove it by hand once those entries are no longer needed`, with no `root had no session "
        "marker; recreated` line for a marker the run removes; the clause is left out when a sweep moved the root "
        "aside during the prune.",
        "A directory at the session marker's name makes `prune` refuse (exit 2).",
        "A delete whose aside's name no longer holds the root it judged (its session's `begin` renamed it back "
        "while the sweep was stopped) stops, is not counted as swept, and warns `sweep stopped deleting "
        "\"ASIDE\": its name no longer holds the directory it judged idle, so what that directory still holds is "
        "kept where it now is`; one whose aside cannot be checked stops as a failed delete that names the error.",
        "The delete checks before each directory it removes, before each entry it removes at the top level, the "
        "marker included, and before it removes a link or file found in place of a directory it listed, so a sweep "
        "resumed after such a rename deletes either the one entry it had just checked (an empty directory, or a "
        "top-level entry such as the marker) or some files of the one directory it was emptying, or makes the one "
        "directory it was entering mode 0700.",
        "A sweep that finds the aside's name free once it has emptied the tree reports it renamed away while the "
        "directory it was deleting still exists under another name (its session's `begin` renamed it back, or it "
        "was moved), decided before the sweep lets go of that directory so a root made since cannot share its "
        "inode, and swept once it is removed (another sweeper removed it after it was emptied); on a filesystem "
        "that keeps a removed directory's link count above 0, a removed root reads as renamed away too.",
        "A re-check that finds the aside taken back the same way reports the same, not a failed rename back.",
        "A directory on another device inside the root is a failed entry (`mount point`), so the marker stays and "
        "the aside is renamed back like any failed delete.",
        "A directory at the marker's name is never removed either: that delete fails, the aside stays where it is "
        "because no marker names its session, later sweeps keep it without judging it, and it has to be removed by "
        "hand.",
        "It reports `root=left` when it cannot, and `root=gone` with a warning when a sweep moved the emptied "
        "root aside first.",
        "`prune --keep 0` now removes the whole root unless it holds entries the tool did not make, and",
        "- Peer review and wrap-up: report the sweep's refusal of its parent directory (`sweep parent must be "
        "owned by root or the current user and be sticky or not group/other-writable`) once per session, whatever "
        "path it names, with its remedy (make that directory owned by you or root, and either sticky, which keeps "
        "it usable by others, or without group and other write permission; or, if it cannot be changed, point "
        "`TMPDIR` at a directory you own that is not group- or other-writable and start a new session), and "
        "again only if it returns after the directory was fixed.",
        "Each other child it removes is named on its own line as `review-scratch: prune removed PATH (not "
        "a round)`.",
        "An `end` that finds its round absent still reports `absent=` and exits 0, and a `prune` that "
        "finds its root absent still reports `kept=- pruned=- skipped=-` and exits 0. When a sweep moved "
        "this session's root aside, both add a `root moved aside by a sweep` warning that names the aside "
        "and says to rename it back once no sweep is running, or, when a newer root holds the name, to "
        "copy what is needed out of it and never to rename it over the root.",
        "A name that holds a different directory when a delete reopens it after finding it not empty, or "
        "when a second try reopens it by name (a round that `end`, `prune` or `begin` removes, and in a "
        "kept round that `begin` clears, the round, its `tmp`, a lane or a lane's `tmp`), fails with "
        "`changed before removal` and is kept with its contents and, even at `000`, its mode; only a "
        "directory swapped in during the permission repair of one that could not be opened can still have "
        "its mode changed. No later pass of the same command removes it: `prune --keep 0` keeps that "
        "round and exits 4, `begin`'s pruning for free space skips it, and `begin` does not clear the "
        "lanes of a round its `tmp` clear refused. Below those names a second try lists each directory "
        "afresh, so a directory swapped in there between tries is deleted with the rest.",
        "A round deeper than the descriptor limit allows stops with `Too many open files`, is kept and "
        "reported (exit 4), and needs removing by hand.",
        "A caller mistake is a usage error (exit 1), checked before any safety refusal: a malformed or "
        "too-long `--session`, `--label` or `--lane`, a flag that takes a value given more than once "
        "(such as `prune --keep 5 --keep 0`), or a relative `--root` or `--parent` or one with a `..` "
        "component.",
        "An internal error exits 1 with a traceback.",
        "Inside a private root, `begin`, `end` and `prune` no longer refuse or skip a round that is "
        "group- or other-writable.",
        "Peer review: give each round a label no earlier round used and use it for every `begin` of that "
        "round. Run the cold-lane `begin` with a shell timeout of at least 10 minutes, re-run it with the "
        "same label if it is killed before printing its JSON, never stop it, and wait for it before "
        "running `end`. When a round-start `begin`'s sweep left work, run the `sweep` command after "
        "dispatching the round's reviewers, without stopping it.",
        "Peer review, exit 3: when the refusal names the sweep command, run the sweep (built from the "
        "session tag and the root's directory), run it once more if it did not finish, then retry the "
        "same `begin`; only when no command is named, or the retry exits 3 again, choose the free-space "
        "override or stop the round.",
        "Peer review, a moved root or a recreated round: wait up to 10 minutes for a named aside to go, "
        "otherwise tell the user the path, the one-hour wait and the rename-back. Re-run `begin` with the "
        "same label (and `--lane` for each warm reviewer already dispatched), and send each reviewer "
        "already dispatched a message to rebuild its scratch. On `end`'s aside warning, record the aside "
        "and tell the user it may still hold the round.",
        "Peer review, waiting on the user: say that a round with nothing written under its root for the "
        "orphan age can be removed by another session's sweep.",
        "Warm reviewers are told a scratch path is valid for one round only.",
        "Wrap-up runs `sweep` first, with a shell timeout of at least 10 minutes, never stopping it and "
        "running it once more if it ended without finishing. It then runs `prune --keep 0`, or `--keep 1` "
        "when a review round is live, never while a sweep is running.",
        "Pause and refresh: when the prune's `kept=` names a round, warn the user that a session paused "
        f"or idle for more than about {_days(review_scratch.DEFAULT_ORPHAN_HOURS)} (the default orphan "
        f"age, as little as {_days(review_scratch.MIN_ORPHAN_HOURS)} if set) can lose its review scratch "
        "to another session's cleanup.",
        "The sweep removes only roots named `pact-review-<session tag>` and the asides a sweep left "
        "behind, never a directory with any other name, such as one a reviewer made beside the roots.",
    ],
    ids=[
        "sweep-candidates", "tmpdir", "orphan-hours-usage", "hardlink-liveness", "kept-without-judging-line",
        "kept-without-judging-kinds", "hand-removal-unless-dated-ahead", "empty-no-marker-own-times",
        "one-off-unjudged", "undeletable-root-reason-quoted",
        "transient-delete-not-recorded", "failed-delete-renamed-back", "sweep-command-failed-lines",
        "sweep-exit-codes", "fresh-root-warning", "records-last-one-session", "record-file-capped",
        "warning-paths-json-quoted", "prune-failed-named-while-present", "prune-moved-aside-with-leftovers",
        "status-lines-stay-bare", "begin-sweep-budget", "budget-line-quoted",
        "any-sweep-error-creates-round", "well-formed-session-skip", "exit-3-bullet",
        "root-moved-aside-refusal", "begin-names-own-aside-beside-new-root", "begin-renames-own-aside-back", "lane-begin-recreated-round",
        "begin-creation-failure", "prune-keep-0-own-files-only", "prune-keep-0-unmarks-a-foreign-only-root",
        "prune-marker-directory-refused", "sweep-stops-a-delete-renamed-away",
        "delete-checks-each-directory-and-top-level-entry", "aside-gone-renamed-away-or-swept",
        "re-check-taken-back-reports-the-same",
        "mount-point-is-a-failed-entry", "marker-name-directory-kept-by-hand", "prune-root-gone",
        "summary-keep-0-unless-foreign", "parent-refusal-once-with-remedy", "prune-names-removed", "prune-absent-names-aside",
        "delete-changed-before-removal", "delete-time", "caller-mistake-usage", "internal-error",
        "writable-rounds-in-private-root", "label-reuse-and-open-round", "killed-begin-sweep-command",
        "moved-root-peer-review", "waiting-on-user-orphan-warning", "warm-reviewer-one-round",
        "wrapup-prune-only-waits", "pause-refresh", "why-sweep-names-only",
    ],
)
def test_the_changelog_states_each_rule(phrase):
    """Each rule of this release's notes with no other pin is bound by its load-bearing phrase."""
    assert phrase in _changelog_entry()


@pytest.mark.parametrize("phrase", [
    "96 h by default and never under",
    "names a path from inside a root JSON-quotes that path",
    "is fixed or gone", "or it stays live past those two orphan ages",
    "A walk that finds the root live past its limits does not replace the record either",
    "to restore this session's rounds", "which restores the session's rounds",
    "this `begin` discards the aside's rounds", "a begin run once the aside has been unchanged for 1 h discards them",
    "a `begin` re-run after that hour discards the rounds in the aside",
    "keeps it the same way, without renewing the record",
    "The `sweep` command stopped by an error also prints each entry it had failed on",
    "from rounds and clones that reviewers created themselves",
    "rejects as a lowercase `\\uXXXX` escape",
    "The `sweep failed` lines and the `failed=` item name the path under the restored root.",
    "A move or a time-preserving copy of an old tree into a root does not count either.",
    "For these, remove the root by hand once its session has ended.",
    "Every warning, `refused:` and `error:` line JSON-quotes the paths it names",
    "With `--keep 0` it names each path it could not remove once",
    "`prune --keep 0` now removes the whole root, and",
    "and sticky or without group and other write permission)",
    "and treat its later repeats in that session as expected",
    "A new root made while an earlier root of the session sits aside warns",
    "and in a private root a file named like a round); any other entry keeps the root",
    "nor is one too large to count in seconds", "orphan age is too large to count in seconds",
    "deletes at most some files of the one directory it was emptying",
    "some files of the one directory it was emptying. A sweep",
    "The delete checks before each directory it removes and before each entry it removes at the top level",
    "accepted except 0, which turns the sweep off. `--session`",
    "it makes a new root only when there is none or the rename fails. A new",
    "an empty directory at one of those names", "a non-empty directory at one of those names included",
    "so a later sweep keeps the root; remove it by hand",
    "reports it renamed away when its session's root name holds the directory it was deleting",
    "and swept when nothing does (another sweeper removed it after it was emptied)",
])
def test_the_changelog_drops_the_replaced_release_wording(phrase):
    """A release rule that was reworded is not stated beside its replacement."""
    assert phrase not in _changelog_entry()


@pytest.mark.parametrize("phrase", [
    "`TMPDIR` values", "suggests `--orphan-hours 24`",
    "ahead (removed once those dates", "except contents dated ahead (removed later, as above)",
    "only while that path still exists; a round gone",
    "The exit-3 refusal always states", "with `--orphan-hours` when `begin` used a non-default age",
    "can take as long as that delete", "`begin` re-checks its root just before creating the round.",
    "can take the budget plus all of those deletes", "Only a heartbeat that reaches",
    "only files and subdirectories the walk cannot read count",
    "can take the budget plus a re-check and a delete of every dead root it judged within it",
    "A root whose check ran out is recorded",
    "so a round-start `begin` can take the budget plus at most one root's delete",
    "A heartbeat or any other write that reaches the moved root",
    "is a usage error (exit 1) rather than a safety refusal (exit 2)",
    "re-run it with the same label: its sweep finishes the interrupted delete",
    "(refused with `--lane`)", "so that session's next `begin` visits it last",
    "No idle age removes it, so remove it by hand", "since the sweep never touches this session's own rounds",
    "a symlinked, non-directory, unsafe or unreadable root",
    "judges every root including recorded ones",
    "The `sweep` command checks `--parent` even when the sweep is disabled",
    "walks every root recorded as a budget overrun",
    "and `--dry-run` writes no cache, so the record stays.",
    "names the `sweep` command only when the sweep left a root unfinished or kept one",
    "least 10 minutes and re-runs it if it is cut off.",
    "except roots the sweep keeps with a warning:", "until the `sweep` command runs.",
    "When the re-run's sweep stops at its time budget",
    "a dry run and a sweep stopped by an error leave the file as it was.",
    "No idle age removes one kept for one of these lasting reasons",
    "- Reviewers are told a scratch path",
    "one with no marker and no `rNN` directory, one with unsafe permissions",
    "One with no marker and no `rNN` directory is also recorded",
    "always with `--orphan-hours` set to the exact age in use",
    "stays correct when a timed-out `begin` keeps running in the background",
    "An OS error or refusal inside a `begin`'s sweep", "any other error is no longer turned into a warning",
    "no root's first check starts", "a first check still running", "a second check still running",
    "never touches this session's own root",
    "A root the budget leaves after checking it", "whose check needs more than 20 s",
    "skips the root without checking it again", "No idle age removes one kept for any other of these lasting reasons, so",
    "one whose check overran a round-start",
    "and that writes only to hard-linked files do not keep a round alive",
    "to warn the user that a session idle past the orphan age",
    "no longer stay in the temp directory forever", "which is removed by hand",
    "one with unsafe permissions or on another device", "Another session's review or wrap-up can now remove them",
    "naming `PACT_REVIEW_ORPHAN_HOURS` beside the 96 h default",
    "live past the entry limit", "finds live only after more than 1000000 entries",
    "time budget left, is recorded in the sweeping session's own root",
    "dated by the entry that showed it live (or by",
    "which the `sweep` command then walks to the end for",
    "unless something would keep the root",
    "its existing root while it was opening it",
    "Liveness reads modification times only",
    "An aside whose name carries a PID below 1",
    "its PID was reused within the hour",
    "assumed to share a PID namespace",
    "can be taken for dead and its aside taken over",
    "a leftover aside's activity by its change time",
    "any error while walking it, and EMFILE",
    "a root kept for a one-off error (such as EMFILE while walking it) is judged again by a later sweep.",
    "only files count",
    "leaves the interrupted delete for an hour after",
    "stop that `begin` or wait for it to finish",
    "by its files only",
    "except in a leftover aside",
    "or an earlier delete that stopped partway",
    "the only directory whose time that changes is the root",
    "before the sweep's re-check, the re-check finds",
    "A searchable directory moved straight into a root's top level, or one that a copy holding no single-link file",
    "has already passed, is deleted",
    "re-check passes the directory it lands in",
    "stopped it); the `begin`'s prune of its own rounds",
    "root that adds no single-link entry or unsearchable directory",
    "when a review is left open across a long break",
    "reads each directory's whole listing before entering it",
    "running out of descriptors or memory, or an interrupted call",
    "any error while walking it except finding",
    "under its parent, checks it is the same directory,",
    "and neither do the root's own times, so",
    "s time budget. What the budget leaves",
    "until then its warning says it is empty. A one-off",
    "is renamed back and judged again by a later sweep.",
    "renamed back, as `live after rename` when",
    "and otherwise (old, dated ahead, or only hard-linked files)",
    "after rename: ...`, unrecorded. One that gets",
    "although it is stale: cannot delete: ERROR; not recorded",
])
def test_the_changelog_drops_the_wording_its_rules_replaced(phrase):
    """The wording a narrower, removed or repeated rule replaced is gone."""
    assert phrase not in _changelog_entry()


def test_no_instruction_or_release_note_says_the_sweep_deletes_nothing_in_this_sessions_root():
    """The sweep replaces and removes its own record and temporary files in this
    session's own root, so no command file and no v4.9.9 note may say it deletes
    nothing there; the rule is that it never deletes a round there."""
    phrases = ("never deletes anything in this session's own root", "deletes nothing in this session's own root")
    commands = sorted((Path(__file__).resolve().parents[1] / "commands").glob("*.md"))
    assert commands, "no command files found"
    for path in commands:
        text = " ".join(path.read_text(encoding="utf-8").split())
        assert [phrase for phrase in phrases if phrase in text] == [], path.name
    entry = _changelog_entry()
    assert [phrase for phrase in phrases if phrase in entry] == []


def test_the_sweep_help_cache_paragraph_has_no_stray_short_line(capsys):
    """The cache paragraph of `sweep --help` is wrapped evenly: no line but its
    last is shorter than half its longest line."""
    with pytest.raises(SystemExit) as stop:
        review_scratch.main(["sweep", "--help"])
    assert stop.value.code == 0
    paragraphs = re.split(r"\n[ \t]*\n", capsys.readouterr().out)
    found = [p for p in paragraphs if p.startswith("Every root or aside kept without a verdict")]
    assert len(found) == 1, "sweep --help lost its cache paragraph"
    assert " ".join(found[0].split()).endswith("a change between that check and the write is not covered."), found[0]
    lines = found[0].splitlines()
    longest = max(len(line) for line in lines)
    assert [line for line in lines[:-1] if len(line) < longest / 2] == []


def test_a_root_with_no_marker_and_no_round_warns_once_and_is_never_deleted(tmp_path, capsys, clock):
    """The no-marker keep is recorded in the sweeper's cache, so a
    later round-start begin skips it quietly while its times are unchanged; the
    sweep command still names it, a change to the root warns again, and no step
    deletes it."""
    parent = sweep_parent_dir(tmp_path)
    stuck = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("junk/f.txt",))
    kept = f"review-scratch: warning: sweep kept {_q(stuck)} without judging it: no-marker"
    advice = "; remove it by hand once its session is dead"

    def stuck_lines(err):
        return [line for line in err.splitlines() if str(stuck) in line]

    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert stuck_lines(err) == [kept + advice], err
    cache = json.loads((parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE).read_text(encoding="utf-8"))
    assert cache[stuck.name]["reason"] == "no-marker"

    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert stuck_lines(err) == [], err
    assert json.loads(out)["swept"] == []

    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[stuck.name] == "no-marker (cached)"
    assert stuck_lines(err) == [kept + " (cached)" + advice], err

    (stuck / "junk2").mkdir(mode=0o700)  # the root's times change, so the record no longer matches
    rc, out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert stuck_lines(err) == [kept + advice], err
    assert (stuck / "junk" / "f.txt").is_file() and (stuck / "junk2").is_dir()


@pytest.mark.parametrize(
    "age",
    [
        "changed-just-now",
        "one-second-inside-the-limit",
        "exactly-at-the-limit",
        "changed-over-the-limit-ago",
        "exactly-the-slack-ahead",
        "one-second-past-the-slack-ahead",
    ],
)
def test_a_no_marker_root_changed_within_the_hour_is_not_called_dead(tmp_path, capsys, monkeypatch, age):
    """A root with no marker and no rNN directory whose own change time is
    within NEW_ROOT_SECONDS may still be in the making by another session's
    begin: the sweep keeps it with a warning that gives no advice to remove it
    by hand, records nothing, and the next sweep judges it again. One changed
    longer ago, from exactly NEW_ROOT_SECONDS on, keeps the no-marker reason, the
    advice and the record. One whose change time is more than
    FUTURE_SLACK_SECONDS ahead (a clock set back) is kept and recorded as
    'no-marker: contents dated in the future', with the advice and without the
    'later sweep removes it' tail; one exactly FUTURE_SLACK_SECONDS ahead is still
    one in the making."""
    slack = review_scratch.FUTURE_SLACK_SECONDS
    later = {
        "changed-just-now": 60,
        "one-second-inside-the-limit": review_scratch.NEW_ROOT_SECONDS - 1,
        "exactly-at-the-limit": review_scratch.NEW_ROOT_SECONDS,
        "changed-over-the-limit-ago": review_scratch.NEW_ROOT_SECONDS + 60,
        "exactly-the-slack-ahead": -slack,
        "one-second-past-the-slack-ahead": -slack - 1,
    }[age]
    is_future = later < -slack
    is_new = not is_future and later < review_scratch.NEW_ROOT_SECONDS
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    young = make_session_root(parent, "0a1b2c3d", marker=False, files=("junk/f.txt",))
    # Its change time, not its modification time, says how recently it changed: the
    # modification time is set against the expected answer in each arm.
    if is_new or is_future:
        os.utime(young, (1, 1))
    else:
        ahead = time.time() + review_scratch.NEW_ROOT_SECONDS + 30
        os.utime(young, (ahead, ahead))
    changed = os.stat(young).st_ctime
    monkeypatch.setattr(review_scratch, "_now", lambda: changed + later)
    fresh = f"no-marker, changed within the last {review_scratch.NEW_ROOT_SECONDS / 3600:g} h"
    assert review_scratch.NEW_ROOT_REASON == fresh
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    lines = [line for line in err.splitlines() if str(young) in line]
    cache = _own_cache(parent)
    if is_future:
        dated_ahead = "no-marker: contents dated in the future"
        assert review_scratch.NO_MARKER_FUTURE_REASON == dated_ahead
        assert _reasons(payload)[young.name] == dated_ahead, payload
        assert lines == [_kept_line(young, dated_ahead).rstrip("\n")], err
        assert cache[young.name]["reason"] == dated_ahead, cache
    elif is_new:
        assert _reasons(payload)[young.name] == fresh, payload
        assert lines == [
            f"review-scratch: warning: sweep kept {_q(young)} without judging it: {fresh}; another session's "
            "begin may still be making it, so a later sweep judges it again"
        ], err
        assert young.name not in cache, cache
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert _reasons(payload)[young.name] == fresh, payload
    else:
        assert _reasons(payload)[young.name] == "no-marker", payload
        assert lines == [_kept_line(young, "no-marker").rstrip("\n")], err
        assert cache[young.name]["reason"] == "no-marker", cache
    assert (young / "junk" / "f.txt").is_file()


def test_an_unsafe_root_of_yours_warns_once_until_its_record_lapses(tmp_path, capsys, monkeypatch):
    """A group-writable root of yours is recorded like a no-marker root: a
    round-start begin warns once, then skips it quietly while the record holds,
    and the sweep command reports it '(cached)' every run. The record keeps its
    first time, so it lapses at the orphan age and the next begin warns again."""
    now = [NOW]
    monkeypatch.setattr(review_scratch, "_now", lambda: now[0])
    parent = sweep_parent_dir(tmp_path)
    loose = make_session_root(parent, "0a1b2c3d", age_hours=1)
    os.chmod(loose, 0o770)
    kept = _kept_line(loose, "group/other-writable")
    cached = _kept_line(loose, "group/other-writable (cached)")

    def loose_lines(err):
        return [line + "\n" for line in err.splitlines() if str(loose) in line]

    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert loose_lines(err) == [kept], err
    assert _own_cache(parent)[loose.name]["reason"] == "group/other-writable"
    assert _own_cache(parent)[loose.name]["when"] == NOW

    now[0] = NOW + 10 * HOUR
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert loose_lines(err) == [], err
    assert _own_cache(parent)[loose.name]["when"] == NOW, "a cache hit re-dated the record"

    for _ in range(2):
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert _reasons(payload)[loose.name] == "group/other-writable (cached)"
        assert loose_lines(err) == [cached], err

    now[0] = NOW + 97 * HOUR  # past the orphan age since the first record
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0, err
    assert loose_lines(err) == [kept], err
    assert loose.is_dir()


def _patch_cache_write(monkeypatch, step):
    """Route the sweep cache's os.write calls through step(fd, data, calls)."""
    real_write = os.write
    calls = []
    files = set()

    def write(fd, data):
        st = os.fstat(fd)
        key = (st.st_dev, st.st_ino)
        if fd > 2 and stat.S_ISREG(st.st_mode) and (key in files or bytes(data[:1]) == b"{"):
            files.add(key)
            calls.append(len(data))
            if len(calls) > 10000:
                raise RuntimeError("the cache write never ended")
            return step(fd, data, real_write)
        return real_write(fd, data)

    monkeypatch.setattr(review_scratch.os, "write", write)
    return calls


def test_a_short_cache_write_is_retried_until_the_whole_file_is_written(tmp_path, capsys, clock, monkeypatch):
    """os.write may write less than it was given; the cache is written in
    full, so the next sweep reads a complete record."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    kept = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("loose.txt",))
    calls = _patch_cache_write(monkeypatch, lambda fd, data, real: real(fd, bytes(data[:1])))
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert len(calls) > 1, calls
    assert _own_cache(parent)[kept.name]["reason"] == "no-marker"
    assert [p.name for p in (parent / f"pact-review-{OWN}").iterdir() if p.name.endswith(".tmp")] == []


def test_a_failed_cache_write_leaves_the_old_file_in_place(tmp_path, capsys, clock, monkeypatch):
    """A write that makes no progress raises EIO inside the writer: the old
    file stays byte for byte, the temp file is removed and the sweep exits 0."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    kept = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("loose.txt",))
    gone = parent / "pact-review-0f0f0f0f"
    gone.mkdir(mode=0o700)
    _write_own_cache(parent, {gone.name: _record_for(gone, "no-marker")})
    gone.rmdir()
    cache = parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE
    before = cache.read_bytes()
    calls = _patch_cache_write(monkeypatch, lambda fd, data, real: 0)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert len(calls) == 1, calls  # one try, then EIO
    assert _reasons(payload)[kept.name] == "no-marker", payload
    assert cache.read_bytes() == before
    assert [p.name for p in cache.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_a_cache_that_cannot_be_encoded_leaves_no_tmp(tmp_path, monkeypatch):
    """The records are encoded before the temp file is opened, so an error
    from the encoder leaves no temp file and the old cache as it was."""
    own = tmp_path / f"pact-review-{OWN}"
    own.mkdir(mode=0o700)
    cache = own / review_scratch.SWEEP_CACHE
    cache.write_bytes(b"{}")
    before = cache.read_bytes()

    def unencodable(*_args, **_kwargs):
        raise ValueError("cannot encode")

    own_fd = os.open(own, os.O_RDONLY | os.O_DIRECTORY)
    try:
        seen = review_scratch._sweep_cache_identity(own_fd)
        monkeypatch.setattr(review_scratch, "json", types.SimpleNamespace(dumps=unencodable))
        with pytest.raises(ValueError, match="cannot encode"):
            review_scratch._write_sweep_cache(own_fd, {"pact-review-0a1b2c3d": {"reason": "no-marker"}}, {}, seen, [])
    finally:
        os.close(own_fd)
    assert sorted(p.name for p in own.iterdir()) == [review_scratch.SWEEP_CACHE]
    assert cache.read_bytes() == before


def _numbered_record(i):
    return {"dev": 1, "ino": i, "mtime_ns": i, "ctime_ns": i, "reason": "no-marker", "when": 1000 + i}


@pytest.mark.parametrize("count", [3, 60])
def test_the_cache_writer_keeps_the_newest_records_within_the_read_limit(tmp_path, monkeypatch, count):
    """Records that would pass SWEEP_CACHE_MAX_BYTES are dropped oldest first by
    their time, as many as needed and no more, with one warning; the file then
    reads back non-empty. Under the limit nothing is dropped or warned."""
    monkeypatch.setattr(review_scratch, "SWEEP_CACHE_MAX_BYTES", 2048)
    own = tmp_path / f"pact-review-{OWN}"
    own.mkdir(mode=0o700)
    records = {f"pact-review-{i:08x}": _numbered_record(i) for i in range(count)}
    warnings = []
    own_fd = os.open(own, os.O_RDONLY | os.O_DIRECTORY)
    try:
        seen = review_scratch._sweep_cache_identity(own_fd)
        review_scratch._write_sweep_cache(own_fd, dict(records), {}, seen, warnings)
        read = review_scratch._read_sweep_cache(own_fd, str(tmp_path))
    finally:
        os.close(own_fd)
    size = (own / review_scratch.SWEEP_CACHE).stat().st_size
    assert size <= 2048, size
    if count == 3:
        assert read == records and warnings == [], warnings
        return
    newest = sorted(records, key=lambda name: records[name]["when"], reverse=True)
    kept = len(read)
    assert 0 < kept < count, kept
    assert set(read) == set(newest[:kept]), sorted(read)
    one_more = {name: records[name] for name in newest[: kept + 1]}
    assert len(json.dumps(one_more, sort_keys=True).encode("utf-8")) > 2048
    assert warnings == [
        "review-scratch: warning: sweep record file would pass 2048 bytes: "
        f"dropped the {count - kept} oldest record(s); a later sweep judges those roots again"
    ], warnings


def test_the_cache_writer_measures_the_limit_in_encoded_bytes(tmp_path, monkeypatch):
    """The limit counts the file's UTF-8 bytes, not its characters: with
    non-ASCII text left unescaped (each "é" one character but two bytes), the
    written file still stays within SWEEP_CACHE_MAX_BYTES and keeps the longest
    newest-first run of records that fits in bytes."""
    real_dumps = json.dumps

    def unescaped_dumps(obj, **kwargs):
        kwargs["ensure_ascii"] = False
        return real_dumps(obj, **kwargs)

    monkeypatch.setattr(review_scratch.json, "dumps", unescaped_dumps)
    monkeypatch.setattr(review_scratch, "SWEEP_CACHE_MAX_BYTES", 2048)
    records = {}
    for i in range(60):
        record = _numbered_record(i)
        record["reason"] = "é" * 20
        records[f"pact-review-{i:08x}"] = record
    newest = sorted(records, key=lambda name: records[name]["when"], reverse=True)
    own = tmp_path / f"pact-review-{OWN}"
    own.mkdir(mode=0o700)
    warnings = []
    own_fd = os.open(own, os.O_RDONLY | os.O_DIRECTORY)
    try:
        seen = review_scratch._sweep_cache_identity(own_fd)
        review_scratch._write_sweep_cache(own_fd, dict(records), {}, seen, warnings)
    finally:
        os.close(own_fd)
    raw = (own / review_scratch.SWEEP_CACHE).read_bytes()
    assert "é" in raw.decode("utf-8")  # the patch reached the writer: the text is unescaped
    assert len(raw) <= 2048, len(raw)
    written = json.loads(raw)
    kept = len(written)
    assert 0 < kept < 60, kept
    assert set(written) == set(newest[:kept]), sorted(written)
    one_more = {name: records[name] for name in newest[: kept + 1]}
    assert len(unescaped_dumps(one_more, sort_keys=True).encode("utf-8")) > 2048
    assert len(warnings) == 1, warnings


def test_the_cache_writer_keeps_every_record_that_fits_exactly(tmp_path, monkeypatch):
    """The newest records whose encoding is exactly SWEEP_CACHE_MAX_BYTES all
    stay: only the one older record that does not fit is dropped."""
    records = {f"pact-review-{i:08x}": _numbered_record(i) for i in range(6)}
    newest = sorted(records, key=lambda name: records[name]["when"], reverse=True)[:5]
    limit = len(json.dumps({name: records[name] for name in newest}, sort_keys=True).encode("utf-8"))
    monkeypatch.setattr(review_scratch, "SWEEP_CACHE_MAX_BYTES", limit)
    own = tmp_path / f"pact-review-{OWN}"
    own.mkdir(mode=0o700)
    warnings = []
    own_fd = os.open(own, os.O_RDONLY | os.O_DIRECTORY)
    try:
        seen = review_scratch._sweep_cache_identity(own_fd)
        review_scratch._write_sweep_cache(own_fd, dict(records), {}, seen, warnings)
        read = review_scratch._read_sweep_cache(own_fd, str(tmp_path))
    finally:
        os.close(own_fd)
    assert (own / review_scratch.SWEEP_CACHE).stat().st_size == limit
    assert set(read) == set(newest), sorted(read)
    assert warnings == [
        f"review-scratch: warning: sweep record file would pass {limit} bytes: "
        "dropped the 1 oldest record(s); a later sweep judges those roots again"
    ], warnings

def test_a_sweep_past_the_record_limit_warns_once_and_deletes_nothing_its_records_kept(
    tmp_path, capsys, clock, monkeypatch
):
    """A sweep whose records pass the limit warns once; a root whose record was
    dropped is judged again by the next sweep and kept for the same reason,
    never deleted for want of its record."""
    monkeypatch.setattr(review_scratch, "SWEEP_CACHE_MAX_BYTES", 2048)
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    kept = [
        make_session_root(parent, f"0a1b2c{i:02x}", age_hours=200, marker=False, files=("loose.txt",))
        for i in range(24)
    ]
    dropped = None
    for run_number in range(2):
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert err.count("sweep record file would pass 2048 bytes") == 1, err
        assert payload["swept"] == [], payload
        assert all(root.is_dir() for root in kept)
        reasons = [_reasons(payload)[root.name] for root in kept]
        assert set(reasons) <= {"no-marker", "no-marker (cached)"}, reasons
        if run_number == 1:
            # The roots whose records the first sweep dropped are judged afresh.
            assert reasons.count("no-marker") == dropped, reasons
        dropped = int(re.findall(r"dropped the (\d+) oldest", err)[0])
        assert 0 < dropped < len(kept), err

def test_a_cache_holding_a_malformed_entry_is_rewritten_when_its_records_are_unchanged(tmp_path, capsys, clock):
    """A record file whose valid entries this sweep writes back unchanged, but
    which also holds an entry the read drops as malformed, is replaced by this
    sweep's own records, so the malformed entry is not re-read by every run."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    kept = make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("loose.txt",))
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    cache = parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE
    valid = json.loads(cache.read_text(encoding="utf-8"))
    assert list(valid) == [kept.name], valid
    cache.write_text(
        json.dumps({**valid, "pact-review-0f0f0f0f": {"reason": "no-marker"}}, sort_keys=True), encoding="utf-8"
    )
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[kept.name] == "no-marker (cached)", payload
    assert json.loads(cache.read_text(encoding="utf-8")) == valid


def test_a_cache_already_holding_exactly_its_records_is_not_rewritten(tmp_path, capsys, clock):
    """A record file whose content is already what this sweep would write is
    left as it is: the same inode, not a replacement."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    make_session_root(parent, "0a1b2c3d", age_hours=200, marker=False, files=("loose.txt",))
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    cache = parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE
    before = cache.stat().st_ino
    rc, _payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert cache.stat().st_ino == before


def test_an_unsafe_root_that_changed_since_its_record_warns_again(tmp_path, capsys, clock):
    """A cached unsafe keep holds only while the root's times are unchanged: a
    round-start begin after a change warns again instead of skipping it."""
    parent = sweep_parent_dir(tmp_path)
    loose = make_session_root(parent, "0a1b2c3d", age_hours=1)
    os.chmod(loose, 0o770)
    kept = _kept_line(loose, "group/other-writable")

    def loose_lines(err):
        return [line + "\n" for line in err.splitlines() if str(loose) in line]

    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0 and loose_lines(err) == [kept], err
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0 and loose_lines(err) == [], err
    (loose / "new").mkdir(mode=0o700)  # the root's times change, so the record no longer matches
    rc, _out, err = _begin_own(capsys, parent)
    assert rc == 0 and loose_lines(err) == [kept], err


def test_an_unsafe_root_s_record_for_another_reason_is_not_a_hit(tmp_path, capsys, clock):
    """A record whose stamps match but whose reason differs is not reused for an
    unsafe keep: the root is reported afresh and its record replaced."""
    parent = sweep_parent_dir(tmp_path)
    loose = make_session_root(parent, "0a1b2c3d", age_hours=1)
    os.chmod(loose, 0o770)
    _write_own_cache(parent, {loose.name: _record_for(loose, "other device")})
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[loose.name] == "group/other-writable", payload
    assert _kept_line(loose, "group/other-writable") in err, err
    assert _own_cache(parent)[loose.name]["reason"] == "group/other-writable"


def test_a_root_made_unsafe_between_its_stat_and_open_is_kept_and_recorded(tmp_path, capsys, clock, monkeypatch):
    """A root that becomes group-writable after the sweep's first stat is caught
    by the check after the open: kept with a warning and recorded with the
    opened directory's stamps, so the next sweep reports it '(cached)'."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)  # the record lives in your own root
    loose = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_open = os.open
    raced = []

    def chmod_before_open(path, flags, *args, **kwargs):
        if path == loose.name and kwargs.get("dir_fd") is not None and not raced:
            raced.append(path)
            os.chmod(loose, 0o770)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(review_scratch.os, "open", chmod_before_open)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and raced, err
    assert _reasons(payload)[loose.name] == "group/other-writable", payload
    assert _kept_line(loose, "group/other-writable") in err, err
    assert loose.is_dir()
    monkeypatch.setattr(review_scratch.os, "open", real_open)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert _reasons(payload)[loose.name] == "group/other-writable (cached)", payload


@pytest.mark.parametrize("kind", ["symlink", "not a directory", "foreign owner"])
def test_an_entry_the_gate_skips_for_good_is_neither_reported_nor_recorded(tmp_path, capsys, clock, monkeypatch, kind):
    """A symlink, a non-directory or another user's entry at a root name is
    skipped without a 'sweep kept' warning and gets no cache record."""
    parent = sweep_parent_dir(tmp_path)
    name = "pact-review-0a1b2c3d"
    if kind == "symlink":
        (parent / name).symlink_to(tmp_path, target_is_directory=True)
    elif kind == "not a directory":
        (parent / name).write_text("x", encoding="utf-8")
    else:
        make_session_root(parent, "0a1b2c3d", age_hours=200)
        _patch_stat_for_name(monkeypatch, name, st_uid=os.geteuid() + 1)
    make_session_root(parent, OWN)
    for _ in range(2):
        rc, payload, err = _sweep(capsys, parent)
        assert rc == 0, err
        assert _reasons(payload)[name] == kind, payload
        assert f"{parent / name} without judging it" not in err, err
        assert name not in _own_cache(parent)
    if kind == "foreign owner":
        assert (parent / name).is_dir()


def test_every_top_level_definition_follows_two_blank_lines():
    """Each top-level def or class after the first statement, with its decorators
    and leading comments, follows two blank lines (pycodestyle E302)."""
    lines = SCRIPT.read_text(encoding="utf-8").split("\n")
    crowded = []
    for node in ast.parse("\n".join(lines)).body[1:]:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        start = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
        while start > 0 and lines[start - 1].lstrip().startswith("#"):
            start -= 1
        if lines[start - 1].strip() or lines[start - 2].strip():
            crowded.append(node.lineno)
    assert crowded == [], f"top-level definitions without two blank lines before them: {crowded}"


def test_every_help_text_is_wrapped_to_the_terminal_width():
    """--help prints each text as written, so no line runs past 79 columns
    and leaves the next one ragged."""
    long = [
        (name, line)
        for name in dir(review_scratch)
        if name.startswith("HELP_") and isinstance(getattr(review_scratch, name), str)
        for line in getattr(review_scratch, name).splitlines()
        if len(line) > 79
    ]
    assert long == [], long


def test_sweep_help_starts_the_no_budget_rule_as_its_own_paragraph(capsys):
    """The sweep command's no-budget rule is its own capitalised paragraph, not a
    run-on after the output description."""
    with pytest.raises(SystemExit) as stop:
        review_scratch.main(["sweep", "--help"])
    assert stop.value.code == 0
    text = capsys.readouterr().out
    assert "failed on.\n\nThe sweep command has no time budget and no entry limit:" in text, text


def test_sweep_help_starts_its_output_paragraph_apart_and_leaves_no_ragged_line_before_it(capsys):
    """The sweep command's 'Output:' description starts its own paragraph, and the
    'Not closed:' paragraph before it is filled with no short line inside it."""
    with pytest.raises(SystemExit) as stop:
        review_scratch.main(["sweep", "--help"])
    assert stop.value.code == 0
    text = capsys.readouterr().out
    assert "with an idle root.\n\nOutput: one JSON line {swept, skipped, failed, dry_run}." in text, text
    [paragraph] = [part for part in text.split("\n\n") if part.startswith("Not closed:")]
    assert [line for line in paragraph.splitlines()[:-1] if len(line) < 60] == [], paragraph


@pytest.mark.parametrize(
    "argv, phrases, gone",
    [
        ([], [
            "sweep other sessions' dead roots (without --lane), check free space",
            "a read-only marker you own is still refreshed",
            "end and prune warn and recreate a missing or blank marker",
            "a same-device bind mount, or a mount at the deletion target itself, is not detected",
            "A tree deeper than RLIMIT_NOFILE allows (one descriptor per directory level) is kept and reported as a "
            "leftover (exit 4); remove it by hand.",
            "A name that holds a different directory when the delete reopens it after finding it not empty, or when "
            "a second try reopens it by name (a round that end, prune or begin removes, and in a kept round that "
            "begin clears, the round, its tmp, a lane or a lane's tmp), fails with 'changed before removal' and is "
            "kept with its contents, and with its mode unless it was swapped in during the permission repair of a "
            "directory that could not be opened; no later try or pass of the same command deletes it. Below those "
            "names a second try lists each directory afresh, so a directory swapped in there between tries is "
            "deleted with the rest.",
            "Exit codes. Exit 0 means ok. Exit 1 means a usage error (a malformed --session, --label or --lane, a "
            "value flag given more than once, a relative --root or --parent or one with a '..' component, an invalid "
            "flag, an invalid PACT_REVIEW_MIN_FREE_GB for begin, with or without --lane, when --min-free-gb is not "
            "given, or an invalid PACT_REVIEW_ORPHAN_HOURS for sweep when --orphan-hours is not given), a root, round "
            "or lane begin cannot create (including an unreadable root), or an internal error (with a traceback).",
            "A round-start begin with an invalid PACT_REVIEW_ORPHAN_HOURS skips its sweep with a warning and keeps "
            "its own exit; begin --lane, end and prune never read PACT_REVIEW_ORPHAN_HOURS, and end, prune and sweep "
            "never read PACT_REVIEW_MIN_FREE_GB.",
            "Exit 2 means a safety refusal, including a root of /, a wrong root name, the home directory, a "
            "symlinked, non-directory or unsafe root, an unreadable root for end and prune, a marker naming another "
            "session, and, for the sweep command, a missing, unopenable or unsafe sweep parent (not checked when the "
            "sweep is disabled).",
            "Exit 3 means free space below the threshold or unmeasurable (begin, fail closed).",
            "Exit 4 means a deletion failed after one retry.",
        ], ["Exit codes: 0 ok;", "traceback); 2 a safety refusal", "disabled); 3 ", "or the round or lane above it", "when the delete lists it again", "20 s", "1 usage or environment error", "2 safety refusal;", "non-directory, unsafe or unreadable root",
            "and a missing, unopenable or unsafe sweep parent", "session, and a missing, unopenable", "or an invalid flag or PACT_REVIEW_* value), a root",
            "or an invalid flag or PACT_REVIEW_* value, except that", "allows reports leftovers (exit 4)"]),
        (["begin"], [
            f"(or PACT_REVIEW_MIN_FREE_GB; default {review_scratch.DEFAULT_MIN_FREE_GB:g})",
            "A begin with --lane that finds its round missing creates it empty and warns ('recreated it empty'): send "
            "the rebuild message to the round's reviewers already dispatched.",
            "Missing parent components of the root are created 0o700",
            "never a reviewer's clone that happens to contain a tmp/ directory",
            "begin refuses (exit 2, 'root moved while begin was opening or reading it ... re-run begin'), as it does "
            "when its marker check or round scan refuses and the root has moved, and creates no round and no new "
            "root. It checks this again after refreshing the root's marker and before pruning or clearing any round, "
            "before pruning extra rounds for free space and just before creating the round (after the sweep, when "
            "begin runs one), and refuses "
            "the same way, with 'root moved before begin could create the round ... re-run begin'.",
            "A begin that finds no root while the parent holds an aside of this session's tag that changed within the "
            f"last {review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h and is dated at most "
            f"{review_scratch.FUTURE_SLACK_SECONDS / 3600:g} h ahead refuses too, with 'root moved aside by a sweep', "
            "naming the aside, and creates nothing. Re-run begin once that path is gone or has been unchanged for "
            f"{review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h; if no sweep is running, renaming the aside back to the "
            "root's name keeps this session's rounds. An aside changed longer ago or dated further ahead, one "
            "not yours, group- or other-writable or on another device, or a parent or aside begin cannot read does "
            "not stop it. A begin that finds no root and no such recent aside first renames the most recently "
            "used aside whose own marker names this session (the one whose marker it refreshed last, which no "
            "sweep changes) back to the root's name, so its rounds are kept ('begin renamed ASIDE ... back to "
            "ROOT'); it makes a new root only when there is none or the rename fails. When begin makes a new root, or renames one back, while another aside whose own marker names "
            "this session remains (after the sweep, when begin runs one), it warns 'root moved aside by a sweep ... "
            "holds a newer root', naming every such aside: once no sweep is running, copy what is needed out of "
            "them and never rename one over the root. A root that was not there when begin started and vanishes "
            "right after begin made it is a creation failure instead (exit 1, 'cannot create root').",
            f"Its {review_scratch.SWEEP_BUDGET_SECONDS:g} s time budget bounds the whole sweep: once it is spent no walk starts and no root is "
            "moved aside, a running walk stops, keeping its root, and a running re-check of a root already moved aside "
            "stops and moves it back; each such root is left for a later sweep.",
            "A root the budget leaves after walking it (its walk stopped, it was judged stale after the budget was "
            "spent, or its re-check stopped and it was moved back) is recorded in this session's own root: while the "
            "root's own times are unchanged and the record is within the orphan age, this session's next begin skips it without a walk, "
            "and after that visits it last; a sweep command without --dry-run that finishes judges it and drops the "
            "record (--dry-run, or a sweep stopped by an error, writes no cache, so the record stays until a sweep "
            "that finishes drops it or it lapses at the orphan age).",
            "One warning lists the roots the budget left and another the roots skipped as recorded overruns",
            "That command repeats --orphan-hours only when this begin was given it; otherwise the age comes from "
            "PACT_REVIEW_ORPHAN_HOURS, as for sweep and wrap-up.",
            "When the parent or the script path holds a non-printable character, it prints no runnable command: it names "
            "the sweep command with that --session and the JSON-quoted --parent instead, so the line stays whole.",
            "It also counts the stale roots an earlier sweep could not delete and says to remove them by hand, as "
            "their lines below say.",
            "It counts the roots a sweep left aside because their names were taken and says that a sweep run "
            f"{review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h or more later judges them again, or to remove them by hand.",
            "any error inside the sweep stops it with a warning, and begin goes on to create the round and keeps its "
            "own exit.",
            f"A root whose walk needs more than the budget, or visits more than {review_scratch.WALK_LIMIT} entries, "
            "is never finished by "
            f"begin, only by the sweep command; one that command finds live past {review_scratch.WALK_LIMIT} entries, "
            "or after a begin's "
            "time budget left it and recorded it, or after an earlier such record, is recorded instead (again on each "
            "such run), dated by the newest counted entry that command reaches within "
            f"{review_scratch.WALK_ON_LIMIT} entries past the first fresh one, unless a "
            f"directory it cannot read that someone may search, a mount point, a walk deeper than {review_scratch.WALK_DEPTH_LIMIT} directories or "
            "an error stops it sooner (or by "
            "the time of the sweep when that entry is dated ahead), and begin then skips it without a walk or a "
            "warning while it is the same directory (device and inode), whatever its own times, and that date is "
            "within the orphan age. A root that turns stale sooner (its evidence hard-linked or removed) "
            "is left by begin until the record lapses, at most one orphan age after that entry; the sweep command "
            "removes it at once.",
            "A delete that has started always finishes, so the sweep can take the budget plus at most one root's "
            "delete, plus, for each root it does not walk, a few fixed-size metadata reads, a marker read and, when "
            "there is no marker, one top-level listing (for an aside an earlier delete could not finish, also a "
            "lookup of the entry that stopped it); the listing of the parent, the read and write of the sweep's record "
            "file, and the prune of this session's own rounds and the clearing of their tmp directories before it are "
            "not bounded by the budget.",
            "an exit-3 refusal gives the sweep command that finishes them, as it does for a stale root the sweep could "
            "not move aside, for a stale root whose delete stopped only on a transient error (such as running out of "
            "descriptors), and when the sweep stopped on an error other than a refused parent, for which it says what "
            "to fix instead; when none of these happened but the sweep kept a root without judging it at its entry "
            "limit, it gives the sweep command that re-checks it instead.",
            "If another session's sweep moved or removed the root after begin saw it and before begin opened it, or "
            "another directory took its name, begin refuses",
            "A root that was not there when begin started and vanishes right after begin made it is a creation "
            "failure instead (exit 1, 'cannot create root').",
            "A begin without --lane prunes this session's surplus rounds and clears the retained rounds' tmp "
            "directories, then sweeps the root's parent (see sweep --help).",
            "An invalid PACT_REVIEW_ORPHAN_HOURS, or a --session that is well-formed but not 8 lowercase hex "
            "characters, skips the sweep with a warning;",
        ], [
            "when neither happened but the sweep kept roots without judging them",
            "PACT_REVIEW_ORPHAN_HOURS or --session skips",
            "stopped it); the prune of this session's own rounds",
            "'root moved while begin was opening it",
            "one that command found live past 1000000 entries is recorded, and",
            "the entry that showed it live is within the orphan age",
            "and recorded it, is recorded instead,",
            "dated by the entry that showed it live",
            "which that command walks to the end for",
            "unless something would keep the root",
            "moved or removed the root while begin",
            "a root that already existed while",
            "covers only the liveness walks", "deletes every dead root it judged within the budget",
            "so a begin can take the budget plus at most one root's delete",
            "A root whose walk stopped is recorded",
            "always finishes its re-check",
            "A begin without --lane first sweeps the root's parent",
            "as it does when the sweep stopped on an error; when neither",
            "visited after the others by the next budgeted sweep", "an error inside the sweep stops it",
            "so this session's next begin visits it last.", "One warning lists the roots left,",
            "can take as long as that delete", "after its own sweep.", "can take the budget plus all of those deletes",
            "the sweep command judges it and drops the record.",
            "judges it and drops the record (--dry-run writes no cache, so the record stays).",
            "an exit-3 refusal gives the sweep command that finishes them; when none was left",
            "an OS error or refusal inside the sweep stops it with a warning",
            "a sweep holding the root aside", "root moved aside by another session's sweep",
            "name restores this session's rounds", "though a begin re-run after that hour discards",
            "the round vanished since the round-start begin",
            "walking on to the end", "The sweep that made it may still be running",
            "the round was missing, as when it was removed",
            "though once begin runs after that hour a sweep can discard", "When begin makes a new root while an aside",
            "never rename one over the new root", "renames the most recently changed aside",
        ]),
        (["end"], [
            "a part it could not remove is reported (exit 4)",
            "A round missing under --root reports absent= (exit 0); when a sweep moved this session's root aside and "
            "the aside's own marker names this session, a warning names every such aside.",
            "When the root is absent, renaming one aside back to the root once no sweep is running keeps what it holds, "
            "as for prune, and what is needed is copied out of any other;",
            "when a newer root holds the root's name, copy what is needed out of the asides once no sweep is running "
            "and never rename one over the root.",
            f"Once an aside has been unchanged for {review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h, a begin that finds "
            "the root absent renames the most recently used such aside back, and a sweep can discard any other "
            "when it judges it idle.",
        ], [
            "holds this session's rounds", "when the root itself is absent and a sweep", "a warning names the aside:",
            "a sweep may still be deleting it", "which would replace the newer root",
            "Once a begin runs after an aside has been unchanged", "recently changed such aside back",
        ]),
        (["prune"], [
            "With --keep 0 it removes the rounds and its own files in the root (the session marker, the sweep "
            "record file and its temporary file, an empty directory named like that file or its temporary file, and "
            "in a private root a file named like a round) and then the root itself. Any other entry, a non-empty "
            "directory with one of those two names included, keeps the root and is named in one warning, 'prune "
            "kept root ROOT: it holds entries that are not rounds or review-scratch files: PATH, ...'; when nothing "
            "else keeps the root, prune also removes the session marker, so a later sweep keeps the root as "
            "no-marker, and the warning adds 'it removed the session marker, so a later sweep keeps the root until "
            "this session marks it again' (begin, end and a prune with --keep above 0 re-create the marker), and no "
            "'recreated' warning is printed for a marker the run removes. A child it will not remove is reported and "
            "keeps the root and its marker. Both report root=left, exit 0 unless a deletion failed. A directory at "
            "the session marker's name makes prune refuse (exit 2).",
            "Keep the newest --keep rounds under --root and remove the others. It names each path it could not "
            "remove once in failed=, and only while that path is still in the root, even one a sweep has moved aside "
            "(a round gone by then counts as pruned).",
            "With --keep 0 it also names each other child it removes (not a round, the session marker, the sweep "
            "cache or its temporary file) on its own line after the summary line, as 'review-scratch: prune removed "
            "PATH (not a round)'.",
            "If the root's name is gone by the time prune removes the emptied root (another session's sweep moved it "
            "aside), it reports root=gone with a warning and leaves the emptied directory for that sweep to remove; "
            "a root moved aside with something still left in it reports root=gone too, with a warning, and names "
            "what is left as above, without the marker clause; another directory at the name is left alone "
            "(root=left, exit 4, 'root changed "
            "before removal').",
            "A root that is absent reports kept=- pruned=- skipped=- and exits 0; when a sweep moved it aside and the "
            "aside's own marker names this session, a warning names every such aside: once no sweep is running, "
            "renaming one aside back to the root keeps its "
            "rounds (copy what is needed out of any other), while once an aside has been unchanged for "
            f"{review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h, a begin that finds the root absent renames the most "
            "recently used such aside back, and a sweep can discard any other when it judges it idle.",
        ], [
            "recently changed such aside back",
            "(not a round, the session marker or the sweep cache)", "the root restores this session's rounds",
            "while a begin run once the aside has been unchanged for 1 h discards them",
            "the sweep may still be running",
            "and only while that path still exists (a round gone",
            "With --keep 0 it removes every child it may remove",
            "keeps the root (root=left, exit 0 unless a deletion failed)",
            "a sweep can discard it when it judges that aside idle",
            "and a child it will not remove is reported and keeps the root (both root=left",
            "an empty directory at one of those names", "a non-empty directory at one of those names included",
            "so a later sweep keeps the root'.", "names what is left as above; another",
        ]),
        (["sweep"], [
            "Any other walk error, running out of memory included, keeps the root unrecorded ('cannot judge: ...; not "
            "recorded, so a later sweep judges it again').",
            "A same-device bind mount inside a root is not detected, so the sweep deletes the bound directory's "
            "contents with an idle root.",
            "whose marker names its tag or, with no marker, which holds an "
            "rNN directory; one with no marker and no rNN directory is kept unless empty (see below).",
            "renamed back to pact-review-TAG when its own marker names TAG, the run is not --dry-run and that name is free",
            "when its name was taken meanwhile it stays aside with a warning",
            "A leftover aside is skipped ('sweeper running') while it changed within "
            f"{review_scratch.LEFTOVER_ACTIVE_SECONDS / 3600:g} h, whatever the PID in its name",
            "One that this session's own cannot-delete record matches is skipped under that record's reason "
            "('cannot delete: ... (cached)') instead.",
            "The delete removes the aside's marker last, once everything else is gone, so an aside whose delete fails "
            "keeps it; a directory on another device inside it is an entry the delete does not remove ('mount point'), "
            "so it keeps the marker too.",
            "a heartbeat that reaches the moved root itself before the re-check (its session already held it open) "
            "renames it back; an aside that is empty at the re-check is deleted, not renamed back; when a fresh root "
            "is at the name, the aside is still deleted, with a warning that the old root's rounds are lost when a directory is at the name just "
            "before or just after the delete (the warning names a non-directory there as one instead)",
            "when the aside itself could not be removed, while its device, inode and times are unchanged",
            "A root is idle when no single-link file below it was modified or changed (its modification or change "
            "time) and no directory below it was modified (its modification time) within the orphan age",
            "the root's own times count only for an empty root with no marker (see below), so a root of only old "
            "directories is idle. A move or copy into a root "
            "is not counted when every directory below the root keeps an old modification time and every single-link "
            "entry and unsearchable directory keeps old modification and change times, since a searchable directory is "
            "dated by its modification time only and the root's own times do not count for a root that holds "
            "anything: for example, a searchable "
            "directory holding an old tree, moved straight into the root's top level, or a time-preserving copy of a "
            "tree with no single-link file or unsearchable directory whose own top directory is the destination or "
            "that lands at the top level (cp -a src/. dir/, rsync -a src/ dir/, tar -x of an archive holding ./, "
            "cp -al). A file left with one link",
            "Not closed: what a process inside the tree writes after the re-check, or during it into a directory the "
            "re-check has already listed, can be deleted;",
            f"A root holding any entry dated over {review_scratch.FUTURE_SLACK_SECONDS / 3600:g} h ahead is kept however "
            "old its other entries are, while those entries are dated ahead; when the walk finds no fresh entry and "
            "nothing below stops it sooner (such as a directory it cannot read that someone may search, which keeps "
            "the root as that instead), it warns 'contents dated in the future'",
            "a file with more than one hard link never counts, so writes only to hard-linked files (such as git "
            "objects a clone shares with another checkout) do not keep a root alive;",
            "So an aside whose sweeper crashed while deleting it is kept, or renamed back to pact-review-TAG when its "
            "own marker survived and that name is free, until the directories that delete changed are older than the "
            "orphan age, and a later sweep then removes it: a 'found ... live and renamed it back' warning can name "
            "such remains, not only a live session's root.",
            "A deleting sweeper checks that the aside's name still holds the directory it judged idle each time it "
            f"enters a directory, every {review_scratch.TOUCH_EVERY_ENTRIES} entries, before it removes any directory, "
            "before each entry it removes at the top level (the session marker included) and before it removes a link "
            "or file found in place of a directory it listed, and stops when it does not; "
            "between two checks nothing stops it: a sweeper suspended or frozen, "
            "or stuck inside one system call (a hung filesystem), stops re-stamping its aside, which it last stamped "
            f"up to {review_scratch.STAMP_EVERY_SECONDS / 60:g} min earlier, so after "
            f"{(review_scratch.LEFTOVER_ACTIVE_SECONDS - review_scratch.STAMP_EVERY_SECONDS) / 60:g} min stopped "
            "(sooner when the clock steps forward meanwhile) its aside reads as idle, and a clock stepped back more "
            f"than {review_scratch.FUTURE_SLACK_SECONDS / 3600:g} h while a sweeper deletes makes its aside read as "
            "dated ahead until its next stamp; either way a second sweeper, or a begin of that session, can rename "
            "the half-deleted root back to its name, and the first sweeper, once it runs again, deletes either the one "
            "entry it had just checked (an empty directory, or one top-level entry such as the session marker) or "
            f"fewer than {review_scratch.TOUCH_EVERY_ENTRIES} of the files and links left in the directory it was "
            "listing, or makes the one directory it was entering mode 0700, before its next check stops it.",
            "A sweeper that finds its aside's name free once it has emptied the tree reports the root 'renamed away "
            "during the delete' while the directory it was deleting still exists under another name (a begin renamed "
            "it back, or it was moved), and swept once it is removed (another sweeper removed it); a filesystem that "
            "keeps a removed directory's link count above 0 makes a removed root read as renamed away too.",
            "It reaches only entries directly under --parent. A session whose TMPDIR is another directory has its "
            "root there, out of this sweep's reach.",
            "keeps the marker too. A directory at the marker's name is never removed either, so that delete fails "
            "too and, as no marker names a session, the aside stays; later sweeps keep it without judging it, and it "
            "has to be removed by hand.",
            "A root a round-start begin's budget leaves after walking it is recorded too: it makes a later "
            "round-start begin skip that root "
            "while the record holds and visit it last once it lapses, and sweep itself walks it once the safety checks "
            "pass; a sweep without --dry-run that finishes then drops the record, while --dry-run and a sweep stopped "
            "by an error write no cache, so the record stays until a sweep that finishes drops it or it lapses at the "
            f"orphan age. A root the sweep command finds live past {review_scratch.WALK_LIMIT} entries, or that holds a "
            "budget record or an "
            "earlier such record, is recorded (again on each such run) as 'found live by the sweep command' instead, "
            "dated by the newest counted entry the sweep command reaches within "
            f"{review_scratch.WALK_ON_LIMIT} entries past the first fresh one, unless a directory "
            f"it cannot read that someone may search, a mount point, a walk deeper than {review_scratch.WALK_DEPTH_LIMIT} directories or an error "
            "stops it sooner (or by the "
            "time of the sweep when that entry is dated ahead): a round-start begin skips it without a walk or a "
            "warning while it is the same directory (device and inode), whatever its own times, and that date is "
            "within the orphan age, and the sweep command never reuses it. A cannot-delete record the root holds is "
            "kept inside it, undated, and keeps the root again when a later sweep judges it stale. A root that turns "
            "stale sooner (its "
            "evidence hard-linked or removed) is left by a round-start begin until the record lapses, at "
            "most one orphan age after that entry; the sweep command removes it at once. Once another sweeper has moved "
            "that root aside, the record held inside holds the aside the same way at every later sweep, and an aside found live is renamed "
            "back with it; a round-start begin whose time budget is spent before that aside's walk, or stops that walk, "
            "lists it among the roots left for the next sweep, and one whose walk stops at the entry limit gets the "
            "entry-limit line that asks for the sweep command. No root or aside such a record holds is moved aside or "
            "deleted, whatever its walk finds. Any other record only keeps a root or aside; a missing or malformed one "
            "reads as no record, and "
            "a sweep without --dry-run that finishes first removes an empty directory at that name (a non-empty one "
            "stays), then replaces the file with its own records, or unlinks the file's name when it has none; it "
            "writes nothing when another sweep of this session changed the file after this one read it; a change "
            "between that check and the write is not covered.",
            "Such an aside exits 4; when its own marker still names TAG and pact-review-TAG is free it "
            "is renamed back to that name, with a warning; otherwise it stays "
            "aside. When only transient errors (such as running out of descriptors or memory) stopped the delete, "
            "nothing is recorded ('not recorded, so a later sweep judges it again') and a later sweep judges it "
            "again. Otherwise, either way, it is kept while the entry it could not remove remains or, when the aside "
            "itself could not be removed, while its device, inode and times are unchanged.",
            "That record is written only when you have your own root (pact-review-SESSION under --parent), so "
            "without one every sweep exits 4 on it again, and an aside's record lapses at the orphan age.",
            "A root renamed back is walked first and kept so only when it is judged stale; a round-start begin whose "
            "time budget is spent before its walk, or whose walk stops at its entry limit or time budget, keeps it with "
            "no line at all, without renewing the record, listing it among the roots left for a later sweep or asking "
            "for the sweep command.",
            "All of the sweep's records live in that root, so they last only for the session that wrote them: wrap-up "
            "removes them with the root, so a new session's first round can warn about the entry limit again, and a "
            "root that cannot be deleted is tried again once per session.",
            "Those walks count only changes made after the record's date; the record holds for two orphan ages, and each sweep that judges it stale renews it: a dead root stays kept, with the remove-by-hand line at each sweep, "
            "until the entry it could not remove is removed or replaced (one fixed in place stays held until it is "
            "removed), its times change (when the aside itself could not be removed), or no sweep judges it stale "
            "within two orphan ages of the record's date.",
            f"One dated more than {review_scratch.FUTURE_SLACK_SECONDS / 3600:g} h ahead is judged instead, with a "
            "warning naming it.",
            "Output: one JSON line {swept, skipped, failed, dry_run}. The stderr summary line JSON-quotes the parent "
            "and each name, skip reason and error. The warnings, refusals and errors the script prints JSON-quote "
            "each path they name outside a reason and outside an error's own text (an OSError shows its file name in "
            "Python's escaped repr), and each quoted text writes a non-printable character as a JSON escape: \\n, "
            "\\t, \\r, \\b and \\f for those five, \\uXXXX for any other, such as U+2028. Usage errors from argparse itself echo arguments as typed. "
            "After the warnings, a 'sweep failed \"PATH\": \"ERROR\"' line, path and error "
            "JSON-quoted, names the full path of each entry it failed on.",
            f"({review_scratch.DEFAULT_ORPHAN_HOURS:g} h; set by --orphan-hours or PACT_REVIEW_ORPHAN_HOURS, 0 disables, "
            "other values below "
            f"{review_scratch.MIN_ORPHAN_HOURS:g} or so large that twice it in seconds is not a finite number exit 1). "
            "A disabled sweep checks the --parent argument (a relative or '..' path exits 1) but never opens the "
            "parent, so a missing or unsafe parent is not refused.",
            "A root with nothing to date is kept (no-evidence), except an empty one with no marker (see below).",
            "A file left with one link when another root's delete removes its other name reads as changed then, so a "
            "dead root sharing a hard-linked file with a root the sweep just deleted waits one more orphan age.",
            "--session must be exactly 8 lowercase hex characters; anything else exits 1.",
            "whatever the PID in its name; one left by a killed sweeper is taken over once that time has passed.",
            "it warns 'contents dated in the future': a later sweep removes it once those dates plus the orphan age pass, "
            "or remove it by hand once its session is dead. A directory below a root or an aside that the walk cannot "
            "read keeps it without judging it ('cannot judge: unreadable directory \"PATH\"'), unless it has no search (x) "
            "permission for anyone: then it counts as an entry dated by the later of its own modification and change "
            "times, the only directory whose change time counts. An earlier sweeper's aside is judged like a root, except that one with nothing to date is removed "
            f"and one holding a file or directory dated over {review_scratch.FUTURE_SLACK_SECONDS / 3600:g} h ahead "
            "is treated as live (renamed back like any live aside) when nothing below stops its walk sooner.",
            f"A root with no marker and no rNN directory that changed within the last "
            f"{review_scratch.NEW_ROOT_SECONDS / 3600:g} h is reported as one another session's begin may still be "
            "making, is not recorded, and is judged again by the next sweep.",
            f"entry-limit over {review_scratch.WALK_LIMIT} entries in a round-start begin's walk, walk-limit over "
            f"{review_scratch.WALK_DEPTH_LIMIT} directories deep, "
            "mount-point, a directory it cannot read that someone may search, no-evidence) is reported as",
            "The sweep command has no time budget and no entry limit: it walks a root of any size to a verdict (the "
            f"{review_scratch.WALK_DEPTH_LIMIT}-deep "
            "limit still applies) and judges again a root a round-start begin kept for the entry limit.",
            "Every root or aside kept without a verdict",
            "is reported as 'sweep kept \"PATH\" without judging it'",
            "The no-marker, marker-mismatch, unusable-marker ('marker: ...', a marker that is not a regular file of "
            "yours), group/other-writable, other-device, entry-limit, walk-limit, mount-point, unreadable-directory and "
            "no-evidence "
            "keeps are also recorded in .pact-review-sweep-cache in your own root",
            "the next sweep reuses the record ('(cached)')",
            "a round-start begin then skips a no-marker, marker-mismatch, unusable-marker, group/other-writable or "
            "other-device root without the warning",
            "one replaced by another directory between the sweep's stat and open is skipped without a warning ('changed during check')",
            "It reaches only entries directly under --parent.",
            "A moved-aside leftover that an interrupted sweep left behind (.pact-review-sweeping-*) is also a candidate: it is judged and, when idle, deleted.",
            "An empty one is dated by the later of its own modification and change times instead: until that is "
            "older than the orphan age its warning says it is empty, and then it is swept.",
            "One that holds something when the sweep re-checks it after moving it aside is renamed back, and any "
            "path its reason names is then under the root's name: a fresh entry keeps it as 'live after rename'; "
            "old or dated-ahead entries, or only entries the walk cannot date (such as hard-linked files), as "
            "'no-marker: not empty after rename', not recorded, so the next sweep judges what it holds; a directory "
            "it cannot read that someone may search or a mount point as 'cannot judge after rename: ...' and a tree "
            f"deeper than {review_scratch.WALK_DEPTH_LIMIT} directories as 'walk-limit after rename', both recorded and "
            "removed by hand; an "
            "error while checking that it is empty as 'cannot judge after rename: ...', not recorded; and, in a "
            "round-start begin, a re-check stopped by its time budget as 'sweep time budget spent', with a budget "
            "record and listed among the roots left for the next sweep, and one stopped at its entry limit as "
            "'entry-limit after rename', recorded, for the sweep command to judge.",
            "One that gets something dated ahead before its first walk is kept as 'no-marker: not empty', not "
            "recorded.",
        ], [
            "and then it is swept, unless something is in", "renamed back and not recorded)",
            "is renamed back: a fresh entry", "and anything else (old, dated ahead,",
            "after rename: ...', not recorded. One that", "removed by hand; and an error while",
            "own time never counts", "own times never count", "no rNN directory is kept.",
            "is kept (no-evidence). A root", "instead and is swept once that is older",
            "skipped silently", "different TMPDIR values", "a heartbeat before the re-check renames it back",
            "a file a process inside the tree writes after the re-check is deleted",
            "the only directory whose time that changes is the root",
            "A searchable directory moved straight into a root's top level, or one that a copy",
            "has already passed, is deleted",
            "names its tag or which holds an rNN directory",
            "budget overrun is recorded too",
            "only files, and subdirectories the walk cannot read, count",
            "mount-point and no-evidence keeps are reported","a directory's time counts only for a subdirectory the walk is not permitted to read",
            "A record only keeps a root or aside or orders the next visit", "sweep itself always walks it. Any other",
            "--parent is checked even when disabled", "always walks it",
            "malformed one reads as no record. An idle root",
            "a sweep without --dry-run that finishes replaces the file", "kept (no-evidence); an aside",
            "no sweep removes it: remove it by hand", "The no-marker, walk-limit",
            "a round-start begin then skips a no-marker root", "mount-point and no-evidence keeps are also recorded",
            "live past the entry limit", "finds live only past 1000000 entries",
            "or that holds a budget record, is recorded as", "dated by the entry that showed it live",
            "which the sweep command then walks to the end for", "unless something would keep the root",
            "only files count toward its age", "however recently its directories changed", "by its files only",
            "keeps the aside when its own time is within the orphan age", "loses nothing, since",
            "exits 4 on that aside again", "JSON-quotes each skip reason and error",
            "A leftover aside is skipped while it changed", "An aside whose delete fails exits 4",
            "JSON-quotes each name, skip reason and error.",
            "fails again (exit 4) at each sweep", "and it lapses at the orphan age",
            "kept so only while it is still stale", "is fixed or gone", "or it stays live past those two orphan ages",
            "removed or back-dated", "The failed delete re-dates what it emptied",
            "no directory below it changed within the orphan age", "'sweep failed PATH: ERROR' line",
            "('cannot judge: unreadable directory PATH')",
            "a begin that starts after the move makes a fresh root",
            "walking on to the end", "an older plugin", "nothing live is deleted",
            "so it blocks no begin of its session", "so a session that resumes into it keeps it as live",
            "since it may be live", "since the failed delete re-dated", "or a session that resumed into it",
            "a running sweeper re-stamps its aside more often than that",
            "never sweep each other", "a sweeper stuck over",
            "writes a non-printable character, such as U+2028, as a", "with the warning 'contents dated in the future'",
            "root that adds no single-link entry or unsearchable directory", "aside. Either way it is kept",
            "a sweeper stuck inside one system call (a hung filesystem) stops re-stamping",
            "while the first keeps emptying it", "which loses nothing that was there when the sweep judged it idle",
            "can be deleted with it.", "or too large to count in seconds exit 1", "deletes the rest of the directory",
            "and that directory if it empties it", "entries and before it removes the session marker",
            "and no directory, before its next check stops it",
            "the directory it was listing, before its next check stops it",
            "before it removes any directory and before each entry it removes at the top level",
            "when its session's root name holds the directory it was deleting",
            "and swept when nothing does (another sweeper removed it)"]),
    ],
    ids=["main", "begin", "end", "prune", "sweep"],
)
def test_each_help_states_the_rules_the_cut_docstring_moved_there(capsys, argv, phrases, gone):
    """The module docstring points to --help, so each guarantee it
    used to state is pinned where it now lives, and a replaced rule is
    not stated beside its replacement."""
    with pytest.raises(SystemExit) as stop:
        review_scratch.main([*argv, "--help"])
    assert stop.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    missing = [phrase for phrase in phrases if phrase not in text]
    assert missing == [], text
    assert [phrase for phrase in gone if phrase in text] == [], text


@pytest.mark.parametrize(
    "case",
    [
        "empty-past-the-age", "empty-within-the-age", "empty-dated-ahead", "with-a-file-past-the-age",
        "empty-just-made", "empty-old-mtime-fresh-ctime",
    ],
)
def test_an_unmarked_root_with_no_round_is_swept_only_when_it_is_empty(tmp_path, capsys, monkeypatch, case):
    """A root with no marker and no rNN round that holds nothing is dated by its
    own times, the later of mtime and ctime: past the orphan age it is swept,
    within the last hour it may be a begin still making it, and within the age
    or dated ahead its warning says it is empty. One that holds a file is still
    kept as no-marker."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    files = ("loose.txt",) if case.startswith("with-a-file") else ()
    root = make_session_root(parent, "0a1b2c3d", marker=False, files=files)
    if case == "empty-old-mtime-fresh-ctime":
        old = time.time() - 200 * HOUR
        os.utime(root, (old, old))  # as a cp -a leaves it: mtime old, ctime now
    hours = {"empty-within-the-age": 50, "empty-dated-ahead": -3}.get(case, 200)
    if case in ("empty-just-made", "empty-old-mtime-fresh-ctime"):
        hours = 0
    later = time.time() + hours * HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    if hours == 0:
        assert payload["swept"] == [] and root.is_dir(), payload
        if case == "empty-just-made":
            assert _reasons(payload)[root.name] == review_scratch.NEW_ROOT_REASON, payload
        return
    if case == "empty-past-the-age":
        assert payload["swept"] == [str(root)], payload
        assert not root.exists()
        return
    assert payload["swept"] == [], payload
    assert root.is_dir()
    if case == "empty-dated-ahead":
        assert _reasons(payload)[root.name] == review_scratch.NO_MARKER_FUTURE_REASON, payload
        assert (
            f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} without judging it: {review_scratch.NO_MARKER_FUTURE_REASON}; "
            "it is empty, so a later sweep removes it once those dates plus the orphan age pass"
        ) in err.splitlines(), err
        return
    assert _reasons(payload)[root.name] == review_scratch.NO_MARKER_REASON, payload
    empty = (
        f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} without judging it: no-marker; it is empty, so once it is "
        "unchanged for the orphan age a later sweep judges it again"
    )
    if case == "empty-within-the-age":
        assert empty in err.splitlines(), err
    else:
        assert "it is empty" not in err, err


def test_an_empty_unmarked_root_recorded_within_the_age_is_swept_once_past_it(tmp_path, capsys, monkeypatch):
    """An empty unmarked root kept within the orphan age leaves a no-marker
    record; a later sweep past the age still judges it empty before it reads
    that record, so it sweeps the root rather than keeping it as cached."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", marker=False, files=())
    start = time.time()
    hours = [50]
    monkeypatch.setattr(review_scratch, "_now", lambda: start + hours[0] * HOUR)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["swept"] == [], err
    assert _reasons(payload)[root.name] == review_scratch.NO_MARKER_REASON, payload
    cache = json.loads((parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE).read_text(encoding="utf-8"))
    assert root.name in json.dumps(cache), cache  # the record the second sweep must not trust
    hours[0] = 140
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    assert payload["swept"] == [str(root)], payload
    assert not root.exists()


def test_an_empty_check_that_fails_keeps_the_roots_record(tmp_path, capsys, monkeypatch):
    """When the emptiness check of an unmarked root fails, the sweep reaches no
    conclusion about it, so the record an earlier sweep wrote for it is kept,
    unchanged, for the next sweep."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", marker=False, files=())
    cache = parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE
    start = time.time()
    hours = [50]
    monkeypatch.setattr(review_scratch, "_now", lambda: start + hours[0] * HOUR)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and _reasons(payload)[root.name] == review_scratch.NO_MARKER_REASON, (payload, err)
    record = json.loads(cache.read_text(encoding="utf-8"))[root.name]
    calls = []

    def empty_check_fails(fd):
        calls.append(fd)
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(review_scratch, "_is_empty_dir", empty_check_fails)
    hours[0] = 60
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and len(calls) == 1, err
    assert _reasons(payload)[root.name].startswith("cannot judge: "), payload
    after = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    assert after.get(root.name) == record, after


def test_a_re_check_without_native_no_replace_leaves_the_root_aside_when_its_name_is_taken(
    tmp_path, capsys, clock, monkeypatch
):
    """With no native no-replace rename, the rename back checks the name first:
    a root the session made again while the aside was re-checked is never
    replaced, and the aside stays put with the warning naming both."""
    monkeypatch.setattr(review_scratch, "_native_noreplace", lambda: None)
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    real_judge = review_scratch.judge_liveness_fd
    calls = []

    def second_call_retakes_the_name(fd, display, now, threshold_s, deadline, **kwargs):
        calls.append(display)
        if len(calls) == 2:
            root.mkdir(mode=0o700)  # the session makes its root again meanwhile
            return ("error", "boom")
        return real_judge(fd, display, now, threshold_s, deadline, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", second_call_retakes_the_name)
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and len(calls) == 2, err
    asides = _asides(parent)
    assert len(asides) == 1 and list(root.iterdir()) == [], sorted(p.name for p in parent.iterdir())
    why = "cannot judge after rename: boom"
    warning = f"review-scratch: warning: {why}; left as {_q(f'{parent}/{asides[0]}')} because {_q(root.name)} exists"
    assert [line for line in err.splitlines() if "warning" in line] == [warning], err


@pytest.mark.parametrize("name", ["work", "r01"])
@pytest.mark.parametrize("into", ["root", "aside"])
def test_an_empty_unmarked_root_that_receives_a_tree_before_the_re_check_is_kept(
    tmp_path, capsys, monkeypatch, into, name
):
    """An empty unmarked root past the orphan age is moved aside only because it
    held nothing; a tree moved into it after its walk, or into its aside before
    the re-check, is kept with it, even when that tree's own dates read stale:
    the root goes back to its name, holding the tree, unrecorded. The next sweep
    judges it as any root: a plain tree keeps it as no-marker, an old rNN round
    is swept."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", marker=False, files=())
    tree = tmp_path / "tree"
    (tree / name).mkdir(parents=True)
    (tree / name / "f.txt").write_text("keep", encoding="utf-8")
    later = time.time() + 200 * HOUR  # the tree's own dates read stale on this clock
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    real_judge = review_scratch.judge_liveness_fd
    moved = []

    def move_the_tree_in(fd, display, *args, **kwargs):
        aside = os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX)
        if into == "aside" and aside and not moved:
            os.rename(tree / name, os.path.join(display, name))
            moved.append(display)
        result = real_judge(fd, display, *args, **kwargs)
        if into == "root" and not aside and not moved:
            os.rename(tree / name, root / name)  # after its walk, before the move aside
            moved.append(display)
        return result

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", move_the_tree_in)
    rc, payload, err = _sweep(capsys, parent)
    assert moved, "the injected move never ran"
    assert rc == 0 and payload["swept"] == [], (payload, err)
    assert _asides(parent) == [] and (root / name / "f.txt").read_text(encoding="utf-8") == "keep"
    why = f"{review_scratch.NO_MARKER_REASON}: not empty after rename"
    assert _reasons(payload)[root.name] == why, payload
    assert (
        f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} without judging it: {why}; "
        "not recorded, so a later sweep judges it again"
    ) in err.splitlines(), err
    cache = parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE
    records = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    assert root.name not in records, records
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0, err
    if name == "r01":
        assert payload["swept"] == [str(root)] and not root.exists(), payload
    else:
        assert payload["swept"] == [] and _reasons(payload)[root.name] == review_scratch.NO_MARKER_REASON, payload


def test_an_empty_unmarked_root_whose_re_check_cannot_list_it_is_kept_with_its_tree(tmp_path, capsys, monkeypatch):
    """When the re-check of an empty unmarked root cannot tell whether a tree was
    moved into its aside, the root is not deleted: it goes back to its name with
    the tree, kept as 'cannot judge after rename'."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", marker=False, files=())
    tree = tmp_path / "tree"
    (tree / "work").mkdir(parents=True)
    (tree / "work" / "f.txt").write_text("keep", encoding="utf-8")
    later = time.time() + 200 * HOUR  # the tree's own dates read stale on this clock
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    real_judge, real_empty = review_scratch.judge_liveness_fd, review_scratch._is_empty_dir
    moved, failed = [], []

    def move_the_tree_into_the_aside(fd, display, *args, **kwargs):
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX) and not moved:
            os.rename(tree / "work", os.path.join(display, "work"))
            moved.append(display)
        return real_judge(fd, display, *args, **kwargs)

    def re_check_cannot_list(fd):
        if sys._getframe(1).f_code.co_name == "_recheck":
            failed.append(fd)
            raise OSError(errno.EMFILE, "Too many open files")
        return real_empty(fd)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", move_the_tree_into_the_aside)
    monkeypatch.setattr(review_scratch, "_is_empty_dir", re_check_cannot_list)
    rc, payload, err = _sweep(capsys, parent)
    assert moved and failed, "the injected move or error never ran"
    assert rc == 0 and payload["swept"] == [], (payload, err)
    assert _asides(parent) == [] and (root / "work" / "f.txt").read_text(encoding="utf-8") == "keep"
    reason = _reasons(payload)[root.name]
    assert reason.startswith("cannot judge after rename: ") and "[Errno 24] Too many open files" in reason, payload


@pytest.mark.parametrize("content", ["dated-ahead", "hard-linked-only"])
def test_an_empty_unmarked_root_refilled_with_nothing_it_can_date_is_kept_as_refilled(
    tmp_path, capsys, monkeypatch, content
):
    """An empty unmarked root whose aside receives, before the re-check, content
    dated over the slack ahead or only a hard-linked file is kept like any other
    refill: renamed back as 'no-marker: not empty after rename', unrecorded, with
    no promise that a later sweep removes it; the next sweep keeps it as no-marker."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", marker=False, files=())
    later = time.time() + 200 * HOUR
    tree = tmp_path / "tree"
    tree.mkdir()
    if content == "dated-ahead":
        (tree / "work").mkdir()
        ahead = tree / "work" / "f.txt"
        ahead.write_text("keep", encoding="utf-8")
        os.utime(ahead, (later + 5 * HOUR, later + 5 * HOUR))
        name = "work"
    else:
        (tree / "f.txt").write_text("keep", encoding="utf-8")
        os.link(tree / "f.txt", tmp_path / "other-name")  # two links: never counts
        name = "f.txt"
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    real_judge = review_scratch.judge_liveness_fd
    moved = []

    def move_into_the_aside(fd, display, *args, **kwargs):
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX) and not moved:
            os.rename(tree / name, os.path.join(display, name))
            moved.append(display)
        return real_judge(fd, display, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", move_into_the_aside)
    rc, payload, err = _sweep(capsys, parent)
    assert moved, "the injected move never ran"
    assert rc == 0 and payload["swept"] == [] and _asides(parent) == [], (payload, err)
    assert (root / name).exists()
    why = f"{review_scratch.NO_MARKER_REASON}: not empty after rename"
    assert _reasons(payload)[root.name] == why, payload
    assert [line for line in err.splitlines() if _q(root) in line] == [
        f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} without judging it: {why}; "
        "not recorded, so a later sweep judges it again"
    ], err
    cache = parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE
    records = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    assert root.name not in records, records
    rc, payload, err = _sweep(capsys, parent)
    assert rc == 0 and payload["swept"] == [], (payload, err)
    assert _reasons(payload)[root.name] == review_scratch.NO_MARKER_REASON, payload


def test_an_empty_unmarked_root_that_receives_a_file_dated_ahead_before_its_walk_is_kept_unrecorded(
    tmp_path, capsys, monkeypatch
):
    """An empty unmarked root vouched for by its own times that receives, before
    its first walk, a file dated over the slack ahead is kept as a refill:
    unrecorded, and never with a promise that a later sweep removes it."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", marker=False, files=())
    later = time.time() + 200 * HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    real_judge = review_scratch.judge_liveness_fd
    moved = []

    def a_file_dated_ahead_lands_first(fd, display, *args, **kwargs):
        if display == str(root) and not moved:
            ahead = root / "f.txt"
            ahead.write_text("keep", encoding="utf-8")
            os.utime(ahead, (later + 5 * HOUR, later + 5 * HOUR))
            moved.append(display)
        return real_judge(fd, display, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", a_file_dated_ahead_lands_first)
    rc, payload, err = _sweep(capsys, parent)
    assert moved, "the injected file never landed"
    assert rc == 0 and payload["swept"] == [] and _asides(parent) == [], (payload, err)
    assert (root / "f.txt").read_text(encoding="utf-8") == "keep"
    why = f"{review_scratch.NO_MARKER_REASON}: not empty"
    assert _reasons(payload)[root.name] == why, payload
    assert [line for line in err.splitlines() if _q(root) in line] == [
        f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} without judging it: {why}; "
        "not recorded, so a later sweep judges it again"
    ], err
    cache = parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE
    records = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    assert root.name not in records, records


@pytest.mark.parametrize("root_kind", ["empty-unmarked", "marked"])
@pytest.mark.parametrize("back", ["renamed-back", "name-taken"])
def test_a_re_check_that_meets_an_unreadable_directory_names_where_it_is_now(
    tmp_path, capsys, monkeypatch, root_kind, back
):
    """A root whose aside receives, before the re-check, a directory it may search
    but not read is kept, recorded as 'cannot judge after rename', like any root.
    Renamed back, the warning and the record name that directory under the root's
    own name; left aside because the name was taken, they name it in the aside,
    where it still is."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    if root_kind == "marked":
        root = make_session_root(parent, "0a1b2c3d")
    else:
        root = make_session_root(parent, "0a1b2c3d", marker=False, files=())
    later = time.time() + 200 * HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    tree = tmp_path / "tree"
    (tree / "work" / "sub").mkdir(parents=True)
    (tree / "work" / "f.txt").write_text("keep", encoding="utf-8")
    real_judge = review_scratch.judge_liveness_fd
    moved = []

    def an_unreadable_directory_lands_in_the_aside(fd, display, *args, **kwargs):
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX) and not moved:
            os.rename(tree / "work", os.path.join(display, "work"))
            os.chmod(os.path.join(display, "work", "sub"), 0o300)
            if back == "name-taken":
                root.mkdir(mode=0o700)  # the session makes its root again meanwhile
            moved.append(display)
        return real_judge(fd, display, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", an_unreadable_directory_lands_in_the_aside)
    try:
        rc, payload, err = _sweep(capsys, parent)
        assert moved, "the injected move never ran"
        assert rc == 0 and payload["swept"] == [], (payload, err)
        aside = moved[0]
        if back == "renamed-back":
            assert _asides(parent) == [] and (root / "work" / "f.txt").read_text(encoding="utf-8") == "keep"
            why = f"cannot judge after rename: unreadable directory {_q(root / 'work' / 'sub')}"
            assert _reasons(payload)[root.name] == why, payload
            assert [line for line in err.splitlines() if _q(root) in line] == [
                f"{review_scratch.UNJUDGED_PREFIX}{_q(root)} without judging it: {why}; "
                "remove it by hand once its session is dead"
            ], err
            assert review_scratch.SWEEPING_PREFIX not in err, err
            records = json.loads((parent / f"pact-review-{OWN}" / review_scratch.SWEEP_CACHE).read_text(encoding="utf-8"))
            assert records[root.name]["reason"] == why, records
        else:
            assert _asides(parent) == [os.path.basename(aside)] and list(root.iterdir()) == []
            why = f"cannot judge after rename: unreadable directory {_q(os.path.join(aside, 'work', 'sub'))}"
            warning = f"review-scratch: warning: {why}; left as {_q(aside)} because {_q(root.name)} exists"
            assert [line for line in err.splitlines() if "warning" in line] == [warning], err
    finally:
        for sub in (root / "work" / "sub", os.path.join(moved[0], "work", "sub") if moved else None):
            if sub is not None and os.path.isdir(sub):
                os.chmod(sub, 0o700)


def test_an_empty_unmarked_root_refilled_with_a_fresh_entry_is_kept_live(tmp_path, capsys, monkeypatch):
    """An empty unmarked root whose aside receives a fresh entry before the
    re-check is kept as 'live after rename', not as a refill."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", marker=False, files=())
    later = time.time() + 200 * HOUR
    monkeypatch.setattr(review_scratch, "_now", lambda: later)
    tree = tmp_path / "tree"
    (tree / "work").mkdir(parents=True)
    fresh = tree / "work" / "f.txt"
    fresh.write_text("keep", encoding="utf-8")
    os.utime(fresh, (later, later))
    real_judge = review_scratch.judge_liveness_fd
    moved = []

    def a_fresh_tree_lands_in_the_aside(fd, display, *args, **kwargs):
        if os.path.basename(display).startswith(review_scratch.SWEEPING_PREFIX) and not moved:
            os.rename(tree / "work", os.path.join(display, "work"))
            moved.append(display)
        return real_judge(fd, display, *args, **kwargs)

    monkeypatch.setattr(review_scratch, "judge_liveness_fd", a_fresh_tree_lands_in_the_aside)
    rc, payload, err = _sweep(capsys, parent)
    assert moved, "the injected move never ran"
    assert rc == 0 and payload["swept"] == [] and _asides(parent) == [], (payload, err)
    assert (root / "work" / "f.txt").read_text(encoding="utf-8") == "keep"
    assert _reasons(payload)[root.name] == f"live after rename: {root / 'work' / 'f.txt'}", payload



def test_rebasing_a_detail_moves_only_whole_path_components():
    """A detail naming the aside, bare or as quoted() writes it, names the root
    instead once the root is back under its name; a longer sibling name that only
    starts with the aside's is left as it is."""
    old, new = "/p\nq/.pact-review-sweeping-0a1b2c3d-1-0011aabb", "/p\nq/pact-review-0a1b2c3d"
    rebase = review_scratch._rebase_path
    assert rebase(f"live after rename: {old}/r01/f.txt", old, new) == f"live after rename: {new}/r01/f.txt"
    assert rebase(f"live after rename: {old}", old, new) == f"live after rename: {new}"
    quoted_detail = f"cannot judge after rename: unreadable directory {_q(old + '/work')}"
    assert rebase(quoted_detail, old, new) == f"cannot judge after rename: unreadable directory {_q(new + '/work')}"
    assert rebase(f"cannot judge after rename: {_q(old)}: boom", old, new) == f"cannot judge after rename: {_q(new)}: boom"
    sibling = f"live after rename: {old}0/r01"
    assert rebase(sibling, old, new) == sibling


def _read_cache_records(parent, records):
    """What _read_sweep_cache makes of a cache file holding these records."""
    _write_own_cache(parent, records)
    own_fd = os.open(parent / f"pact-review-{OWN}", os.O_RDONLY | os.O_DIRECTORY)
    try:
        return review_scratch._read_sweep_cache(own_fd, str(parent))
    finally:
        os.close(own_fd)


def _stamps(path, reason, when):
    st = os.stat(path)
    return {
        "dev": st.st_dev, "ino": st.st_ino, "mtime_ns": st.st_mtime_ns, "ctime_ns": st.st_ctime_ns,
        "reason": reason, "when": when,
    }


@pytest.mark.parametrize("case", ["missing-dev", "missing-ino", "under-a-budget-record", "not-cannot-delete", "valid"])
def test_the_cache_reader_keeps_a_held_record_only_when_it_is_valid(tmp_path, case):
    """The reader keeps a held record only inside a live record, only when it is a
    whole record and only when its reason is a cannot-delete one; any other held
    record is dropped and the outer record kept without it."""
    parent = sweep_parent_dir(tmp_path)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    now = time.time()
    held = _stamps(root, f"{review_scratch.CANNOT_DELETE_REASON}: {PROBE_ERROR}", now)
    outer_reason = review_scratch.LIVE_REASON
    if case in ("missing-dev", "missing-ino"):
        del held[case.removeprefix("missing-")]
    elif case == "under-a-budget-record":
        outer_reason = review_scratch.BUDGET_REASON
    elif case == "not-cannot-delete":
        held["reason"] = review_scratch.LIVE_REASON
    outer = {**_stamps(root, outer_reason, now), "held": held}
    record = _read_cache_records(parent, {root.name: outer})[root.name]
    if case == "valid":
        assert record["held"] == held, record
    else:
        assert "held" not in record and record["reason"] == outer_reason, record


@pytest.mark.parametrize("missing", ["dev", "ino"])
def test_a_sweep_reading_a_malformed_held_record_runs_on(tmp_path, capsys, clock, missing):
    """A live record whose held record lacks a field another process could have
    left out does not stop the sweep: the root is judged as with no held record
    and the sweep exits 0."""
    parent = sweep_parent_dir(tmp_path)
    make_session_root(parent, OWN)
    root = make_session_root(parent, "0a1b2c3d", age_hours=200)
    held = _stamps(root, f"{review_scratch.CANNOT_DELETE_REASON}: {PROBE_ERROR}", NOW)
    del held[missing]
    _write_own_cache(parent, {root.name: {**_stamps(root, review_scratch.LIVE_REASON, NOW), "held": held}})
    rc, payload, err = _sweep(capsys, parent, "--orphan-hours", "24")
    assert rc == 0 and payload["failed"] == [], err
    assert "sweep stopped" not in err and "(cached)" not in err, err
