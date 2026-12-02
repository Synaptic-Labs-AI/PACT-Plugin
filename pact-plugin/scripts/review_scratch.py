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
import json
import os
import re
import shutil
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
    if not os.path.isabs(root):
        raise Refusal(f"root must be an absolute path: {root}")
    if ".." in root.split(os.sep):
        raise Refusal(f"root must not contain a '..' component: {root}")
    norm = os.path.normpath(root)
    if norm == os.sep:
        raise Refusal("root must not be /")
    if not os.path.basename(norm).startswith(ROOT_PREFIX):
        raise Refusal(f"root basename must start with {ROOT_PREFIX}: {root}")
    if os.path.realpath(root) == os.path.realpath(os.path.expanduser("~")):
        raise Refusal("root must not be the home directory")
    if os.path.lexists(root) and os.path.islink(root):
        raise Refusal(f"root must not be a symlink: {root}")
    if os.path.lexists(root) and not os.path.isdir(root):
        raise Refusal(f"root exists and is not a directory: {root}")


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
    if threshold < 0:
        raise UsageError(f"minimum free space must be >= 0 GiB: {threshold}")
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


def _remove_tree_once(path):
    for entry in os.scandir(path):
        if entry.is_symlink():
            os.unlink(entry.path)  # remove the link; never follow or chmod it
        elif entry.is_dir(follow_symlinks=False):
            os.chmod(entry.path, 0o700)  # chmod first, so a mode-000 tree is deletable
            _remove_tree_once(entry.path)
        else:
            os.unlink(entry.path)  # unlink needs the parent's write bit, not the file's
    os.chmod(path, 0o700)
    os.rmdir(path)


def safe_remove(path):
    """Remove path, retrying once; return [(leftover, error)] on failure.

    Never shutil.rmtree(ignore_errors=True): a silently undeleted tree would
    leave the caller reporting success while the disk stays full.
    """
    failure = None
    for _ in range(2):
        try:
            _remove_tree_once(path)
            return []
        except OSError as exc:
            failure = (path, f"{type(exc).__name__}: {exc}")
        if not os.path.lexists(path):
            return []
    return [failure] if failure is not None else []


def clear_tmp(round_path, failures, warnings):
    """Empty <round>/tmp without removing tmp itself."""
    tmp = os.path.join(round_path, "tmp")
    if os.path.islink(tmp):
        warnings.append(f"review-scratch: warning: skipped {tmp}: symlink")
        return
    if not os.path.isdir(tmp):
        return
    try:
        os.chmod(tmp, 0o700)  # chmod first, so a mode-000 tmp is still emptyable
        children = list(os.scandir(tmp))
    except OSError as exc:
        failures.append((tmp, f"{type(exc).__name__}: {exc}"))
        return
    for entry in children:
        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            try:
                os.unlink(entry.path)
            except OSError as exc:
                failures.append((entry.path, f"{type(exc).__name__}: {exc}"))
        else:
            failures.extend(safe_remove(entry.path))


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
    root = args.root
    validate_root(root)
    validate_label(args.label)
    round_dir = os.path.join(root, args.label)
    failures = []
    if not os.path.isdir(root):
        status = f"absent={round_dir}"
    elif not os.path.lexists(round_dir):
        status = f"absent={round_dir}"
    else:
        root_real = os.path.realpath(root)
        if os.path.islink(round_dir) or os.path.dirname(os.path.realpath(round_dir)) != root_real:
            raise Refusal(f"round is not a plain directory inside the root: {round_dir}")
        failures = safe_remove(round_dir)
        status = f"removed={round_dir}"
    sys.stderr.write(f"review-scratch: end {args.label} {status}{format_failures(failures)}\n")
    return DELETE_FAILED if failures else OK


def cmd_prune(args):
    root = args.root
    validate_root(root)
    validate_keep(args.keep)
    if not os.path.isdir(root):
        sys.stderr.write(
            f"review-scratch: prune keep={args.keep} kept=- pruned=-\n"
        )
        return OK
    candidates, warnings = scan_rounds(root, os.path.realpath(root))
    kept = candidates[: args.keep]
    doomed = candidates[args.keep:]
    pruned = []
    failures = []
    for path, _, _ in doomed:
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
    root = args.root
    validate_root(root)
    validate_label(args.label)
    validate_lane(args.lane)
    validate_keep(args.keep)

    try:
        os.makedirs(root, exist_ok=True)
    except OSError as exc:
        raise UsageError(f"cannot create root {root}: {exc}")
    root_real = os.path.realpath(root)

    candidates, warnings = scan_rounds(root, root_real)
    round_dir = os.path.join(root, args.label)
    target_exists = os.path.lexists(round_dir)
    if target_exists and (os.path.islink(round_dir) or not in_root(round_dir, root_real)):
        raise Refusal(f"target round is not a plain directory inside the root: {round_dir}")

    pruned = []
    failures = []
    others = [item for item in candidates if item[0] != round_dir]
    survivors = others[: max(args.keep - 1, 0)]
    for path, _, _ in others[len(survivors):]:
        removed = safe_remove(path)
        if removed:
            failures.extend(removed)
        else:
            pruned.append(path)
    for path, _, _ in survivors:
        clear_tmp(path, failures, warnings)

    extra_prunable = list(survivors)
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
        os.makedirs(round_dir, exist_ok=True)
        os.makedirs(tmp_dir, exist_ok=True)
        if lane_dir is not None:
            os.makedirs(lane_dir, exist_ok=True)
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