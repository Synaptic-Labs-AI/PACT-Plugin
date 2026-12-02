#!/usr/bin/env python3
"""Lead-owned lifecycle for review-round scratch directories.

Invoked from command prose, never by a reviewer:

  begin  --root R --session TAG --label rNN [--lane LANE] [--keep 2] [--min-free-gb 15]
  end    --root R --session TAG --label rNN
  prune  --root R --session TAG --keep N

--session is required and must match the root: the root basename is
"pact-review-<tag>". A `.session` marker inside the root records the tag; a
marker that disagrees with --session is refused, and a root without a marker
(this PR's earlier roots) is adopted by begin and warned about by end/prune.

The root's parent directory must already exist: os.makedirs() applies its mode
only to the leaf it creates, so intermediates would inherit the caller's umask.

Every deletion is confined to realpath(root): a candidate is removed only when
it is a real directory whose parent resolves to the root. Symlinked entries are
unlinked, never followed; a symlinked root leaf is refused; traversal never
crosses into a child directory on a different device (a mount point is skipped
and reported). Deletion holds one open descriptor per directory depth, so a
tree deeper than RLIMIT_NOFILE reports leftovers at exit 4 rather than
crashing.

Exit codes: 0 ok, 1 usage or environment error, 2 safety refusal (an unsafe
root, label, lane, or a session marker that does not match; a malformed --label
or --lane is a refusal, not a usage error), 3 free space below the threshold OR
free space could not be measured (fail closed), 4 a deletion failed after one
retry (leftover reported; begin still creates the round).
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
SESSION_MARKER = ".session"
ROUND_RE = re.compile(r"r[0-9]+")
LANE_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
GIB = 1024 ** 3
DEFAULT_MIN_FREE_GB = 15.0
TMPDIR_WARN_BYTES = 100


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
    begin.add_argument("--session", required=True)
    begin.add_argument("--label", required=True)
    begin.add_argument("--lane")
    begin.add_argument("--keep", type=int, default=2)
    begin.add_argument("--min-free-gb", type=float)

    end = subs.add_parser("end", help="remove one round directory")
    end.add_argument("--root", required=True)
    end.add_argument("--session", required=True)
    end.add_argument("--label", required=True)

    prune = subs.add_parser("prune", help="cap the number of retained rounds")
    prune.add_argument("--root", required=True)
    prune.add_argument("--session", required=True)
    prune.add_argument("--keep", type=int, required=True)
    return parser


def validate_root(root, session):
    """Return the normalized root every caller must then use.

    Normalizing here, once, is the point: a trailing separator or a '/.' makes
    os.path.islink() look at a different path than makedirs/scandir/realpath
    operate on, so a symlinked root would pass the guard and be used anyway.
    --session is a separate input so a stale tag cannot be inferred from the
    root it is meant to validate.
    """
    if not session:
        raise UsageError("--session must be non-empty")
    if not os.path.isabs(root):
        raise Refusal(f"root must be an absolute path: {root}")
    if ".." in root.split(os.sep):
        raise Refusal(f"root must not contain a '..' component: {root}")
    root = os.path.normpath(root)
    if root == os.sep:
        raise Refusal("root must not be /")
    expected = f"{ROOT_PREFIX}{session}"
    if os.path.basename(root) != expected:
        raise Refusal(f"root basename must be {expected}: {root}")
    if os.path.realpath(root) == os.path.realpath(os.path.expanduser("~")):
        raise Refusal("root must not be the home directory")
    if os.path.lexists(root) and os.path.islink(root):
        raise Refusal(f"root must not be a symlink: {root}")
    if os.path.lexists(root) and not os.path.isdir(root):
        raise Refusal(f"root exists and is not a directory: {root}")
    # Last, so it cannot mask the leaf-symlink refusal above; a legitimate root
    # under a symlinked parent resolves to a different parent but the same leaf.
    if os.path.basename(os.path.realpath(root)) != expected:
        raise Refusal(f"resolved root basename must be {expected}: {root}")
    return root


def path_state(path):
    """lstat path: None when absent, else its stat result; other errors refuse.

    os.path.lexists() returns False on EACCES, which would report an
    unsearchable root or round as absent and silently leave it behind.
    """
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refusal(f"cannot inspect {path}: {exc}")


def is_present(path):
    """True unless the path is gone; any other error counts as present (fail closed)."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def marker_path(root):
    return os.path.join(root, SESSION_MARKER)


