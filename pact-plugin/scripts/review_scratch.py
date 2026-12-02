#!/usr/bin/env python3
"""Lead-owned lifecycle for review-round scratch directories.

Invoked from command prose, never by a reviewer:

  begin  --root R --label rNN [--lane LANE] [--keep 2] [--min-free-gb 15]
  end    --root R --label rNN
  prune  --root R --keep N

A root is a session-scoped directory whose basename starts with
"pact-review-". Every deletion is confined to realpath(root): a candidate is
removed only when it is a real directory whose parent resolves to the root.
Symlinked entries are unlinked, never followed; a symlinked root leaf is
refused.

Exit codes: 0 ok, 1 usage or environment error, 2 safety refusal, 3 free
space below threshold, 4 a deletion failed after one retry (leftover
reported; begin still creates the round).
"""

import argparse
import errno
import json
import math
import os
import re
import shutil
import stat
import sys

OK = 0
USAGE = 1
REFUSED = 2
BELOW_THRESHOLD = 3
DELETE_FAILED = 4

ROOT_PREFIX = "pact-review-"
ROUND_RE = re.compile(r"r[0-9]+")
LANE_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
GIB = 1024 ** 3
DEFAULT_MIN_FREE_GB = 15.0
TMPDIR_WARN_CHARS = 100


class Refusal(Exception):
    """A safety check failed; exit 2."""


class UsageError(Exception):
    """A flag or environment value is invalid; exit 1."""


class _Parser(argparse.ArgumentParser):
    """Keep argparse's exit code out of the safety-refusal band.

    argparse exits 2 on a usage error by default, which would read as a
    safety refusal; exit 1 instead.
    """

    def error(self, message):
        sys.stderr.write(f"review-scratch: error: {message}\n")
        sys.exit(USAGE)


def build_parser():
    parser = _Parser(
        prog="review-scratch",
        description="Lead-owned lifecycle for review-round scratch directories.",
    )
    subs = parser.add_subparsers(dest="command", required=True)

    begin = subs.add_parser("begin", help="create a round, prune old rounds, check free space")
    begin.add_argument("--root", required=True)
    begin.add_argument("--label", required=True)
    begin.add_argument("--lane")
    begin.add_argument("--keep", type=int, default=2)
    begin.add_argument("--min-free-gb", type=float)

    end = subs.add_parser("end", help="remove one round directory")
    end.add_argument("--root", required=True)
    end.add_argument("--label", required=True)

    prune = subs.add_parser("prune", help="cap the number of retained rounds")
    prune.add_argument("--root", required=True)
    prune.add_argument("--keep", type=int, required=True)
    return parser


def validate_root(root):
    """Return the normalized root every caller must then use.

    Normalizing here, once, is the point: a trailing separator or a '/.' makes
    os.path.islink() look at a different path than makedirs/scandir/realpath
    operate on, so a symlinked root would pass the guard and be used anyway.
    """
    if not os.path.isabs(root):
        raise Refusal(f"root must be an absolute path: {root}")
    if ".." in root.split(os.sep):
        raise Refusal(f"root must not contain a '..' component: {root}")
    root = os.path.normpath(root)
    if root == os.sep:
        raise Refusal("root must not be /")
    if os.path.abspath(root) != root:
        raise Refusal(f"root must be an absolute normalized path: {root}")
    if not os.path.basename(root).startswith(ROOT_PREFIX):
        raise Refusal(f"root basename must start with {ROOT_PREFIX}: {root}")
    if not os.path.basename(os.path.realpath(root)).startswith(ROOT_PREFIX):
        raise Refusal(f"resolved root basename must start with {ROOT_PREFIX}: {root}")
    if os.path.realpath(root) == os.path.realpath(os.path.expanduser("~")):
        raise Refusal("root must not be the home directory")
    if os.path.lexists(root) and os.path.islink(root):
        raise Refusal(f"root must not be a symlink: {root}")
    if os.path.lexists(root) and not os.path.isdir(root):
        raise Refusal(f"root exists and is not a directory: {root}")
    return root


def check_dir_safety(path, role):
    """Refuse a root or target round another user could have tampered with.

    lstat, so a leaf swapped for a symlink is judged as a link (its mode has
    the group/other-write bits) instead of as its target.
    """
    try:
        st = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return  # Already gone: there is nothing left to guard.
    except OSError as exc:
        raise Refusal(f"cannot verify {role} safety at {path}: {exc}")
    if st.st_uid != os.geteuid() or (st.st_mode & 0o022) != 0:
        raise Refusal(
            f"{role} must be owned by the current user with no group/other write bit: {path}"
        )


