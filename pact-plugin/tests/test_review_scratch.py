"""Tests for scripts/review_scratch.py — the lead-owned review scratch lifecycle.

Risk tier: CRITICAL. This module deletes directories in consumer sessions, so
the containment controls (tests 4 and 13) are load-bearing: without them
"nothing was deleted" and "the guard passed" are indistinguishable.
"""

import errno
import json
import os
import stat
import subprocess
import sys
import types
from pathlib import Path

import pytest

import review_scratch  # pyright: ignore[reportMissingImports]  # conftest adds scripts/ to sys.path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "review_scratch.py"


def make_root(tmp_path, name="pact-review-test"):
    root = tmp_path / name
    root.mkdir(mode=0o700)
    return root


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


def run(capsys, *argv):
    """Invoke the CLI seam in-process; return (rc, stdout, stderr)."""
    rc = review_scratch.main(list(argv))
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def test_retention_is_numeric_not_lexical(tmp_path, capsys):
    root = make_root(tmp_path)
    for label in ("r2", "r10", "r11"):
        make_round(root, label, mtime=1_700_000_000)
    rc, _out, _err = run(capsys, "prune", "--root", str(root), "--keep", "2")
    assert rc == 0
    assert sorted(path.name for path in root.iterdir()) == ["r10", "r11"]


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
    assert sorted(path.name for path in root.iterdir()) == sorted(expected)


def test_retention_orders_by_mtime_not_name(tmp_path, capsys):
    root = make_root(tmp_path)
    make_round(root, "r11", mtime=1_000)
    make_round(root, "r10", mtime=2_000)
    make_round(root, "r2", mtime=3_000)
    rc, _out, _err = run(capsys, "prune", "--root", str(root), "--keep", "2")
    assert rc == 0
    assert sorted(path.name for path in root.iterdir()) == ["r10", "r2"]


def test_containment_positive_control(tmp_path, capsys):
    root = make_root(tmp_path)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    link = root / "r0"
    link.symlink_to(foreign, target_is_directory=True)
    real_round = make_round(root, "r1", files=("scratch.txt",))
    rc, _out, _err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0
    # Positive control: a real round in the root was deleted in the same run.
    assert not real_round.exists()
    # The foreign directory and the symlink to it were neither followed nor removed.
    assert link.is_symlink()
    assert (foreign / "keep.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("label", ["r1/../x", "../r1", "r1\n"])
def test_labels_with_separators_or_dotdot_are_refused(tmp_path, capsys, label):
    root = make_root(tmp_path)
    rc, out, err = run(capsys, "end", "--root", str(root), "--label", label)
    assert rc == 2
    assert "refused" in err
    assert out == ""


def test_missing_root_is_success_for_end_and_prune(tmp_path, capsys):
    root = tmp_path / "pact-review-missing"
    rc, out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 0
    assert out == ""
    assert "absent=" in err
    rc, out, _err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 0
    assert out == ""


def test_free_above_threshold_does_not_prune(tmp_path, capsys, monkeypatch):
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
    assert sorted(path.name for path in root.iterdir()) == ["r1", "r2"]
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
    assert sorted(path.name for path in root.iterdir()) == ["r2"]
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
    assert str(round_dir) in err
    assert round_dir.is_dir()


def test_cli_subprocess_roundtrip(tmp_path):
    root = tmp_path / "pact-review-cli"
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "begin",
            "--root",
            str(root),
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
        [sys.executable, str(SCRIPT), "begin", "--root", str(root)],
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


def sized_root(tmp_path, total_len):
    name_len = total_len - len(str(tmp_path)) - 1
    assert name_len >= len("pact-review-"), "tmp_path too long for this boundary test"
    name = "pact-review-" + "x" * (name_len - len("pact-review-"))
    root = tmp_path / name
    assert len(str(root)) == total_len
    return root


def test_tmpdir_len_warning_boundary(tmp_path, capsys):
    root_100 = sized_root(tmp_path, 92)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root_100), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    assert "tmpdir_len=100" in err
    assert "review-scratch: warning:" not in err

    root_101 = sized_root(tmp_path, 93)
    rc, _out, err = run(
        capsys, "begin", "--root", str(root_101), "--label", "r01", "--min-free-gb", "0"
    )
    assert rc == 0
    assert "tmpdir_len=101" in err
    assert "warning: TMPDIR path is 101 chars" in err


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


def test_end_refuses_a_symlinked_round(tmp_path, capsys):
    """A round entry that is a symlink is a safety refusal, not a delete.

    The link points at a real directory INSIDE the root, so the parent
    containment check cannot refuse it; the islink branch is the only guard.
    Without that branch safe_remove() would walk the link's target and delete
    the target's contents before failing on the link itself.
    """
    root = make_root(tmp_path)
    foreign = root / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("keep", encoding="utf-8")
    link = root / "r1"
    link.symlink_to(foreign, target_is_directory=True)
    rc, out, err = run(capsys, "end", "--root", str(root), "--label", "r1")
    assert rc == 2
    assert "refused" in err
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


def test_relative_root_is_refused(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    rc, out, err = run(
        capsys, "begin", "--root", "pact-review-relative", "--label", "r01",
        "--min-free-gb", "0",
    )
    assert rc == 2
    assert "refused" in err
    assert out == ""
    assert not (tmp_path / "pact-review-relative").exists()


def test_root_with_dotdot_component_is_refused(tmp_path, capsys):
    root = tmp_path / "pact-review-a" / ".." / "pact-review-b"
    rc, out, err = run(capsys, "prune", "--root", str(root), "--keep", "1")
    assert rc == 2
    assert "refused" in err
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
    assert rc == 2
    assert "refused" in err
    assert out == ""
    assert not (root / "r01").exists()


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
        rc, out, err = run(capsys, *argv)
        assert rc == 2
        assert "refused" in err
        assert out == ""
    assert (round_dir / "keep.txt").is_file()


def test_unsafe_candidate_round_is_skipped_and_reported(tmp_path, capsys):
    root = make_root(tmp_path)
    unsafe = make_round(root, "r0", files=("keep.txt",))
    make_round(root, "r1", mtime=2_000)
    os.utime(unsafe, (1_000, 1_000))
    os.chmod(unsafe, 0o770)
    rc, _out, err = run(capsys, "prune", "--root", str(root), "--keep", "0")
    assert rc == 0
    assert f"skipped {unsafe}" in err
    assert (unsafe / "keep.txt").is_file()


def test_unsafe_survivor_round_tmp_is_not_cleared(tmp_path, capsys):
    root = make_root(tmp_path)
    safe = make_round(root, "r0", mtime=1_000, files=("tmp/old.txt",))
    unsafe = make_round(root, "r1", mtime=2_000, files=("tmp/keep.txt",))
    os.chmod(unsafe, 0o770)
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
    assert f"skipped {unsafe}" in err
    assert (unsafe / "tmp" / "keep.txt").is_file()
    assert not safe.exists()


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


def test_an_unstatable_candidate_is_skipped_not_deleted(tmp_path, capsys, monkeypatch):
    root = make_root(tmp_path)
    make_round(root, "r0")
    target = str(root / "r0")
    real_stat = os.stat

    def fake_stat(path, *args, **kwargs):
        if kwargs.get("follow_symlinks") is False and os.fspath(path) == target:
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