def read_session_marker(root):
    """Return the marker tag, or None when absent or empty.

    A regular-file check comes before any read: a directory marker would raise
    IsADirectoryError and a FIFO would block os.open without O_NONBLOCK.
    """
    path = marker_path(root)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refusal(f"cannot read session marker {path}: {exc}")
    try:
        try:
            st = os.fstat(fd)
        except OSError as exc:
            raise Refusal(f"cannot inspect session marker {path}: {exc}")
        if not stat.S_ISREG(st.st_mode):
            raise Refusal(f"session marker must be a regular file: {path}")
        try:
            data = os.read(fd, 4096)
        except OSError as exc:
            raise Refusal(f"cannot read session marker {path}: {exc}")
    finally:
        os.close(fd)
    text = data.decode("utf-8", "replace").strip()
    return text or None


def discard_marker(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def write_session_marker(root, session):
    """Create the marker and verify the write; never leave an empty marker behind.

    An empty marker is the artifact of a failed write, so it is removed and the
    create is retried once rather than locking the root out forever.
    """
    path = marker_path(root)
    payload = (session + "\n").encode("utf-8")
    for _ in range(2):
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            existing = read_session_marker(root)
            if existing is None:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    raise Refusal(f"cannot replace empty session marker {path}: {exc}")
                continue
            if existing != session:
                raise Refusal(
                    f"session marker {existing!r} does not match --session {session!r}: {root}"
                )
            return
        except OSError as exc:
            raise Refusal(f"cannot write session marker {path}: {exc}")
        try:
            written = os.write(fd, payload)
        except OSError as exc:
            os.close(fd)
            discard_marker(path)
            raise Refusal(f"cannot write session marker {path}: {exc}")
        os.close(fd)
        if written != len(payload):
            discard_marker(path)
            raise Refusal(f"short write to session marker {path}")
        return
    raise Refusal(f"cannot replace the empty session marker {path}")


def check_session(root, session, warnings, adopt):
    """Enforce the marker/tag identity; adopt writes a missing marker."""
    marker = read_session_marker(root)
    if marker is None:
        if adopt:
            write_session_marker(root, session)
        else:
            warnings.append(
                f"review-scratch: warning: root has no session marker; proceeding: {root}"
            )
        return
    if marker != session:
        raise Refusal(
            f"session marker {marker!r} does not match --session {session!r}: {root}"
        )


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
    if lane is None:
        return
    if lane == "tmp":
        raise Refusal("lane name 'tmp' is reserved")
    if not LANE_RE.fullmatch(lane):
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
            if not ROUND_RE.fullmatch(entry.name):
                continue
            if not entry.is_dir(follow_symlinks=False):
                warnings.append(
                    f"review-scratch: warning: skipped {entry.path}: not a directory"
                )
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


def clear_dir_fd(fd, display_path, failures, warnings):
    """Remove every entry of an open directory, never following a symlink.

    Explicit stack, not recursion: a deep round (the probe round held a
    1500-deep tree) must not hit Python's recursion limit and leave the tree
    undeleted. Each frame owns one open directory fd and its scandir iterator;
    a child frame is rmdir'd when its iterator is exhausted.
    """
    root_dev = os.fstat(fd).st_dev
    stack = [
        {
            "fd": fd,
            "path": display_path,
            "entries": os.scandir(fd),
            "parent_fd": None,
            "name": None,
            "failed_before": 0,
        }
    ]
    while stack:
        frame = stack[-1]
        try:
            entry = next(frame["entries"])
        except StopIteration:
            frame["entries"].close()
            stack.pop()
            if frame["parent_fd"] is not None:
                os.close(frame["fd"])
                if len(failures) == frame["failed_before"]:
                    try:
                        os.rmdir(frame["name"], dir_fd=frame["parent_fd"])
                    except OSError as exc:
                        failures.append((frame["path"], f"{type(exc).__name__}: {exc}"))
            continue
        except OSError as exc:
            failures.append((frame["path"], f"{type(exc).__name__}: {exc}"))
            frame["entries"].close()
            stack.pop()
            if frame["parent_fd"] is not None:
                os.close(frame["fd"])
            continue
        entry_path = os.path.join(frame["path"], entry.name)
        try:
            if entry.is_symlink():
                os.unlink(entry.name, dir_fd=frame["fd"])  # remove the link, never follow it
                continue
            try:
                child_fd = open_dir_at(frame["fd"], entry.name)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    # Swapped for a link or a file after the scan: unlink, never follow.
                    os.unlink(entry.name, dir_fd=frame["fd"])
                else:
                    failures.append((entry_path, f"{type(exc).__name__}: {exc}"))
                continue
            try:
                child_st = os.fstat(child_fd)
            except OSError as exc:
                os.close(child_fd)
                failures.append((entry_path, f"{type(exc).__name__}: {exc}"))
                continue
            if child_st.st_dev != root_dev:
                os.close(child_fd)
                message = f"review-scratch: warning: skipped {entry_path}: mount point"
                if message not in warnings:
                    warnings.append(message)
                continue
            try:
                os.fchmod(child_fd, 0o700)  # fchmod FIRST, so a read-only tree is deletable
                child_entries = os.scandir(child_fd)
            except OSError as exc:
                os.close(child_fd)
                failures.append((entry_path, f"{type(exc).__name__}: {exc}"))
                continue
            stack.append(
                {
                    "fd": child_fd,
                    "path": entry_path,
                    "entries": child_entries,
                    "parent_fd": frame["fd"],
                    "name": entry.name,
                    "failed_before": len(failures),
                }
            )
        except OSError as exc:
            failures.append((entry_path, f"{type(exc).__name__}: {exc}"))


def _remove_tree_once(path, failures, warnings):
    """Remove path relative to its parent's fd; never re-resolve a checked name."""
    parent = os.path.dirname(path)
    name = os.path.basename(path)
    parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = open_dir_at(parent_fd, name)
        try:
            os.fchmod(fd, 0o700)
            clear_dir_fd(fd, path, failures, warnings)
        finally:
            os.close(fd)
        os.rmdir(name, dir_fd=parent_fd)
    finally:
        os.close(parent_fd)


def safe_remove(path, warnings):
    """Remove path, retrying once; return [(leftover, error)] on failure.

    Never shutil.rmtree(ignore_errors=True): a silently undeleted tree would
    leave the caller reporting success while the disk stays full.
    """
    failures = []
    for _ in range(2):
        failures = []
        try:
            _remove_tree_once(path, failures, warnings)
        except OSError as exc:
            failures.append((path, f"{type(exc).__name__}: {exc}"))
        if not failures:
            return []
        if not is_present(path):
            return []
    return failures


def inspect_warning(path, exc, warnings):
    warnings.append(f"review-scratch: warning: cannot inspect {path}: {exc}")


def clear_tmp(round_path, failures, warnings):
    """Empty <round>/tmp without removing tmp itself.

    lstat, not islink/isdir: those return False on EACCES, which would skip a
    mode-000 retained round's tmp silently. An inspection failure warns and
    leaves the tree alone; only a delete failure reaches the exit-4 report.
    """
    tmp = os.path.join(round_path, "tmp")
    try:
        st = os.lstat(tmp)
    except FileNotFoundError:
        return
    except OSError as exc:
        inspect_warning(tmp, exc, warnings)
        return
    if stat.S_ISLNK(st.st_mode):
        warnings.append(f"review-scratch: warning: skipped {tmp}: symlink")
        return
    if not stat.S_ISDIR(st.st_mode):
        return
    try:
        round_fd = os.open(round_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    except OSError as exc:
        inspect_warning(round_path, exc, warnings)
        return
    try:
        try:
            tmp_fd = open_dir_at(round_fd, "tmp")
        except OSError as exc:
            inspect_warning(tmp, exc, warnings)
            return
        try:
            try:
                os.fchmod(tmp_fd, 0o700)
            except OSError as exc:
                inspect_warning(tmp, exc, warnings)
                return
            clear_dir_fd(tmp_fd, tmp, failures, warnings)
        except OSError as exc:
            inspect_warning(tmp, exc, warnings)
        finally:
            os.close(tmp_fd)
    finally:
        os.close(round_fd)


def clear_lane_tmps(round_path, failures, warnings):
    """Empty <round>/<lane>/tmp for every lane directory of a retained round.

    Lane temporary files are the warm reviewers' bulk, so a retained round must
    release them too. Only real, direct subdirectories are considered; the
    round's own tmp is handled by clear_tmp and is skipped here.
    """
    try:
        round_fd = os.open(round_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    except OSError as exc:
        inspect_warning(round_path, exc, warnings)
        return
    try:
        try:
            entries = os.scandir(round_fd)
        except OSError as exc:
            inspect_warning(round_path, exc, warnings)
            return
        with entries:
            for entry in entries:
                if entry.name == "tmp":
                    continue
                if not entry.is_dir(follow_symlinks=False):
                    continue
                lane_path = os.path.join(round_path, entry.name)
                try:
                    lane_fd = open_dir_at(round_fd, entry.name)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                        continue  # swapped for a link or a file after the scan
                    inspect_warning(lane_path, exc, warnings)
                    continue
                try:
                    try:
                        lane_tmp_st = os.stat(
                            "tmp", dir_fd=lane_fd, follow_symlinks=False
                        )
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        inspect_warning(os.path.join(lane_path, "tmp"), exc, warnings)
                        continue
                    if stat.S_ISLNK(lane_tmp_st.st_mode):
                        warnings.append(
                            f"review-scratch: warning: skipped "
                            f"{os.path.join(lane_path, 'tmp')}: symlink"
                        )
                        continue
                    if not stat.S_ISDIR(lane_tmp_st.st_mode):
                        continue
                    try:
                        lane_tmp_fd = open_dir_at(lane_fd, "tmp")
                    except OSError as exc:
                        inspect_warning(os.path.join(lane_path, "tmp"), exc, warnings)
                        continue
                    try:
                        try:
                            os.fchmod(lane_tmp_fd, 0o700)
                        except OSError as exc:
                            inspect_warning(
                                os.path.join(lane_path, "tmp"), exc, warnings
                            )
                            continue
                        clear_dir_fd(
                            lane_tmp_fd,
                            os.path.join(lane_path, "tmp"),
                            failures,
                            warnings,
                        )
                    finally:
                        os.close(lane_tmp_fd)
                finally:
                    os.close(lane_fd)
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
    root = validate_root(args.root, args.session)
    validate_label(args.label)
    round_dir = os.path.join(root, args.label)
    warnings = []
    failures = []
    root_state = path_state(root)
    if root_state is None:
        status = f"absent={round_dir}"
    else:
        if not stat.S_ISDIR(root_state.st_mode):
            raise Refusal(f"root exists and is not a directory: {root}")
        check_dir_safety(root, "root")
        check_session(root, args.session, warnings, adopt=False)
        round_state = path_state(round_dir)
        if round_state is None:
            status = f"absent={round_dir}"
        else:
            if not stat.S_ISDIR(round_state.st_mode):
                raise Refusal(f"round is not a plain directory inside the root: {round_dir}")
            root_real = os.path.realpath(root)
            if os.path.dirname(os.path.realpath(round_dir)) != root_real:
                raise Refusal(f"round is not a plain directory inside the root: {round_dir}")
            check_dir_safety(round_dir, "round")
            failures = safe_remove(round_dir, warnings)
            status = f"removed={round_dir}" if not failures else f"left={round_dir}"
    sys.stderr.write(f"review-scratch: end {args.label} {status}{format_failures(failures)}\n")
    for warning in warnings:
        sys.stderr.write(warning + "\n")
    return DELETE_FAILED if failures else OK


def cmd_prune(args):
    root = validate_root(args.root, args.session)
    validate_keep(args.keep)
    root_state = path_state(root)
    if root_state is None:
        sys.stderr.write(f"review-scratch: prune keep={args.keep} kept=- pruned=-\n")
        return OK
    if not stat.S_ISDIR(root_state.st_mode):
        raise Refusal(f"root exists and is not a directory: {root}")
    check_dir_safety(root, "root")
    warnings = []
    check_session(root, args.session, warnings, adopt=False)
    try:
        candidates, scan_warnings = scan_rounds(root, os.path.realpath(root))
    except OSError as exc:
        raise Refusal(f"cannot read root {root}: {exc}")
    warnings.extend(scan_warnings)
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
        removed = safe_remove(path, warnings)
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
    root = validate_root(args.root, args.session)
    validate_label(args.label)
    validate_lane(args.lane)
    validate_keep(args.keep)

    root_state = path_state(root)
    if root_state is not None:
        if not stat.S_ISDIR(root_state.st_mode):
            raise Refusal(f"root exists and is not a directory: {root}")
        check_dir_safety(root, "root")
    try:
        ensure_private_dir(root)
    except OSError as exc:
        raise UsageError(f"cannot create root {root}: {exc}")
    warnings = []
    check_session(root, args.session, warnings, adopt=True)
    root_real = os.path.realpath(root)
    try:
        candidates, scan_warnings = scan_rounds(root, root_real)
    except OSError as exc:
        raise Refusal(f"cannot read root {root}: {exc}")
    warnings.extend(scan_warnings)

    round_dir = os.path.join(root, args.label)
    tmp_dir = os.path.join(round_dir, "tmp")
    lane_dir = os.path.join(round_dir, args.lane) if args.lane is not None else None
    lane_tmp = os.path.join(lane_dir, "tmp") if lane_dir is not None else None

    target_state = path_state(round_dir)
    if target_state is not None:
        if not stat.S_ISDIR(target_state.st_mode) or not in_root(round_dir, root_real):
            raise Refusal(f"target round is not a plain directory inside the root: {round_dir}")
        check_dir_safety(round_dir, "round")

    # Refuse any non-directory tmp or lane BEFORE any pruning or clearing: a
    # refused begin must destroy nothing, and a plain file named tmp under the
    # target round is as unusable as a symlink.
    for checked in (tmp_dir, lane_dir, lane_tmp):
        if checked is None:
            continue
        checked_state = path_state(checked)
        if checked_state is not None and not stat.S_ISDIR(checked_state.st_mode):
            raise Refusal(f"scratch path must be a directory: {checked}")

    pruned = []
    failures = []
    others = [item for item in candidates if item[0] != round_dir]
    # Unsafe candidates are skipped and reported; excluding them from the slot
    # accounting keeps a tampered round from displacing a safe one.
    safe_others = []
    for item in others:
        if dir_is_safe(item[0]):
            safe_others.append(item)
        else:
            report_unsafe(item[0], warnings)
    survivor_count = max(args.keep - 1, 0)
    survivors = safe_others[:survivor_count]
    doomed = safe_others[survivor_count:]
    for path, _, _ in doomed:
        removed = safe_remove(path, warnings)
        if removed:
            failures.extend(removed)
        else:
            pruned.append(path)
    for path, _, _ in survivors:
        clear_tmp(path, failures, warnings)
        clear_lane_tmps(path, failures, warnings)

    extra_prunable = list(survivors)
    try:
        free = measure_free(root)
    except OSError as exc:
        sys.stderr.write(
            f"review-scratch: refused: cannot measure free space at {root} "
            f"(exit 3: free space unmeasurable, fail closed): {exc}\n"
        )
        return BELOW_THRESHOLD
    if free < threshold_gb * GIB:
        for path, _, _ in extra_prunable:
            removed = safe_remove(path, warnings)
            if removed:
                failures.extend(removed)
            else:
                pruned.append(path)
        try:
            free = measure_free(root)
        except OSError as exc:
            sys.stderr.write(
                f"review-scratch: refused: cannot measure free space at {root} "
                f"(exit 3: free space unmeasurable, fail closed): {exc}\n"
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

    try:
        ensure_private_dir(round_dir)
        ensure_private_dir(tmp_dir)
        if lane_dir is not None:
            ensure_private_dir(lane_dir)
            ensure_private_dir(lane_tmp)
    except OSError as exc:
        raise UsageError(f"cannot create round directory {round_dir}: {exc}")

    tmpdir_len = len(os.fsencode(tmp_dir))
    lane_tmp_len = len(os.fsencode(lane_tmp)) if lane_tmp is not None else None
    present_rounds = {path for path, _, _ in candidates if is_present(path)}
    present_rounds.add(round_dir)
    payload = {
        "root": root,
        "round_dir": round_dir,
        "scratch_dir": round_dir,
        "tmp": tmp_dir,
        "tmpdir_len": tmpdir_len,
        "pruned": pruned,
    }
    if lane_dir is not None:
        payload["lane"] = lane_dir
        payload["lane_tmp"] = lane_tmp
        payload["lane_tmp_len"] = lane_tmp_len
    print(json.dumps(payload))
    lane_report = args.lane if args.lane is not None else "none"
    sys.stderr.write(
        f"review-scratch: begin {args.label} lane={lane_report} root={root} "
        f"kept={len(present_rounds)} pruned={len(pruned)} free={free / GIB:.1f}GiB "
        f"tmpdir_len={tmpdir_len}{format_failures(failures)}\n"
    )
    warn_len = max(tmpdir_len, lane_tmp_len) if lane_tmp_len is not None else tmpdir_len
    if warn_len > TMPDIR_WARN_BYTES:
        sys.stderr.write(
            f"review-scratch: warning: TMPDIR path is {warn_len} bytes; the AF_UNIX "
            f"sun_path budget is 104 bytes on macOS and 108 on Linux.\n"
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