def dir_is_safe(path):
    """A non-target candidate is deletable only when it is ours and not group/other-writable.

    A vanished path counts as safe: there is nothing left to delete.
    """
    try:
        st = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return st.st_uid == os.geteuid() and (st.st_mode & 0o022) == 0


def report_unsafe(path, warnings):
    warnings.append(
        f"review-scratch: warning: skipped {path}: not owned by the current user "
        "or group/other-writable"
    )


def ensure_private_dir(path):
    """Create path if needed and make its final component 0o700, never following a link."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise Refusal(f"scratch path must be a plain directory: {path}")
        raise
    try:
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)


def validate_label(label):
    if not ROUND_RE.fullmatch(label):
        raise Refusal(f"label must match r<digits>: {label!r}")


def validate_lane(lane):
    if lane is not None and not LANE_RE.fullmatch(lane):
        raise Refusal(f"lane must match [a-z0-9][a-z0-9-]*: {lane!r}")


def validate_keep(keep):
    if keep < 0:
        raise UsageError(f"--keep must be >= 0: {keep}")


def resolve_min_free_gb(flag_value):
    if flag_value is not None:
        threshold = flag_value
    else:
        env_value = os.environ.get("PACT_REVIEW_MIN_FREE_GB")
        if env_value is None:
            threshold = DEFAULT_MIN_FREE_GB
        else:
            try:
                threshold = float(env_value)
            except ValueError:
                raise UsageError(f"PACT_REVIEW_MIN_FREE_GB is not a number: {env_value!r}")
    if not math.isfinite(threshold) or threshold < 0:
        raise UsageError(f"minimum free space must be a finite number >= 0 GiB: {threshold}")
    return threshold


def in_root(path, root_real):
    """A deletable candidate: a real directory whose parent resolves to the root."""
    return (
        not os.path.islink(path)
        and os.path.isdir(path)
        and os.path.dirname(os.path.realpath(path)) == root_real
    )


def scan_rounds(root, root_real):
    """Round candidates newest first; mtimes captured once at scan time.

    Returns (candidates, warnings): candidates are (path, label, mtime)
    tuples ordered by (-mtime, -numeric label); entries that fail containment
    are returned as warnings and never become candidates.
    """
    candidates = []
    warnings = []
    with os.scandir(root) as entries:
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            if not ROUND_RE.fullmatch(entry.name):
                continue
            try:
                mtime = entry.stat(follow_symlinks=False).st_mtime
            except OSError as exc:
                warnings.append(f"review-scratch: warning: skipped {entry.path}: {exc}")
                continue
            if not in_root(entry.path, root_real):
                warnings.append(f"review-scratch: warning: skipped {entry.path}: outside the root")
                continue
            candidates.append((entry.path, entry.name, mtime))
    candidates.sort(key=lambda item: (-item[2], -int(item[1][1:])))
    return candidates, warnings


def open_dir_at(parent_fd, name):
    """Open a directory relative to its parent, refusing a symlink leaf.

    A mode-000 directory cannot be opened, so recover by chmodding the name
    first. Ownership and containment of the candidate were checked before the
    delete started. Residual race: a name swapped for a symlink between the
    chmod and the open could chmod the link's target; O_NOFOLLOW still keeps
    the open and every later step from following it.
    """
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    except PermissionError:
        st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        if not stat.S_ISDIR(st.st_mode):
            raise
        os.chmod(name, 0o700, dir_fd=parent_fd)
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)


def clear_dir_fd(fd, display_path, failures):
    """Remove every entry of an open directory, never following a symlink."""
    with os.scandir(fd) as entries:
        for entry in entries:
            entry_path = os.path.join(display_path, entry.name)
            try:
                if entry.is_symlink():
                    os.unlink(entry.name, dir_fd=fd)  # remove the link, never follow it
                    continue
                try:
                    child_fd = open_dir_at(fd, entry.name)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        # Swapped for a link or a file after the scan: unlink, never follow.
                        os.unlink(entry.name, dir_fd=fd)
                    else:
                        failures.append((entry_path, f"{type(exc).__name__}: {exc}"))
                    continue
                try:
                    os.fchmod(child_fd, 0o700)  # fchmod FIRST, so a read-only tree is deletable
                    before = len(failures)
                    clear_dir_fd(child_fd, entry_path, failures)
                finally:
                    os.close(child_fd)
                if len(failures) == before:
                    os.rmdir(entry.name, dir_fd=fd)
            except OSError as exc:
                failures.append((entry_path, f"{type(exc).__name__}: {exc}"))


def _remove_tree_once(path, failures):
    """Remove path relative to its parent's fd; never re-resolve a checked name."""
    parent = os.path.dirname(path)
    name = os.path.basename(path)
    parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = open_dir_at(parent_fd, name)
        try:
            os.fchmod(fd, 0o700)
            clear_dir_fd(fd, path, failures)
        finally:
            os.close(fd)
        os.rmdir(name, dir_fd=parent_fd)
    finally:
        os.close(parent_fd)


def safe_remove(path):
    """Remove path, retrying once; return [(leftover, error)] on failure.

    Never shutil.rmtree(ignore_errors=True): a silently undeleted tree would
    leave the caller reporting success while the disk stays full.
    """
    failures = []
    for _ in range(2):
        failures = []
        try:
            _remove_tree_once(path, failures)
        except OSError as exc:
            failures.append((path, f"{type(exc).__name__}: {exc}"))
        if not failures:
            return []
        if not os.path.lexists(path):
            return []
    return failures


def clear_tmp(round_path, failures, warnings):
    """Empty <round>/tmp without removing tmp itself."""
    tmp = os.path.join(round_path, "tmp")
    if os.path.islink(tmp):
        warnings.append(f"review-scratch: warning: skipped {tmp}: symlink")
        return
    if not os.path.isdir(tmp):
        return
    try:
        round_fd = os.open(round_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        failures.append((tmp, f"{type(exc).__name__}: {exc}"))
        return
    try:
        try:
            tmp_fd = open_dir_at(round_fd, "tmp")
        except OSError as exc:
            failures.append((tmp, f"{type(exc).__name__}: {exc}"))
            return
        try:
            os.fchmod(tmp_fd, 0o700)
            clear_dir_fd(tmp_fd, tmp, failures)
        except OSError as exc:
            failures.append((tmp, f"{type(exc).__name__}: {exc}"))
        finally:
            os.close(tmp_fd)
    finally:
        os.close(round_fd)


def nearest_existing(path):
    while not os.path.lexists(path):
        parent = os.path.dirname(path)
        if parent == path:
            return path
        path = parent
    return path


def measure_free(path):
    """Free bytes at path, or its nearest existing ancestor."""
    return shutil.disk_usage(nearest_existing(path)).free


def format_failures(failures):
    return "".join(f"; failed={path}: {error}" for path, error in failures)


def cmd_end(args):
    root = validate_root(args.root)
    validate_label(args.label)
    round_dir = os.path.join(root, args.label)
    failures = []
    if not os.path.isdir(root):
        status = f"absent={round_dir}"
    else:
        check_dir_safety(root, "root")
        if not os.path.lexists(round_dir):
            status = f"absent={round_dir}"
        else:
            root_real = os.path.realpath(root)
            if os.path.islink(round_dir) or os.path.dirname(
                os.path.realpath(round_dir)
            ) != root_real:
                raise Refusal(f"round is not a plain directory inside the root: {round_dir}")
            check_dir_safety(round_dir, "round")
            failures = safe_remove(round_dir)
            status = f"removed={round_dir}"
    sys.stderr.write(f"review-scratch: end {args.label} {status}{format_failures(failures)}\n")
    return DELETE_FAILED if failures else OK


def cmd_prune(args):
    root = validate_root(args.root)
    validate_keep(args.keep)
    if not os.path.isdir(root):
        sys.stderr.write(
            f"review-scratch: prune keep={args.keep} kept=- pruned=-\n"
        )
        return OK
    check_dir_safety(root, "root")
    candidates, warnings = scan_rounds(root, os.path.realpath(root))
    kept = candidates[: args.keep]
    doomed = candidates[args.keep:]
    safe_doomed = []
    for item in doomed:
        if dir_is_safe(item[0]):
            safe_doomed.append(item)
        else:
            report_unsafe(item[0], warnings)
    pruned = []
    failures = []
    for path, _, _ in safe_doomed:
        removed = safe_remove(path)
        if removed:
            failures.extend(removed)
        else:
            pruned.append(path)
    kept_labels = ",".join(label for _, label, _ in kept) or "-"
    pruned_labels = ",".join(os.path.basename(path) for path in pruned) or "-"
    sys.stderr.write(
        f"review-scratch: prune keep={args.keep} kept={kept_labels} pruned={pruned_labels}"
        f"{format_failures(failures)}\n"
    )
    for warning in warnings:
        sys.stderr.write(warning + "\n")
    return DELETE_FAILED if failures else OK


def cmd_begin(args):
    threshold_gb = resolve_min_free_gb(args.min_free_gb)
    root = validate_root(args.root)
    validate_label(args.label)
    validate_lane(args.lane)
    validate_keep(args.keep)

    if os.path.isdir(root):
        check_dir_safety(root, "root")
    try:
        ensure_private_dir(root)
    except OSError as exc:
        raise UsageError(f"cannot create root {root}: {exc}")
    root_real = os.path.realpath(root)

    candidates, warnings = scan_rounds(root, root_real)
    round_dir = os.path.join(root, args.label)
    target_exists = os.path.lexists(round_dir)
    if target_exists and (os.path.islink(round_dir) or not in_root(round_dir, root_real)):
        raise Refusal(f"target round is not a plain directory inside the root: {round_dir}")
    if target_exists:
        check_dir_safety(round_dir, "round")

    pruned = []
    failures = []
    others = [item for item in candidates if item[0] != round_dir]
    survivors = others[: max(args.keep - 1, 0)]
    # Validate every candidate before any deletion; an unsafe one is skipped
    # and reported, never deleted or cleared.
    safe_paths = set()
    for item in others:
        if dir_is_safe(item[0]):
            safe_paths.add(item[0])
        else:
            report_unsafe(item[0], warnings)
    safe_survivors = [item for item in survivors if item[0] in safe_paths]
    safe_doomed = [item for item in others[len(survivors):] if item[0] in safe_paths]
    for path, _, _ in safe_doomed:
        removed = safe_remove(path)
        if removed:
            failures.extend(removed)
        else:
            pruned.append(path)
    for path, _, _ in safe_survivors:
        clear_tmp(path, failures, warnings)

    extra_prunable = list(safe_survivors)
    try:
        free = measure_free(root)
    except OSError as exc:
        sys.stderr.write(f"review-scratch: refused: cannot measure free space at {root}: {exc}\n")
        return BELOW_THRESHOLD
    if free < threshold_gb * GIB:
        for path, _, _ in extra_prunable:
            removed = safe_remove(path)
            if removed:
                failures.extend(removed)
            else:
                pruned.append(path)
        try:
            free = measure_free(root)
        except OSError as exc:
            sys.stderr.write(
                f"review-scratch: refused: cannot measure free space at {root}: {exc}\n"
            )
            return BELOW_THRESHOLD
        if free < threshold_gb * GIB:
            parent = os.path.dirname(root)
            sys.stderr.write(
                f"review-scratch: refused: {free / GIB:.1f} GiB free at {root}, threshold "
                f"{threshold_gb:g} GiB after pruning {len(pruned)} round(s); override with "
                f"--min-free-gb or PACT_REVIEW_MIN_FREE_GB; older session roots under "
                f"{parent}/pact-review-* can be swept manually after listing them "
                f"(find {parent} -maxdepth 1 -type d -name 'pact-review-*' -mtime +7 -print)\n"
            )
            return BELOW_THRESHOLD

    tmp_dir = os.path.join(round_dir, "tmp")
    lane_dir = os.path.join(round_dir, args.lane) if args.lane is not None else None
    for checked in (tmp_dir, lane_dir):
        if checked is not None and os.path.lexists(checked) and os.path.islink(checked):
            raise Refusal(f"scratch path must not be a symlink: {checked}")
    try:
        ensure_private_dir(round_dir)
        ensure_private_dir(tmp_dir)
        if lane_dir is not None:
            ensure_private_dir(lane_dir)
    except OSError as exc:
        raise UsageError(f"cannot create round directory {round_dir}: {exc}")

    tmpdir_len = len(tmp_dir)
    present_rounds = {path for path, _, _ in candidates if os.path.lexists(path)}
    present_rounds.add(round_dir)
    payload = {
        "root": root,
        "round_dir": round_dir,
        "scratch_dir": round_dir,
        "tmp": tmp_dir,
        "tmpdir_len": tmpdir_len,
        "pruned": pruned,
    }
    print(json.dumps(payload))
    lane_report = args.lane if args.lane is not None else "none"
    sys.stderr.write(
        f"review-scratch: begin {args.label} lane={lane_report} root={root} "
        f"kept={len(present_rounds)} pruned={len(pruned)} free={free / GIB:.1f}GiB "
        f"tmpdir_len={tmpdir_len}{format_failures(failures)}\n"
    )
    if tmpdir_len > TMPDIR_WARN_CHARS:
        sys.stderr.write(
            f"review-scratch: warning: TMPDIR path is {tmpdir_len} chars; the AF_UNIX "
            f"sun_path budget is 104 bytes on macOS and 108 on Linux, and the bench "
            f"sandbox bridge uses a stricter 51-char budget "
            f"(bench/external/runner/native_eval.py:58-61).\n"
        )
    for warning in warnings:
        sys.stderr.write(warning + "\n")
    return DELETE_FAILED if failures else OK


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == "begin":
            return cmd_begin(args)
        if args.command == "end":
            return cmd_end(args)
        return cmd_prune(args)
    except Refusal as exc:
        sys.stderr.write(f"review-scratch: refused: {exc}\n")
        return REFUSED
    except UsageError as exc:
        sys.stderr.write(f"review-scratch: error: {exc}\n")
        return USAGE


if __name__ == "__main__":
    sys.exit(main())