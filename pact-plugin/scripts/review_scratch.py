#!/usr/bin/env python3
"""Lead-owned lifecycle for review-round scratch directories.

Invoked from command prose, never by a reviewer:

  begin  --root R --session TAG --label rNN [--lane LANE] [--keep 2] [--min-free-gb 15]
         [--orphan-hours 96]
  end    --root R --session TAG --label rNN
  prune  --root R --session TAG --keep N
  sweep  --session TAG --parent DIR [--orphan-hours 96] [--dry-run]

Behaviour, safety rules, exit codes and output are in the help: run
review_scratch.py --help for the rules all subcommands share, and
review_scratch.py SUBCOMMAND --help for each one.
"""

import argparse
import contextlib
import errno
import fcntl
import json
import math
import os
import re
import resource
import shlex
import shutil
import stat
import sys
import time
import unicodedata

OK = 0
USAGE = 1
REFUSED = 2
BELOW_THRESHOLD = 3
DELETE_FAILED = 4
INTERNAL_ERROR = 5

ROOT_PREFIX = "pact-review-"
SESSION_MARKER = ".pact-review-session"
LANE_MARKER_PREFIX = ".pact-review-lane-"
BEGIN_RECORD = ".pact-review-begun"  # in a round; its mtime is the round's last begin, see _round_rank
ROUND_RE = re.compile(r"r[0-9]+")
LANE_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
SESSION_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# A lane names both its directory and its marker file; the 255-byte NAME_MAX
# component budget is shared with the marker prefix.
LANE_MAX_BYTES = 255 - len(LANE_MARKER_PREFIX)
# A label names a round directory, so it takes the whole 255-byte component
# budget; refuse over-long digits here instead of relying on lstat ENAMETOOLONG.
LABEL_MAX_BYTES = 255
GIB = 1024 ** 3
DEFAULT_MIN_FREE_GB = 15.0
TMPDIR_WARN_BYTES = 100
DEFAULT_ORPHAN_HOURS = 96.0
FUTURE_SLACK_SECONDS = 3600  # an entry dated further ahead than this is never fresh, but keeps its root
SWEEPING_PREFIX = ".pact-review-sweeping-"
SWEEP_TAG_RE = re.compile(r"[0-9a-f]{8}")
SWEEP_ROOT_RE = re.compile(r"pact-review-([0-9a-f]{8})")
UNSWEPT_NAME_REASON = "name is not a session tag"
UNJUDGED_PREFIX = "review-scratch: warning: sweep kept "
UNJUDGED_MARK = " without judging it: "
REFRESH_COMMAND = "prune --keep 99"  # what to run at once on a root renamed back by hand
JUDGED_AGAIN_TAIL = "a later sweep judges it again"  # ends every keep a later sweep re-judges
# This and ASIDE_AGAIN_TAIL end a stale root that a delete stopped by a passing error left, when
# the next sweep may not delete it; not JUDGED_AGAIN_TAIL, so exit 3 names no command for it.
IDLE_AGAIN_TAIL = (
    "a later sweep judges it again once nothing in it has changed for the orphan age, counting "
    "anything this delete removed"
)
ENTRY_LIMIT_TAIL = "run the sweep command, which has no entry limit, to judge it"
STALE_RETRY_TAIL = "; the next sweep retries it"  # ends every stale root a failed move kept
STALE_MARK = " although it is stale: "  # follows the path on a judged-stale kept root's line
UNDELETABLE_TAIL = " by hand once its session is dead"  # ends every stale root no later sweep deletes
WARNING_PREFIX = "review-scratch: warning: "
# A root left aside because its name was taken: '; left as "ASIDE" because "NAME" exists'.
LEFT_ASIDE_MARK, LEFT_ASIDE_JOIN, LEFT_ASIDE_TAIL = "; left as ", " because ", " exists"
# Errors a later sweep would likely not hit again: a keep for one is not lasting.
NO_SPACE_ERRNOS = frozenset({errno.ENOSPC, errno.EDQUOT})  # a full disk or quota
TRANSIENT_ERRNOS = NO_SPACE_ERRNOS | {errno.EMFILE, errno.ENFILE, errno.ENOMEM, errno.EINTR, errno.EAGAIN}
# An entry removed or replaced while the walk reaches it (a live session at work), so
# a walk stopped by one is judged again, like a transient errno.
WALK_RACE_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ESTALE})
WALK_RACE_NAMES = ", ".join(errno.errorcode[code] for code in sorted(WALK_RACE_ERRNOS))  # for the help
# Ends an unrecorded keep for any other errno; not JUDGED_AGAIN_TAIL, so exit 3 counts it as lasting.
PERSISTENT_ERROR_TAIL = (
    "not recorded, so a later sweep tries it again; if the error persists, remove it by hand once "
    "its session is dead"
)
# What the next sweep does with a root whose record an error kept; both end in
# JUDGED_AGAIN_TAIL, so begin's exit 3 counts them as passing.
BUDGET_RECORD_ADVICE = (
    "its walk overran an earlier begin's time budget, so the sweep command (which has no time "
    f"budget) judges it, or {JUDGED_AGAIN_TAIL}"
)
LIVE_RECORD_ADVICE = (
    "it was found live, so round-start begins skip it while that record holds; the sweep command "
    f"judges it, or {JUDGED_AGAIN_TAIL}"
)
# A mismatch record on an error line: the marker was not read now, so no session is named.
MISMATCH_RECORD_ADVICE = (
    "its marker named another session when recorded; remove it by hand once the session its marker "
    "names is dead"
)
UNTAGGED_MARKER_TAIL = (
    "its marker was not a session tag when recorded; remove it by hand once no session is using it"
)
NO_MARKER_REASON = "no-marker"  # no marker and no rNN directory: maybe not the helper's
NEW_ROOT_SECONDS = 3600  # a no-marker root changed within this may be one a begin is still making
NEW_ROOT_REASON = f"{NO_MARKER_REASON}, changed within the last {NEW_ROOT_SECONDS / 3600:g} h"
REFILLED_REASON = f"{NO_MARKER_REASON}: not empty"  # an empty no-marker root something was put into
EMPTY_YOUNG_TAIL = f"it is empty, so once it is unchanged for the orphan age {JUDGED_AGAIN_TAIL}"
EMPTY_FUTURE_TAIL = "it is empty, so a later sweep removes it once those dates plus the orphan age pass"
# The same records on an error line: the root was not read now, so it may hold something since.
EMPTY_YOUNG_RECORD_ADVICE = (
    f"it was empty when recorded, so once it is unchanged for the orphan age {JUDGED_AGAIN_TAIL}"
)
EMPTY_FUTURE_RECORD_ADVICE = (
    "it was empty when recorded; if it still is, a later sweep removes it once those dates plus the orphan age pass"
)
MARKER_MISMATCH_REASON = "marker mismatch"  # the marker names another session
PROC_FD_DIR = "/proc/self/fd"  # Linux: chmod an O_PATH descriptor through its entry here
MARKER_QUOTE_MAX = 32  # characters of a mismatched marker that its kept line quotes
MARKER_REFUSED_PREFIX = "marker: "  # the marker is not a regular file of yours
NO_EVIDENCE_REASON = "no-evidence"  # no counted file at all: no age to judge
FUTURE_DETAIL = "contents dated in the future"  # a root kept for holding an entry dated over 1 h ahead
NO_MARKER_FUTURE_REASON = f"{NO_MARKER_REASON}: {FUTURE_DETAIL}"  # a no-marker root changed over 1 h ahead
CANNOT_DELETE_REASON = "cannot delete"  # a stale aside whose delete failed
MOUNT_ROOT_REASON = "mount point"  # a root or aside on another mount than the parent (Linux mount ids)
# The PID only names the sweeper for a reader; whether one still runs is read from
# the aside's times (_leftover_active). The random suffix keeps two sweepers from
# ever targeting one name.
SWEEP_LEFTOVER_RE = re.compile(r"\.pact-review-sweeping-([0-9a-f]{8})-([0-9]{1,10})-([0-9a-f]{8})")
MIN_ORPHAN_HOURS = 24.0  # a nonzero orphan age below this is a usage error
LEFTOVER_ACTIVE_SECONDS = 3600  # a live sweeper's leftover changed within this
ASIDE_AGAIN_TAIL = f"a sweep run {LEFTOVER_ACTIVE_SECONDS / 3600:g} h or more later judges it again"
STAMP_EVERY_SECONDS = LEFTOVER_ACTIVE_SECONDS / 4  # a re-check walk re-stamps its aside this often
WALK_LIMIT = 1000000  # entries a liveness walk visits before it keeps the root
# Entries a walk that goes on past its first fresh entry to date a found-live record
# visits after that entry; it bounds what each sweep command spends on a huge live root.
WALK_ON_LIMIT = 100000
WALK_DEPTH_LIMIT = 128  # directories a liveness walk holds open below the root (one descriptor each)
TOUCH_EVERY_ENTRIES = 1000  # a deleting sweeper offers to re-stamp its aside this often
CLOCK_EVERY_ENTRIES = 256  # a walk checks its time budget and offers to re-stamp this often
GUARD_EVERY_UNLINKS = 64  # a deleting sweeper re-checks its aside before its first unlink below the top, then after every 64
SWEEP_CACHE = ".pact-review-sweep-cache"  # in the sweeper's own root; never a round
SWEEP_CACHE_MAX_BYTES = 1 << 20
ROOT_LOCK_SECONDS = 90  # how long begin, prune and end wait for another of them to leave the root
ROOT_LOCK_RETRY_SECONDS = 0.1
ROOT_LOCK_OPENS = 5  # a root removed or moved while one waits for it is opened again this often
SWEEP_BUDGET_SECONDS = 20  # a round-start begin's sweep stops starting work after this
REST_WALK_SECONDS = 3  # at least this long to judge what a stopped delete left, past the budget too
ENTRY_LIMIT_REASON = "entry-limit"  # a round-start walk past WALK_LIMIT entries
BUDGET_REASON = "budget"  # a cache record a round-start begin skips; the sweep command walks it
# A root the sweep command found live past WALK_LIMIT entries, after a budget
# record, or after an earlier live record (re-dated): a round-start begin skips
# it silently while the record holds.
LIVE_REASON = "found live by the sweep command"
OVERRUN_SKIP = "walk overran an earlier begin's time budget (cached)"
# Sweep-cache records by reason. "Stamps" are dev, ino, mtime_ns and ctime_ns; an age
# is the orphan age. _read_sweep_cache validates every record on read, and
# _write_sweep_cache drops the oldest "when" first when the file would be too large.
# A record's identity rule and window are applied only by _sweep_cache_hit; a read of a
# record that does not go through it uses the record's name and reason alone.
# Besides the readers below, keep_record reads every kind (after an error before the
# walk, or for an aside a sweeper may still be working in) and _vouch the cannot-delete
# ones (after a lasting error reading the marker).
#
# reason                 identity                window          read by
# budget                 all four stamps         one age         sweep_parent (visit last),
#                                                                _budget_order (begin skips),
#                                                                _first_walk (walk on)
# found live             dev+ino only            one age         _found_live_record (begin
#                                                                skips), _first_walk (walk on,
#                                                                re-dated), _held_record
# cannot delete, with    dev+ino, then the       one age under   _cached_record (dev+ino
#   a stuck entry        entry's dev+ino+ctime   the aside's own lookup; from another name
#                        (_stuck_entry_matches)  name; two under it marks it from_root),
#                                                a root's name   _precheck, _cached_keep,
#                                                or from_root    _held_record, _first_walk
# cannot delete, no      all four stamps         as above        as above
#   stuck entry
# held (cannot delete    as its own kind above   two ages        _read_sweep_cache (kept only
#   inside found live)                                           inside found live),
#                                                                _cached_record (marks it
#                                                                from_root), _held_record
# from_root (flag on a   as its cannot-delete    two ages        _record_window, _held_record;
#   cannot-delete record kind                                    _record_fresh drops it when
#   under an aside name)                                         the aside goes back to root
# marker keeps           all four stamps         one age         recorded (from kept_unvouched
#   (no-marker, no-marker                                        and _vouch); _cached_keep
#   dated ahead, marker                                          skips them all, so a fixed
#   mismatch, unusable)                                          marker is judged, not kept
# unsafe keeps (group/   all four stamps         one age         kept_unsafe
#   other-writable,
#   group/other-
#   accessible, other
#   device, mount point)
# walk keeps (entry-     all four stamps         one age         _cached_keep (the sweep
#   limit, walk-limit,                                           command judges entry-limit
#   cannot judge,                                                again; an unreadable-
#   no-evidence)                                                 directory keep lapses once
#                                                                that directory's dev, ino
#                                                                or ctime changes)


def _now():
    """Every sweep and heartbeat time read goes through here, so tests can patch it."""
    return time.time()


def _monotonic():
    """The clock for begin's sweep time budget and the wait for the root's lock,
    separate from _now so tests can patch each."""
    return time.monotonic()


class Refusal(Exception):
    """A safety check failed; exit 2. errno is that of the call that failed, where
    _judged_again goes by it (read_session_marker_at), else None."""

    def __init__(self, message, errno=None):
        super().__init__(message)
        self.errno = errno


class LaneRefusal(Refusal):
    """A begin refused for a path in the round (a lane, its marker or a tmp), not for the
    round itself; the refusal names only that path."""


class SweepParentRefusal(Refusal):
    """The sweep's parent could not be opened, was unsafe or could not be read; exit 2."""


class UsageError(Exception):
    """A flag or environment value is invalid; exit 1."""


def _no_space(exc):
    """Whether a full disk or quota is behind exc, as itself or as what it was raised from."""
    while exc is not None:
        if isinstance(exc, OSError) and exc.errno in NO_SPACE_ERRNOS:
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def _examples():
    """Paste-executable examples, one per subcommand (the whole CLI in --help),
    split with shell line continuations so each line fits 79 columns but the
    script's own path, whose length the install location sets."""
    script = os.path.abspath(__file__)
    root = '"${TMPDIR:-/tmp}/pact-review-3f2a9c1e"'
    head = f'python3 \\\n    "{script}" \\\n    '
    return {
        "begin": f"{head}begin --root {root} \\\n    --session 3f2a9c1e --label r01",
        "end": f"{head}end --root {root} \\\n    --session 3f2a9c1e --label r01",
        "prune": f"{head}prune --root {root} \\\n    --session 3f2a9c1e --keep 1",
        "sweep": f'{head}sweep --session 3f2a9c1e --parent "${{TMPDIR:-/tmp}}"',
    }


EXAMPLES = _examples()


class _Parser(argparse.ArgumentParser):
    """Keep argparse's exit code out of the safety-refusal band.

    argparse exits 2 on a usage error by default, which would read as a
    safety refusal; exit 1 instead. A usage error also appends the offending
    subcommand's own example, so the caller can paste a correct invocation.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Every value flag refuses a repeat; argparse would keep the last value.
        self.register("action", None, _StoreOnce)
        self.register("action", "store", _StoreOnce)

    def parse_known_args(self, *args, **kwargs):
        """As argparse's, without _StoreOnce's bookkeeping in the namespace returned."""
        parsed, extras = super().parse_known_args(*args, **kwargs)
        if hasattr(parsed, "_given_flags"):
            delattr(parsed, "_given_flags")
        return parsed, extras

    def error(self, message):
        sys.stderr.write(f"review-scratch: error: {message}\n")
        example = EXAMPLES.get(self.prog.rsplit(" ", 1)[-1])
        if example is not None:
            sys.stderr.write(f"\nExample:\n  {example}\n")
        sys.exit(USAGE)


class _StoreOnce(argparse.Action):
    """Store a flag's value, refusing the flag given twice (argparse keeps the last).

    The dests stored so far in this parse are kept on the namespace, so a flag
    with a default still takes its one occurrence.
    """

    def __call__(self, parser, namespace, values, option_string=None):
        given = getattr(namespace, "_given_flags", None)
        if given is None:
            given = set()
            setattr(namespace, "_given_flags", given)
        if self.dest in given:
            parser.error(f"argument {option_string}: given more than once")
        given.add(self.dest)
        setattr(namespace, self.dest, values)


HELP_MAIN = f"""\
Lead-owned lifecycle for review-round scratch directories. Each subcommand's
--help states its own rules; these hold for all of them.

Roots. A root is named pact-review-TAG for --session TAG; its
.pact-review-session marker records TAG, and a marker naming another tag is
refused. begin, end and prune refresh the marker's times (the heartbeat); end
and prune warn and recreate a missing or blank marker (prune --keep 0 does not
warn of one it then removes), and a read-only marker you own is still
refreshed. A heartbeat that fails only warns, and a root whose heartbeat keeps
failing can be swept by another session as idle.

Deletion. Every deletion stays inside realpath(root) and goes through pinned
descriptors: symlinks are unlinked, never followed; a symlinked root is
refused; the permission repair of a directory that cannot be opened never
follows a link another user could swap in at its name: on a system with neither
/proc/self/fd nor a no-follow chmod it is skipped, the directory kept and
reported, when another user owns or can write the parent, and otherwise a plain
chmod runs, which only your own processes could redirect; a child on another
device, or on another mount where /proc/self/fdinfo gives its mount id (Linux),
is skipped and reported, so a same-device bind mount is detected only there. A
deletion target that is itself on another device than its parent, or there on
another mount, fails with 'mount point' and is kept untouched. A mount id that
cannot be read there for any reason but a missing /proc/self/fdinfo or a
malformed file (running out of descriptors, say) is an error for that
directory, which is kept and reported with it, never taken for the same mount.
Inside a private root (no group/other bits) only a child's owner is checked.
begin makes its root private once the round --label names, if there, and the
lane have passed its checks, so a round it skips for its mode is an ordinary
round to every later command; a begin one of those checks refuses leaves the
root's group and other permissions as they were.
Every removal walk holds one descriptor per directory level of the tree, and
prune and begin also hold one for each round they are about to remove, at most
half the soft RLIMIT_NOFILE, from before the first removal until the round is
gone or, for prune, the command ends (begin closes them after each removal
pass; without O_PATH, until that round's own removal opens it, or until then
when that open finds another directory); of a tree deeper than the descriptors
left allow, only a part is deleted and the rest is reported as a leftover (exit
4); remove it by hand once its session is dead (a round, once its review is
over). A name that holds a different directory when the delete reopens it after
finding it not empty, or when a second try reopens it by name (a round that
end, prune or begin removes, and in a kept round that begin clears, the round,
its tmp, a lane or a lane's tmp), fails with 'changed before removal' and is
kept with its contents, and with its mode unless, on a system without
/proc/self/fd, it was swapped in during the permission repair of a directory
that could not be opened; no later try or pass of the same command deletes it.
A round prune or begin listed is taken by a second try, or by prune's later
pass, only as the failed try left it: one whose entries changed since (its
ctime differs) is kept, with 'changed before removal' at a second try and at
that later pass with 'prune kept PATH: it changed after prune listed the root',
or, once the failed try had started to delete it, with its failures in failed=
(exit 4) and 'round PATH is partly deleted and changed after COMMAND failed to
remove it; the next prune or begin removes what is left of it, with anything
put in it since' as the warning.
Below those names a second try lists each directory afresh, so a directory
swapped in there between tries is deleted with the rest. Every directory a
delete has emptied is checked, while still open, to be the one its name holds
just before it is removed, so an empty directory renamed into that name
meanwhile fails with 'changed before removal' and is kept; a rename between
that check and the removal is not covered. Any second try takes a directory by
name only as the failed try left it (same ctime), so a directory made at that
name since, even one that reused its inode, is kept. A round made readable to
hold it open and then kept before its removal starts gets its mode back; one
kept after a failed try keeps the sticky bit and any owner permission that try
added.

Newest rounds. How new a round is, for the --keep of prune and begin, is when
it was last begun, never when something in it changed. As its last step each
begin, with or without --lane, puts a new .pact-review-begun file in its round,
dated now or one second after the newest other round, whichever is later: a
begin that adds a lane to an older round makes that round the newest, and a
clock set back never makes an older round win. Of two rounds with the same date
the higher number is newer. A round without that file, one an older version
made or one whose first begin was stopped before that step, ranks behind every
round with one, and among those the higher number is newer. Anything but a
plain file at that name counts as no file. One that cannot be read counts as
dated by the round directory's own modification time. A round begun again after
prune or begin listed it is kept as one changed since. After a clock was set
back by more than {FUTURE_SLACK_SECONDS / 3600:g} h, a file dated ahead keeps the root from a sweep until the
clock has caught up.

One at a time. begin, prune and end lock the root while they work, so that one
of them at a time works in it: another waits up to {ROOT_LOCK_SECONDS:g} s, then is refused (exit
2, 'another review-scratch command is working in root'), having removed and
made no round; re-run it once the other has ended. A killed command leaves no
lock; a suspended one keeps it. When the root was removed or moved while a
command waited, the command opens what is then at the path, up to {ROOT_LOCK_OPENS} times, or
finds the root absent. A sweep neither takes the lock nor waits for it. Where
the lock cannot be taken (some network filesystems have none), a command goes
on without it. There, or beside a command of an older version, commands can
overlap: a third command, or one killed at the wrong moment, can then delete a
round that was just begun again.

Unfinished deletes. Just before a delete by end, prune, begin or a sweep
removes the first thing from a round, it sets the sticky bit on the round's
directory; when it cannot, it removes nothing from that round and reports it. A
sticky bit you set on a round or copy onto one counts the same. A round with
that bit set is never one prune or begin keeps, whatever its times and --keep:
the next prune or begin removes what a killed delete left of it, and so does an
end of that round. One that still cannot be fully removed (a mount in it, say)
is tried again, and named in failed= (exit 4), by each of them. Where commands
can overlap, or beside a sweep, two commands can delete one round at once: what
the other removes first is no failure, and failed= can name only what is still
there. A command killed right after it set the bit, before its first removal,
leaves a whole round with the bit set, and the next prune or begin deletes it
all the same: such a round in an aside that begin renames back to the root's
name is not kept. On a filesystem that drops the sticky bit this does not hold:
what a killed delete left there can rank as the newest round. Nor does it hold
for a round that another command of the session had begun to delete under a
sweep's bit, when that sweep could remove nothing from the round and took its
bit back, and that command was then killed. Nor does it hold when a delete of a
round that lacks an owner permission, or a begin that opens a round whose mode
is not 0700 (one with a group or other permission, say), sets the round's mode
just as another command sets the bit: that write can take the bit off. A sweep
that can remove nothing from a round takes its bit off again, unless that fails
or an entry of the round vanished before the sweep removed anything: its
session may have removed that entry, or another delete. The bit then stays, and
a warning 'sweep removed nothing from round PATH but left it marked as being
deleted' names the round, which may be whole. The session's next begin or prune
removes it, so first copy what is still needed out of it to a place outside any
review root. A begin that takes the root back during the sweep can remove such
a round before the warning. A begin, or a prune with --keep above 0, that
removed a round whose bit was set when it listed the root says so: 'COMMAND
removed PATH: it was marked as being deleted (its sticky bit was set), so
--keep did not count it', except that a begin --lane says it of the round it
makes again in its 'recreated it empty' warning.

Exit codes. Exit 0 means ok. Exit 1 means a usage error (a malformed --session,
--label or --lane, a value flag given more than once, a relative --root or
--parent or one with a '..' component, an invalid flag, an invalid
PACT_REVIEW_MIN_FREE_GB for begin, with or without --lane, when --min-free-gb
is not given, or an invalid PACT_REVIEW_ORPHAN_HOURS for sweep when
--orphan-hours is not given), a root, round or lane begin cannot create
(including a root it cannot open, such as an unreadable one; a root it opens
but cannot list is exit 2, 'cannot read root', which begin, adding the owner
permissions the root lacks once it has locked it (and making it 0o700 once it
has accepted the --label round), reaches only through a race or a denial
outside ordinary permissions, such as a security module like SELinux or a FUSE
or network filesystem refusing the listing). A round-start begin with an
invalid PACT_REVIEW_ORPHAN_HOURS skips its sweep with a warning and keeps its
own exit; begin --lane, end and prune never read PACT_REVIEW_ORPHAN_HOURS, and
end, prune and sweep never read PACT_REVIEW_MIN_FREE_GB. Exit 2 means a safety
refusal, including a root of /, a wrong root name, the home directory, a
symlinked, non-directory or unsafe root, an unreadable root for end and prune,
a marker naming another session, and, for the sweep command, a missing,
unopenable or unsafe sweep parent (not checked when the sweep is disabled).
Exit 3 means free space below the threshold, unmeasurable or, when it stops
begin from making its root, marker or round, used up (begin, fail closed). Exit
4 means a deletion failed (most are retried once first). Exit 5 means the
command stopped on an unexpected error, shown as one last line,
'review-scratch: error: COMMAND stopped on an unexpected error: "TYPE:
MESSAGE"'; before it, each command prints its warnings, and begin and prune add
'COMMAND stopped before it finished: pruned=LABELS', with failed= for each
leftover and, for begin, made= for each round, tmp, lane or lane tmp it made,
while a directory is at that name (a root it made stays, as on any refusal),
naming what was done before the stop, and end, once it has started to delete
its round, adds 'end stopped before it finished: ' with removed= or left= and
failed= for each leftover; a warning names where the root now is when it was
moved since the command opened it (prune --keep 0 says only that it moved); a
re-run completes the rest. Reports and warnings go to stderr. The status lines
of begin and end JSON-quote their paths, and kept= names only rounds still
there.
"""

HELP_BEGIN = f"""\
Create round --label (and, with --lane, that lane) under --root, remove the
oldest rounds beyond --keep, and check free space against --min-free-gb (or
PACT_REVIEW_MIN_FREE_GB; default {DEFAULT_MIN_FREE_GB:g}).

Missing parent components of the root are created 0o700, and an unmarked root
is adopted. A later begin clears only registered lanes' tmp, never a reviewer's
clone that happens to contain a tmp/ directory. A begin --lane whose lane
directory exists without its marker refuses with exit 2 ('lane directory exists
without its marker'), writing no marker and clearing nothing in that lane,
unless the directory is empty or holds only an empty tmp, as a lane begin
stopped before its marker write leaves it: that one is registered, with a
warning once its marker is written, unless begin then fails and removes that
marker. Such a lane found before the prune stops begin before it; one made or
filled after that check is refused once begin has pruned, and the refusal names
the rounds pruned= already. A lane that gains anything but an empty tmp just
before its marker is written is refused the same way ('changed before begin
registered it'): begin removes the marker it wrote, never another begin's,
removes the lane only if it made it and it is empty, and otherwise leaves it in
place. A begin killed between writing that marker and this check leaves the
marker, and a later begin that keeps the round then clears that lane's tmp,
with what was put there. A kept round's tmp or a registered lane's tmp on
another device than the root, or on Linux on another mount (a mount at the
round, the lane or that tmp), is not cleared: it is listed in failed= as 'mount
point' (exit 4), with nothing in it touched. One whose mount id cannot be read
is not cleared either: begin warns ('cannot inspect PATH') and keeps its exit.

If another session's sweep moved or removed the root after begin saw it or
renamed it back and before begin opened it, or another directory took its name,
begin refuses (exit 2, 'root moved while begin was opening or reading it ...
re-run begin'), as it does when its marker check or round scan refuses and the
root has moved, and creates no round and no new root. It checks this again
after refreshing the root's marker and before pruning or clearing any round,
before pruning extra rounds for free space and just before creating the round
(after the sweep, when begin runs one), and refuses the same way, with 'root
moved before begin could create the round ... re-run begin'. It checks twice
more, after making the round's directories (before writing a lane's marker) and
after its last step (see below); a root moved by then is refused with 'cannot
create scratch directory ROUND: root moved while begin was creating the round
... re-run begin', after removing what this begin made. A begin that finds no
root while the parent holds an aside of this session's tag that changed within
the last {LEFTOVER_ACTIVE_SECONDS / 3600:g} h and is dated at most {FUTURE_SLACK_SECONDS / 3600:g} h ahead refuses too, with 'root moved
aside by a sweep', naming the aside, and creates nothing, unless the aside's
own marker names another session. Re-run begin once that path is gone or has
been unchanged for {LEFTOVER_ACTIVE_SECONDS / 3600:g} h. A later begin, prune or sweep can delete any round in
an aside, renamed back or not, so once no sweep is running, first copy every
round still needed out of every aside of this session to a place outside any
review root. Run no sweep before that copy, even if another line says to. Then
renaming the aside back to the root's name, unless its marker cannot be read or
is not a session tag, and at once running {REFRESH_COMMAND} on
it lets begin go on without that wait, but only puts off its deletion by
another session's sweep. The refusal says 'begin will not rename it back' when
the aside's marker cannot be read or is not a session tag, another aside was
used more recently, or its marker is missing, empty or dated ahead while begin
prefers another, and names the one begin renames back instead, if any. An
aside changed longer ago or dated further ahead, one not yours, with any group
or other permission or on another device, or a parent begin cannot list or an
aside it cannot inspect does not stop it, except for a passing error (such as
running out of descriptors): begin then refuses (exit 2, or 3 for a full disk
or quota, 'cannot look for, or rename back, an earlier root of this session'),
so re-run it. A begin that
finds no root and no such recent aside first renames the most recently used
aside with no group or other permission whose own marker names this session or
that has no marker (the one whose marker it refreshed last, which no sweep
changes; one with a marker dated over
{FUTURE_SLACK_SECONDS / 3600:g} h ahead counts as used before all of those, and one with no marker as used
least recently) back to the root's name ('begin renamed ASIDE ... back to
ROOT') and then, --lane or not, prunes it as any other root. It makes a new
root only when there is none or the rename fails for a lasting error. A begin's
sweep leaves every aside of this session's tag in place: without a line, or,
when its permissions, device, mount or marker keep a sweep from judging it,
with 'sweep kept ASIDE without judging it: ...' each time. The sweep command or
another session's sweep can delete one it judges idle. When another aside of
this session's tag remains, unless its own marker names another session (looked
for as begin ends), every begin whose arguments and --root are accepted warns,
unless nothing is at the root's name by then and its sweep reported nothing,
'root moved aside by a sweep ... holds a different root' (or 'is absent'),
naming every such aside that is yours and on the parent's device, with the
reason when it has a group or other permission or when its marker cannot be
read or is not a session tag; when that look fails,
it warns 'could not look for other roots of this session: ERROR', since an
aside may be there unnamed. An aside may hold later rounds than the root: once
no sweep is running, copy what is needed out of them, to a place outside any
review root, run no sweep before that copy, even if another line says to, and
never rename one over the root. A root that begin makes and that vanishes
before begin opens it is a creation failure (exit 1, 'cannot create root'). One
that vanishes between that open and its lock is made again, and refused like a
moved root (exit 2) once that has happened {ROOT_LOCK_OPENS} times; one that vanishes later,
before begin's last check of it, stops begin with exit 1, 2 or, when free space
is short, 3. A root that begin renamed back and that is gone or replaced before
begin locks it is refused like a moved root at once.

When a delete of the round --label names was started and not finished (see
Unfinished deletes in review-scratch --help), begin removes what is left of it
together with the rounds it prunes, once its first checks (its arguments, the
root and the root's marker) have passed, lists it in pruned= and makes the
round afresh. A later refusal can still follow the removal (such as exit 3 for
free space, or a root that has moved by then): the remains are gone, and
pruned= in the refusal names the round. When it cannot remove it, or, where
commands can overlap (see One at a time there) or beside a sweep, another
command starts to delete the round before begin has opened it, begin refuses
(exit 2) and does not use it; a warning says when the root was moved aside or
replaced by then.

Begin's last step is the .pact-review-begun file that makes its round the
newest (see Newest rounds in review-scratch --help). When it cannot write that
file it refuses with exit 1, or 3 when the disk or quota is full ('cannot write
begin record'), names what it pruned in pruned=, and removes what it made; an
existing round keeps its earlier file. A begin refused after it wrote that file
in an existing round leaves that round the newest. Anything but a plain file at
that name in an existing round is refused (exit 2, 'begin record must be a
regular file') before anything is removed. Where commands can overlap (see One
at a time there), a prune can remove a new round until that step, so begin then
checks, with its last check of the root, that what it made is still there and
that no delete of the round has started, and otherwise refuses (exit 2,
'another command removed this round, or started to, while begin was creating
it'); a removal that makes an earlier step fail is refused with that step's
error. Either way, re-run begin.

A begin with --lane that finds its round missing, or removes what a started
delete left of it, creates it empty and warns ('recreated it empty'). One that
finds its round there without a .pact-review-begun file (removed and made again
by something other than begin, made by an older version, or left by a begin
stopped before its last step) uses it and warns that the file was not there.
After either warning, send the rebuild message to the round's reviewers already
dispatched.

Begin removes only the rounds it listed, each checked to be the very directory
listed and held open until its removal (see Deletion in review-scratch --help):
one made again under the name, or one whose entries changed (its ctime
differs), before begin starts to remove it is kept with 'begin kept PATH: it
changed after begin listed the root', and one it cannot hold open with 'begin
kept PATH: cannot hold it open to check it is the round listed: ERROR'; neither
counts as pruned or failed. One begin had started to delete that then changed
stays in failed=, and begin warns that it is partly deleted and the next prune
or begin removes what is left, with anything put in it since. One that changed
between begin's last check of it and the first open of its removal, other than
by another begin or delete, is kept too, but in failed= as 'changed before
removal' (exit 4). One that changed while begin listed the root takes no kept
slot. One already gone counts as pruned.

Every begin prunes this session's surplus rounds and clears the retained
rounds' tmp directories; one without --lane then sweeps the root's parent (see
sweep --help). Its {SWEEP_BUDGET_SECONDS:g} s time budget bounds the whole sweep: once it is spent no
further root is walked and none is moved aside, a running walk stops, keeping
its root, and a running re-check of a root already moved aside stops and moves
it back; each such root is left for a later sweep. A delete that has started
always finishes, and what one stopped by a transient error left is judged
again, for up to {REST_WALK_SECONDS:g} s past the budget, so the sweep can take the budget plus at
most one root's delete and that judging, plus, for each root it does not walk,
a few fixed-size metadata reads, a marker read and, when there is no marker,
one top-level listing (for an aside an earlier delete could not finish, also a
lookup of the entry that stopped it); the listing of the parent, the read and
write of the sweep's record file, and the prune of this session's own rounds
and the clearing of their tmp directories before it are not bounded by the
budget. A root whose walk needs more than the budget, or visits more than
{WALK_LIMIT} entries, is never finished by begin, only by the sweep command; one
that command finds live past {WALK_LIMIT} entries, or after a begin's time budget
left it and recorded it, or after an earlier such record, is recorded instead
(again on each such run), dated by the newest counted entry that command
reaches within {WALK_ON_LIMIT} entries past the first fresh one, unless a directory it
cannot read that someone may search, a mount point, a walk deeper than {WALK_DEPTH_LIMIT}
directories or an error stops it sooner (or by the time of the sweep when that
entry is dated ahead), and begin then skips it without a walk or a warning
while it is the same directory (device and inode), whatever its own times, and
that date is within the orphan age. A root that turns stale sooner (its
evidence hard-linked or removed) is left by begin until the record lapses, at
most one orphan age after that entry; the sweep command removes it at once. A
root the budget leaves after walking it (its walk stopped, it was judged stale
after the budget was spent, or its re-check stopped and it was moved back) is
recorded in this session's own root: while the root's own times are unchanged
and the record is within the orphan age, this session's next begin skips it
without a walk, and after that visits it last; a sweep command without
--dry-run that finishes judges it and drops the record (an error on that root
before its walk keeps the record, except that a lasting one reading its marker
replaces it; --dry-run, or a sweep stopped by an error, writes no cache, so the
record stays until a sweep that finishes drops it or it lapses at the orphan
age). One warning lists the roots the budget left (not one that holds a
cannot-delete record) and another the roots skipped as recorded overruns, and
an exit-3 refusal for free space or a full disk, unlike one that cannot measure
free space, gives the sweep command that finishes them, as it does for a
stale root the sweep could not move aside, for a stale root whose delete
stopped only on a transient error (such as running out of descriptors, or a
full disk or quota) when the
next sweep can delete it, and when the sweep stopped on an error, except a
parent refused for its owner, mode or permissions, for which it says what to
fix instead; when none of these happened but the sweep kept a root without
judging it at its entry limit, it gives the sweep command that re-checks it
instead. That command always gives --orphan-hours with the age this begin used,
whatever PACT_REVIEW_ORPHAN_HOURS is where it is run. When the parent or the
script path holds a non-printable character, it prints no runnable command: it
names the sweep command with that --session, the JSON-quoted --parent and that
--orphan-hours instead, so the line stays whole. When a full disk or
quota stops begin from making its root, marker or round, it exits 3 too ('disk
or quota full') and, after the sweep, says of it what a refusal for free space
says; when it stops before a sweep it would run, it names the sweep command.
Either of these refusals gives no sweep command while this session has an aside
that it names, since a sweep can delete it: it says to copy what is needed out
of it first. Nor does it give one when its look for such asides fails. After
the sweep, either of them counts the stale roots whose stopped delete has to
wait, names no command for them, and points to their lines below for when a
later sweep judges them again. It also counts the stale roots that could not be
deleted, by this sweep or an earlier one, and says to remove them by hand once
their sessions are dead, as their lines below say, and names among the roots
kept without judging them one an earlier sweep could not delete and whose check
this sweep did not finish. It counts the roots a sweep left aside because their
names were taken and says that a sweep run {LEFTOVER_ACTIVE_SECONDS / 3600:g} h or more later judges them again,
or to remove them by hand once their sessions are dead. An invalid
PACT_REVIEW_ORPHAN_HOURS, or a --session that is well-formed but not 8
lowercase hex characters, skips the sweep with a warning; any error inside the
sweep stops it with a warning, and begin goes on to create the round and keeps
its own exit.

Each of begin's cleanup steps (the check of what it made and where its root is,
closing each directory it holds, releasing the rounds it held) runs whatever
the others do; one that fails while an error is already leaving, or after begin
printed its exit-3 refusal, is printed as 'review-scratch: warning: begin could
not STEP: "TYPE: MESSAGE"' and that exit and message stand. Every exit prints
the warnings collected by then, a refusal or usage error included, so the
'begin renamed ASIDE ... back to ROOT' warning is printed on every exit after
the rename. Every exit warns too when the root was moved aside or replaced by
then ('root moved since begin opened it', except on an exit 3 for free space),
unless the refusal says so; a round made by a begin that exits 0 or 4 with that
warning is not at the paths it prints, so do not use it and re-run begin.
First copy what is needed out of every aside of this session, before any sweep,
as above. A begin refused because its root moved names every such aside, its
own root's included, when another directory is at the root's name by then.

Output: one JSON object on stdout when the round is created (also on exit 4),
none on exit 1, 2, 3 or 5. Keys: root, round_dir, scratch_dir, tmp, tmpdir_len,
pruned, swept (empty on a lane begin), lane and lane_tmp (null without --lane)
and, only with --lane, lane_tmp_len. Exit 3 takes precedence over exit 4. A
begin that fails while creating its round removes only the directories it made
that are still empty and names any other in failed=.
"""

HELP_END = f"""\
Remove round --label under --root. Prints no JSON; a part it could not remove
that is still there is named in failed= (exit 4); a warning says when the root
was moved or replaced. A round missing under --root reports absent= (exit 0);
when a sweep moved this session's root aside, a warning names every such aside
that is yours and on the parent's device, unless the aside's own marker names
another session. A warning 'could not look for other roots of this session:
ERROR' says that an aside may be there unnamed. One that has a group or other
permission, or whose marker cannot be read or is not a session tag, is named,
when the root is absent, as one 'begin will not rename back'. A later begin,
prune or sweep can delete any round in an aside, renamed back or not, so once
no sweep is running, first copy every round still needed out of every aside of
this session to a place outside any review root. Run no sweep before that copy,
even if another line says to. Then, when the root is absent, renaming one aside
back to the root, but
none named 'begin will not rename back', and at once running {REFRESH_COMMAND} on
it only puts off its deletion by another session's sweep; once no such aside
has changed for {LEFTOVER_ACTIVE_SECONDS / 3600:g} h, a begin that finds the root absent renames the most
recently used one back itself. When a different root holds the root's name, an
aside may hold later rounds than it; never rename one over the root.
"""

HELP_PRUNE = f"""\
Keep the newest --keep rounds under --root and remove the others, with every
round whose delete was started and not finished (see Unfinished deletes in
review-scratch --help). It names each path it could not remove once in failed=,
and only while that path is still in the root, even one a sweep has moved aside
(a round gone by then counts as pruned), except at or under a round it keeps as
made or changed after it listed the root, whose warning names it instead; one
it had started to delete stays in failed= when it changed (prune then warns
that it is partly deleted and the next prune or begin removes what is left,
with anything put in it since).
With --keep 0 it removes the rounds and its own files in the root (the session
marker, the sweep record file and its temporary file, an empty directory named
like that file or its temporary file, and in a private root a file named like a
round) and then the root itself. Any other entry, a non-empty directory with
one of those two names included and one put in while prune runs (unless the
root is moved aside or replaced, see below), keeps the root and is named in one
warning, 'prune kept root ROOT: it holds entries that are not rounds or
review-scratch files: PATH, ...'; when nothing else keeps the root, prune also
removes the session marker, and no 'recreated' warning is printed for a marker
the run removes. A child it will not remove is reported and keeps the root and
its marker, and so does an entry named like a round or one of its own files
still in the root once it is done, such as a round whose leftover sits under a
link swapped in above it (not named in failed=); the root's removal then fails
and is named in failed=. Each reports root=left, exit 0 unless a deletion
failed. A directory at the session marker's name makes prune refuse (exit 2). A
root --keep 0 leaves gets one line on what a later sweep does to it, read from
the root after prune tried to remove it. When a sweep refuses the root for its
name (its session tag is not 8 lowercase hex characters), for its group or
other permissions, for being on another device than its parent, or on Linux on
another mount (a lasting error reading that included), or for its marker (not a
regular file of yours, or naming another session), the line is 'a later sweep
keeps root ROOT without judging it: REASON; remove it by hand once
what it holds is no longer needed'. The REASON 'group/other-accessible' goes on
', until a begin of this session makes it private'.
When prune could not list any other root or
inspect an entry in it, the line is 'prune could not read everything in root
ROOT, so its look was incomplete: a later sweep may remove that root with
everything in it once it is idle past the orphan age, so move what you want to
keep to a place outside it first'. When any other root holds a session marker
or an rNN directory, or is empty, the line is 'a later sweep can remove root
ROOT with everything in it once it is idle past the orphan age, so move what
you want to keep to a place outside it'. Otherwise it is 'root ROOT has no
session marker, so a later sweep keeps it until this session marks it again
(begin, end and a prune with --keep above 0 re-create the marker); remove it by
hand once what it holds is no longer needed'. A prune --keep 0 that stops with
exit 5 after it opened the root and before it printed that line prints it for
the root as it then is, or, when the root was moved aside or replaced by then,
a warning that says so, or neither once prune has removed the root. A root
moved aside or replaced by another directory gets none of them. If
the root's name is gone by the time prune removes the root (another session's
sweep moved it aside, or another command removed it), it reports root=gone with
a warning: such a sweep can delete at any moment an entry put in after prune
last listed the root, which is not named; a root moved aside with something
still left in it reports root=gone too, with a warning, and names the entries
that kept it as above. When another directory or file holds the root's name,
prune leaves that alone (root=left), names the entries that kept its own root
by their names alone and warns that anything it left, named or
not, is no longer at that path; when prune finds it there as it goes to remove
the root, it also exits 4, with 'root changed before removal' in failed=. A
prune with --keep above 0 warns too when its root was moved aside or replaced
by the time it ends, and a refused one says where it now is. Every prune that
is not refused and does not exit 5 names the asides of this session's tag it
finds, or warns that it could not look for them, as end does when it finds the
round or the root absent, except its own root moved aside with nothing left in
it. With --keep 0 it also names each file
named like a round it removes (only in a private root; elsewhere, or when it
appears after prune last listed the root, such a file keeps the root, with a
'not a directory' warning) on its own line after the
summary line, as 'review-scratch: prune removed PATH (not a round)'; the
session marker and the sweep record files go unnamed. prune removes only the
very directories it listed. A round made after it listed the root, at a new
name or at the name of a round it removed, is never removed; with --keep 0 it
is kept with 'prune kept PATH: a round made after prune listed the root, so the
root is kept', one put in just before prune removes the root included (unless
the root is moved aside or replaced first, see above); with --keep above 0 it
is kept without a warning. A listed round that changed before prune starts to
remove it (its name removed and made again, even on the same inode, or entries
added or removed in it: its ctime differs from the listing's) is kept with
'prune kept PATH: it changed after prune listed the root', to which --keep 0
adds ', so the root is kept'; one that changed while prune listed the root
takes no kept slot. One changed between prune's last check of it and the first
open of its removal, other than by another begin or delete, is kept too, but in
failed= as 'changed before removal' (exit 4). In all these cases, with --keep
0, the root stays (root=left), and so does its marker unless prune had already
removed it. A listed round it
cannot hold open to check is kept the same way, with 'prune kept PATH: cannot
hold it open to check it is the round listed: ERROR', with the same addition
under --keep 0, where ERROR is the open's error or, for a round past half the
soft RLIMIT_NOFILE, 'N rounds are held open already, half the descriptor limit;
a later run removes it'. A listed round already gone counts as pruned. A root
that is absent reports kept=- pruned=- skipped=- and exits 0; when a sweep
moved it aside, a warning names every such aside that is yours and on the
parent's device, unless the aside's own marker names another session (one that
has a group or other permission, or whose marker cannot be read or is not a
session tag, is named as one 'begin will not rename back'). A later begin,
prune or sweep can delete any round in an aside, renamed back or not, so once
no sweep is running, first copy every round still needed out of every aside of
this session to a place outside any review root.
Run no sweep before that copy, even if another line says to.
Then renaming one aside back to the root, but none named 'begin will not rename
back', and at once running {REFRESH_COMMAND} on it only puts off its deletion by
another session's sweep; once no such aside has changed for {LEFTOVER_ACTIVE_SECONDS / 3600:g} h, a begin that
finds the root absent renames the most recently used one back itself.
Prints no JSON.
"""

HELP_SWEEP = f"""\
Remove other sessions' review roots under --parent idle past the orphan age,
and asides that interrupted sweeps left there. It never deletes this session's
own root, or any root or aside it finds live or cannot judge.

The orphan age is {DEFAULT_ORPHAN_HOURS:g} h by default; set by --orphan-hours or
PACT_REVIEW_ORPHAN_HOURS, 0 disables, other values below {MIN_ORPHAN_HOURS:g} or so large that
twice it in seconds is not a finite number exit 1. A disabled sweep checks the
--parent argument (a relative or '..' path exits 1) but never opens the parent,
so a missing or unsafe parent is not refused. A candidate is a same-device
pact-review-<8 hex> directory you own with no group or other permission, whose
marker names its tag or, with no marker, which holds an rNN directory; one with
no marker and no rNN directory is kept unless empty (see below). A root or
aside of yours on another device than --parent, or on Linux on another mount (a
mount at it), is kept without judging it as 'other device' or 'mount point',
recorded, to remove by hand once its session is dead. A moved-aside leftover
that an interrupted sweep left behind (.pact-review-sweeping-*) is also a
candidate: it is judged and, when idle, deleted like any other, including one
that carries the sweeping session's own tag, except in a begin's sweep. It
reaches only entries directly under --parent: leftovers under another TMPDIR
stay until a session using that TMPDIR sweeps. --session must be exactly 8
lowercase hex characters; anything else exits 1.

A root is idle when no single-link file below it was modified or changed (its
modification or change time) and no directory below it was modified (its
modification time) within the orphan age; a file with more than one hard link
never counts, so writes only to hard-linked files (such as git objects a clone
shares with another checkout) do not keep a root alive, except that a refresh
of the root's own marker always does (an old marker with a second link is still
nothing to date), so roots that share one marker file (a cp -al of a root) are
kept by each other's heartbeat; the root's own times count only for an empty
root with no marker (see below), so a root of only old directories is idle. A
move or copy into a root is not counted when every directory below the root
keeps an old modification time and every single-link entry and unsearchable
directory keeps old modification and change times, since a searchable directory
is dated by its modification time only and the root's own times do not count
for a root that holds anything: for example, a searchable directory holding an
old tree, moved straight into the root's top level, or a time-preserving copy
of a tree with no single-link file or unsearchable directory whose own top
directory is the destination or that lands at the top level (cp -a src/. dir/,
rsync -a src/ dir/, tar -x of an archive holding ./, cp -al). A file left with
one link when another root's delete removes its other name reads as changed
then, so a dead root sharing a hard-linked file with a root the sweep just
deleted waits one more orphan age.
A root with nothing to date is kept (no-evidence), except an empty one with no
marker (see below). A root holding any entry dated over {FUTURE_SLACK_SECONDS / 3600:g} h ahead is kept
however old its other entries are, while those entries are dated ahead; when
the walk finds no fresh entry and nothing below stops it sooner (such as a
directory it cannot read that someone may search, which keeps the root as that
instead), it warns 'contents dated in the future': a later sweep removes it
once those dates plus the orphan age pass, or remove it by hand once its
session is dead. A directory below a root or an aside that the walk cannot read
keeps it without judging it ('cannot judge: unreadable directory "PATH"'),
unless it has no search (x) permission for anyone: then it counts as an entry
dated by the later of its own modification and change times, the only directory
whose change time counts. An earlier sweeper's aside is judged like a root,
except that one with nothing to date is removed and one holding a file or
directory dated over {FUTURE_SLACK_SECONDS / 3600:g} h ahead is treated as live (renamed back like any live
aside) when nothing below stops its walk sooner. So an aside whose sweeper
crashed while deleting it is kept, or renamed back to pact-review-TAG when its
own marker survived and that name is free, until the directories that delete
changed are older than the orphan age, and a later sweep then removes it: a
'found ... live and renamed it back' warning can name such remains, not only a
live session's root.

Every root or aside kept without a verdict (for example group-writable, a
foreign marker, no marker and no rNN directory, entry-limit over {WALK_LIMIT}
entries in a round-start begin's walk, walk-limit over {WALK_DEPTH_LIMIT} directories deep,
mount-point, a directory it cannot read that someone may search, no-evidence)
is reported as 'sweep kept "PATH" without judging it', unless the time budget
left it or a round-start begin skips it on its record without a warning (both
below); one replaced by another directory between the sweep's stat and open, or
moved away or replaced during its walk, is skipped without a warning ('changed
during check'). Any other walk error, one in the look at its name after the
walk included (unless the walk found it live or ran out of time), keeps the
root unrecorded, as 'cannot judge: ...'. Running out of memory or descriptors
(whose line also says to raise the open-file limit, ulimit -n, if it repeats),
another one-off error, or an entry removed or replaced under the walk
({WALK_RACE_NAMES}) ends 'not recorded, so a later sweep judges it
again'; any other errno (such as EIO) ends 'not recorded, so a later sweep
tries it again; if the error persists, remove it by hand once its session is
dead'. Either way, the line of one holding a cannot-delete record names that
record and says to remove it by hand once its session is dead. An error
reading, opening or listing a root before its walk keeps it with that error as
its reason: a one-off error or one of those race errnos ends the same way as in
the walk, any other the by-hand way, and when the root holds an earlier record
that still holds (made of this directory, which is not checked when the root's
own lstat fails, within that record's age, and with the entry or directory it
names, if any, not seen to have changed) the line names that record and gives
its own keep's advice instead, worded as what the record saw when it was
written, not as what is there now (for a cannot-delete record, as in the walk;
for a marker that named another session, without that session's name, since the
marker may have changed). A root gone at its own lstat or open (ENOENT) is
skipped as 'vanished', with no warning. A root with no marker and no rNN
directory that changed within the last {NEW_ROOT_SECONDS / 3600:g} h is reported as one another session's
begin may still be making, is not recorded, and is judged again by the next
sweep. One whose change time is over {FUTURE_SLACK_SECONDS / 3600:g} h ahead is kept as 'no-marker: contents
dated in the future'. An empty one is dated by the later of its own
modification and change times instead: until that is older than the orphan age
its warning says it is empty (in the first {NEW_ROOT_SECONDS / 3600:g} h, that another session's begin
may still be making it), and then it is swept. One that holds something when
the sweep re-checks it after moving it aside is renamed back, and any path its
reason names is then under the root's name: a fresh entry keeps it as 'live
after rename'; old or dated-ahead entries, or only entries the walk cannot date
(such as hard-linked files), as 'no-marker: not empty after rename', not
recorded, so the next sweep judges what it holds; a directory it cannot read
that someone may search or a mount point as 'cannot judge after rename: ...'
and a tree deeper than {WALK_DEPTH_LIMIT} directories as 'walk-limit after rename', both
recorded, to remove by hand once its session is dead; an error while checking
that it is empty as 'cannot judge after rename: ...', not recorded; and, in a
round-start begin, a re-check stopped by its time budget as 'sweep time budget
spent', with a budget record and listed among the roots left for the next
sweep, and one stopped at its entry limit as 'entry-limit after rename',
recorded, for the sweep command to judge. One that gets something dated ahead
before its first walk is kept as 'no-marker: not empty', not recorded. The
no-marker, marker-mismatch, unusable-marker ('marker: ...', a marker that is
not a regular file of yours, or one it cannot read for a lasting error; a
one-off error or one of those race errnos but ELOOP (a symlink) is kept like
any other error before the walk, not recorded, and a lasting one on a root or
aside holding a cannot-delete record is kept like a walk error, with that
record), group/other-writable, group/other-accessible, other-device,
mounted-root, entry-limit, walk-limit, mount-point, unreadable-directory and
no-evidence keeps are also recorded in .pact-review-sweep-cache in your own
root; while the root is unchanged within the orphan age the next sweep reuses
the record ('(cached)'), except that the marker is read again, so a root whose
marker was fixed is judged, an unreadable-directory record lapses once that
directory changes (as when its permissions are restored), the sweep command
judges an entry-limit root again, and a round-start begin then skips a
no-marker, marker-mismatch, unusable-marker, group/other-writable,
group/other-accessible, other-device or mounted root without the warning,
except an aside of its own session, which it names each time. A root a
round-start begin's budget leaves after walking it is recorded too: it makes a
later round-start begin skip that root while the record holds and visit it last
once it lapses, and sweep itself walks it once the safety checks pass; a sweep
without --dry-run that finishes then drops the record (an error on the root
before its walk keeps it, except that a lasting one reading its marker replaces
it), while --dry-run and a sweep stopped by an error write no cache, so the
record stays until a sweep that finishes drops it or it lapses at the orphan
age. A root the sweep command finds live past {WALK_LIMIT} entries, or that holds a
budget record or an earlier such record, is recorded (again on each such run)
as 'found live by the sweep command' instead, dated by the newest counted entry
the sweep command reaches within {WALK_ON_LIMIT} entries past the first fresh one,
unless a directory it cannot read that someone may search, a mount point, a
walk deeper than {WALK_DEPTH_LIMIT} directories or an error stops it sooner (or by the time of
the sweep when that entry is dated ahead): a round-start begin skips it without
a walk or a warning while it is the same directory (device and inode), whatever
its own times, and that date is within the orphan age, and the sweep command
never reuses it. A cannot-delete record the root holds is kept inside it,
unchanged, and until two orphan ages after the failed delete keeps the root
again when a later sweep judges it stale. A root that turns stale sooner (its
evidence hard-linked or removed) is left by a round-start begin until the
record lapses, at most one orphan age after that entry; the sweep command
removes it at once. Once another sweeper has moved that root aside, the record
held inside holds the aside the same way for as long, and an aside found live
is renamed back with it; a round-start begin whose time budget is spent before
that aside's walk, or stops that walk, lists it among the roots left for the
next sweep, and one whose walk stops at the entry limit gets the entry-limit
line that asks for the sweep command. While that record holds, the root or
aside is not moved aside or deleted, whatever its walk finds. Any other record
only keeps a root or aside; a missing, unreadable or malformed one reads as no
record, and a sweep without --dry-run that finishes first removes an empty
directory at that name (a non-empty one stays), then replaces the file with its
own records, or unlinks the file's name when it has none, unless a passing
error (such as running out of descriptors) stopped the read: that sweep judges
without the records and leaves the file as it is; it writes nothing when
another sweep of this session changed the file after this one read it; a change
between that check and the write is not covered.

An idle root is renamed aside to .pact-review-sweeping-TAG-PID-HEX, re-checked
and deleted; a heartbeat that reaches the moved root itself before the re-check
(its session already held it open) renames it back; an aside that is empty at
the re-check is deleted, not renamed back; when a fresh root is at the name,
the aside is still deleted, with a warning that the old root's rounds are lost
when a directory is at the name just before or just after the delete (when
neither check saw a directory, the warning names a non-directory there as one,
or gives the error when that name cannot be inspected); and when its name was
taken meanwhile it stays aside with a warning. A leftover aside is skipped
('sweeper running') while it changed within {LEFTOVER_ACTIVE_SECONDS / 3600:g} h, whatever the PID in its name;
one left by a killed sweeper is taken over once that time has passed. One that
this session's own cannot-delete record matches is skipped under that record's
reason ('cannot delete: ... (cached)') instead; when the record was made under
the aside's present name and the entry the delete could not remove is
unchanged, a warning names the aside too. One dated more than {FUTURE_SLACK_SECONDS / 3600:g} h ahead is
judged instead, with a warning naming it. One found live is renamed back to
pact-review-TAG when its own marker names TAG, the run is not --dry-run and
that name is free. The delete removes the aside's marker last, once everything
else is gone, so an aside whose delete fails keeps it; a directory on another
device or mount inside it is an entry the delete does not remove ('mount
point'), so it keeps the marker too. A directory at the marker's name is never
removed either, so that delete fails too and, as no marker names a session, the
aside stays; later sweeps keep it without judging it, and it has to be removed
by hand once its session is dead. Such an aside exits 4; when its own marker
still names TAG and pact-review-TAG is free it is renamed back to that name,
with a warning; otherwise it stays aside. When only transient errors (such as
running out of descriptors or memory, or a full disk or quota) stopped the
delete, nothing is recorded,
and its line says when a later sweep judges it again: the next one, for one
renamed back whose rest is still stale ('not recorded, so a later sweep judges
it again'); one run {LEFTOVER_ACTIVE_SECONDS / 3600:g} h or more later, for one still aside whose rest is still
stale or holds nothing to date; otherwise one run once nothing in it has
changed for the orphan age, as when the delete had removed something, which
re-dates the directory that held it, or when the rest could not be judged stale
(such as when that took longer than both begin's time budget and {REST_WALK_SECONDS:g} s, or the
error was still there); but when nothing left in one renamed back has a date to
judge, or that judging meets a mount point or a directory it cannot read that
someone may search, the line says to remove it by hand once its session is
dead. Otherwise the line says to remove it by hand once its session is dead,
and, either way, it is kept while the entry it could not remove remains
unchanged (the same device, inode and change time) or, when the aside itself
could not be removed, while its device, inode and times are unchanged. No such
line comes when the directory the sweep judged is no longer at the aside's name
by then; when it leaves that name, or the root's name it was renamed back to,
only after that, or that name cannot be checked, the line says 'sweep could not
delete the directory it judged stale, last at PATH: ERROR; that name no longer
holds it, or could not be checked, so the sweep has not judged what is there
now' instead. An aside not moved since is not walked while the record holds, so
its line does not call it stale: 'sweep kept PATH without judging it: cannot
delete: ERROR (cached); remove it by hand once its session is dead'. A root
renamed back, or an aside moved since that record was made (its session may
have used it in between), is walked first and kept so only when it is judged
stale; a round-start begin whose time budget is spent before its walk, or whose
walk stops at its entry limit or time budget, keeps a root with no line, with
the record unchanged, and neither lists it among the roots left for a later
sweep nor asks for the sweep command; only when that begin is refused or fails
after its sweep (exit 1, 2 or 3) does it name the root, as one an earlier sweep
could not delete and this sweep did not finish checking, to remove by hand once
its session is dead. Those walks count only changes made after the record's
date; the record holds for two orphan ages after the failed delete, and no
sweep renews it: a dead root stays kept, with the remove-by-hand line at each
sweep, until the entry it could not remove is removed, replaced or changed (one
an error hides counts as unchanged; one fixed in place, as by a chmod, changes
its change time, so the next sweep judges the root again), its times change
(when the aside itself could not be removed), or those two orphan ages end. The
next sweep that then judges it stale tries the delete again; one that fails
again exits 4 again and starts a new record. That record is written only when
you have your own root (pact-review-SESSION under --parent), so without one
each sweep that judges it stale tries the delete again, and the record of an
aside not moved since lapses at the orphan age. All of the sweep's records live
in that root, so they last only for the session that wrote them: wrap-up
removes them with the root, so a new session's first round can warn about the
entry limit again and try again a root that cannot be deleted.

Not closed: what a process inside the tree writes after the re-check, or during
it into a directory the re-check has already listed, can be deleted; without
no-replace renames (none on the system, or the filesystem refuses them) an
empty directory made at the aside name, or at the root's name just before a
rename back, can be replaced. A deleting sweeper checks that the aside's name
still holds the directory it judged idle each time it enters a directory, every
{TOUCH_EVERY_ENTRIES} entries, before it removes any directory, before each entry it removes at
the top level (the session marker included), before the first file or link it
removes below the top level and again after every {GUARD_EVERY_UNLINKS} of them, and before it
removes a link or file found in place of a directory it listed, and stops when
it does not; between two checks nothing stops it: a sweeper suspended or
frozen, or stuck inside one system call (a hung filesystem), stops re-stamping
its aside, which it last stamped up to {STAMP_EVERY_SECONDS / 60:g} min earlier, so after {(LEFTOVER_ACTIVE_SECONDS - STAMP_EVERY_SECONDS) / 60:g} min stopped
(sooner when the clock steps forward meanwhile) its aside reads as idle, and a
clock stepped back more than {FUTURE_SLACK_SECONDS / 3600:g} h while a sweeper deletes makes its aside read
as dated ahead until its next stamp; either way a second sweeper, or a begin of
that session, can rename the half-deleted root back to its name, and the first
sweeper, once it runs again, deletes either the one entry it had just checked
(an empty directory, or one top-level entry such as the session marker) or up
to {GUARD_EVERY_UNLINKS} of the files and links left in the directory it was listing, or gives the
one directory it was entering the owner permissions it is missing, before its
next check stops it. A sweeper that finds its aside's name free once it has
emptied the tree reports the root 'renamed away during the delete' while the
directory it was deleting still exists under another name (a begin renamed it
back, or it was moved), and swept once it is removed (another sweeper removed
it); a filesystem that keeps a removed directory's link count above 0 makes a
removed root read as renamed away too, as macOS does for one removed just
before the sweep's own last rmdir. A directory whose mount id cannot be read
for any other reason (running out of descriptors, say) is kept on that error,
never taken for the same mount, and a one-off error is judged again. A
same-device bind mount inside or at a root is a mount point only where
/proc/self/fdinfo gives a directory's mount id (Linux); without /proc, or off
Linux, it is not detected, so the sweep deletes the bound directory's contents
with an idle root.

Output: one JSON line {{swept, skipped, failed, dry_run}}. The stderr summary
line JSON-quotes the parent and each name, skip reason and error. The warnings,
refusals and errors the script prints JSON-quote each path they name outside a
reason and outside an error's own text (an OSError shows its file name in
Python's escaped repr), and each quoted text writes a non-printable character
as a JSON escape: \\n, \\t, \\r, \\b and \\f for those five, \\uXXXX for any other,
such as U+2028. Usage errors from argparse itself echo arguments as typed. The
summary line's failed= names each entry relative to --parent. A delete that
stops because its aside's name no longer holds the root is not in swept: 'sweep
gave up on ASIDE' names it and says that part of it may already be gone. When a
deleted root's session made a fresh root at its name meanwhile, a warning says
so and that the session's earlier rounds are lost. A record file that would
pass {SWEEP_CACHE_MAX_BYTES >> 20} MiB drops its oldest records with a warning, and a later sweep
judges those roots again. After the warnings, a 'sweep failed "PATH": "ERROR"'
line, path and error JSON-quoted, names the full path of each entry it
failed on.

The sweep command has no time budget and no entry limit: it walks a root of any
size to a verdict (the {WALK_DEPTH_LIMIT}-deep limit still applies) and judges again a root a
round-start begin kept for the entry limit.
"""


def build_parser():
    parser = _Parser(
        prog="review-scratch",
        description=HELP_MAIN,
        epilog="Examples:\n" + "\n".join(f"  {example}" for example in EXAMPLES.values()),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subs = parser.add_subparsers(dest="command", required=True)

    begin = subs.add_parser(
        "begin",
        help=(
            "create a round, prune old rounds, sweep other sessions' dead roots "
            "(without --lane), check free space"
        ),
        description=HELP_BEGIN,
        epilog=f"Example:\n  {EXAMPLES['begin']}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    begin.add_argument("--root", required=True)
    begin.add_argument("--session", required=True)
    begin.add_argument("--label", required=True)
    begin.add_argument("--lane")
    begin.add_argument("--keep", type=int, default=2)
    begin.add_argument("--min-free-gb", type=float)
    begin.add_argument(
        "--orphan-hours", type=orphan_hours_arg, help="round-start begin only; a usage error with --lane"
    )

    end = subs.add_parser(
        "end",
        help="remove one round directory",
        description=HELP_END,
        epilog=f"Example:\n  {EXAMPLES['end']}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    end.add_argument("--root", required=True)
    end.add_argument("--session", required=True)
    end.add_argument("--label", required=True)

    prune = subs.add_parser(
        "prune",
        help="cap the number of retained rounds",
        description=HELP_PRUNE,
        epilog=f"Example:\n  {EXAMPLES['prune']}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    prune.add_argument("--root", required=True)
    prune.add_argument("--session", required=True)
    prune.add_argument("--keep", type=int, required=True)

    sweep = subs.add_parser(
        "sweep",
        help="remove other sessions' review roots idle past the orphan age",
        description=HELP_SWEEP,
        epilog=f"Example:\n  {EXAMPLES['sweep']}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sweep.add_argument("--session", required=True)
    sweep.add_argument("--parent", required=True)
    sweep.add_argument("--orphan-hours", type=orphan_hours_arg)
    sweep.add_argument("--dry-run", action="store_true")
    return parser


def validate_root(root, session):
    """Return the checked path every caller must then use, never resolving it again: the
    root's parent resolved, and the root's own name.

    Normalizing here, once, is the point: a trailing separator or a '/.' makes
    os.path.islink() look at a different path than makedirs/scandir/realpath
    operate on, so a symlinked root would pass the guard and be used anyway.
    --session is a separate input so a stale tag cannot be inferred from the
    root it is meant to validate.
    """
    if not SESSION_RE.fullmatch(session):
        raise UsageError(f"session must match [a-z0-9][a-z0-9-]{{0,63}}: {session!r}")
    if not os.path.isabs(root):
        raise UsageError(f"root must be an absolute path: {quoted(root)}")
    if ".." in root.split(os.sep):
        raise UsageError(f"root must not contain a '..' component: {quoted(root)}")
    root = os.path.normpath(root)
    if root == os.sep:
        raise Refusal("root must not be /")
    expected = f"{ROOT_PREFIX}{session}"
    if os.path.basename(root) != expected:
        raise Refusal(f"root basename must be {expected}: {quoted(root)}")
    # The name itself stays unresolved, so a link put there after these checks meets
    # the caller's no-follow open and is refused.
    root_real = os.path.join(os.path.realpath(os.path.dirname(root)), expected)
    if os.path.realpath(root_real) == os.path.realpath(os.path.expanduser("~")):
        raise Refusal("root must not be the home directory")
    if os.path.lexists(root_real) and os.path.islink(root_real):
        raise Refusal(f"root must not be a symlink: {quoted(root)}")
    if os.path.lexists(root_real) and not os.path.isdir(root_real):
        raise Refusal(f"root exists and is not a directory: {quoted(root)}")
    # Last, so it cannot mask the leaf-symlink refusal above; a legitimate root
    # under a symlinked parent resolves to a different parent but the same leaf.
    if os.path.basename(os.path.realpath(root_real)) != expected:
        raise Refusal(f"resolved root basename must be {expected}: {quoted(root)}")
    return root_real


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
        raise Refusal(f"cannot inspect {quoted(path)}: {_error_text(exc)}")


def path_state_at(parent_fd, name, display_path):
    """path_state for a name relative to an open directory descriptor."""
    try:
        return os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refusal(f"cannot inspect {quoted(display_path)}: {_error_text(exc)}")


def leftovers_still_present(failures, root_fd, root_real):
    """Each failed path once (its first error), and only while it still exists
    under the root that root_fd holds (see present_at)."""
    seen = set()
    kept = []
    for path, error in failures:
        if path not in seen and present_at(root_fd, root_real, path):
            seen.add(path)
            kept.append((path, error))
    return kept


def present_at(root_fd, root_real, path, directory=False):
    """True unless path, named under root_real, is gone from the directory root_fd holds,
    or, with directory, holds something other than a directory.

    Checked through the descriptor, not the path: a root renamed meanwhile (a sweep
    moving it aside) makes every absolute path read gone while its entries remain.
    Each directory above the last component is opened without following a link, so
    a path under a link or non-directory swapped in at one is not in that root. The
    root itself, a path outside it and any other error than those count as present
    (fail closed).
    """
    rel = os.path.relpath(path, root_real)
    if rel == os.curdir or rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return True
    *parents, leaf = rel.split(os.sep)
    flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = root_fd
    try:
        try:
            for name in parents:
                try:
                    child_fd = os.open(name, flags, dir_fd=fd)
                except (FileNotFoundError, NotADirectoryError):
                    return False
                except OSError as exc:
                    return exc.errno != errno.ELOOP
                closing, fd = fd, child_fd  # before the close: a failing one is not repeated below
                if closing != root_fd:
                    os.close(closing)
            st = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        finally:
            if fd != root_fd:
                os.close(fd)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return not directory or stat.S_ISDIR(st.st_mode)


def read_session_marker_at(root_fd, root_display, owned=False):
    """Read the marker tag (None when absent or empty) through an open root descriptor.

    The descriptor pins the root: a later retarget of a symlinked --root
    component cannot change which marker is read or which tree it guards.
    owned (the sweep's read) also refuses a marker another user owns. A refusal for
    a failed call carries its errno, but not the open's ELOOP: the marker is then a
    symlink, which is no passing error.
    """
    display = os.path.join(root_display, SESSION_MARKER)
    try:
        fd = os.open(
            SESSION_MARKER,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=root_fd,
        )
    except FileNotFoundError:
        return None
    except OSError as exc:
        code = None if exc.errno == errno.ELOOP else exc.errno
        raise Refusal(f"cannot read session marker {quoted(display)}: {_error_text(exc)}", code) from exc
    try:
        try:
            st = os.fstat(fd)
        except OSError as exc:
            raise Refusal(f"cannot inspect session marker {quoted(display)}: {_error_text(exc)}", exc.errno)
        if not stat.S_ISREG(st.st_mode):
            raise Refusal(f"session marker must be a regular file: {quoted(display)}")
        if owned and st.st_uid != os.geteuid():
            raise Refusal(f"session marker must be owned by the current user: {quoted(display)}")
        try:
            data = os.read(fd, 4096)
        except OSError as exc:
            raise Refusal(f"cannot read session marker {quoted(display)}: {_error_text(exc)}", exc.errno)
    finally:
        os.close(fd)
    text = data.decode("utf-8", "replace").strip()
    return text or None


def write_session_marker(root_fd, root_display, session):
    """Create the marker through the open root descriptor and verify the write.

    An empty marker is the artifact of a failed write, so it is removed and the
    create is retried once rather than locking the root out forever.
    """
    display = os.path.join(root_display, SESSION_MARKER)
    payload = (session + "\n").encode("utf-8")
    for _ in range(2):
        try:
            fd = os.open(
                SESSION_MARKER,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=root_fd,
            )
        except FileExistsError:
            existing = read_session_marker_at(root_fd, root_display)
            if existing is None:
                try:
                    os.unlink(SESSION_MARKER, dir_fd=root_fd)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    raise Refusal(f"cannot replace empty session marker {quoted(display)}: {_error_text(exc)}")
                continue
            if existing != session:
                raise Refusal(
                    f"session marker {existing!r} does not match --session {session!r}: {quoted(root_display)}"
                )
            return
        except OSError as exc:
            raise Refusal(f"cannot write session marker {quoted(display)}: {_error_text(exc)}")
        made = None
        try:
            try:
                made = os.fstat(fd)
                written = os.write(fd, payload)
            finally:
                os.close(fd)  # a full disk or quota can show only here
        except OSError as exc:
            _unlink_made(root_fd, SESSION_MARKER, made)
            raise Refusal(f"cannot write session marker {quoted(display)}: {_error_text(exc)}")
        if written != len(payload):
            _unlink_made(root_fd, SESSION_MARKER, made)
            raise Refusal(f"short write to session marker {quoted(display)}")
        return
    raise Refusal(f"cannot replace the empty session marker {quoted(display)}")


def check_session(root_fd, root_display, session):
    """Enforce the marker/tag identity through the open root; adopt an unmarked root."""
    marker = read_session_marker_at(root_fd, root_display)
    if marker is None:
        write_session_marker(root_fd, root_display, session)
        return
    if marker != session:
        raise Refusal(
            f"session marker {marker!r} does not match --session {session!r}: {quoted(root_display)}"
        )


def check_session_at(root_fd, root_display, session):
    """Refuse a foreign marker through an open root descriptor.

    A missing marker passes silently: refresh_session_marker_at, which every
    caller runs next, recreates it and warns once.
    """
    marker = read_session_marker_at(root_fd, root_display)
    if marker is not None and marker != session:
        raise Refusal(
            f"session marker {marker!r} does not match --session {session!r}: {quoted(root_display)}"
        )


def refresh_session_marker_at(root_fd, root_display, session, warnings):
    """Heartbeat: set the marker's times to now through the pinned root descriptor.

    Call only after the root's safety and the tag check have passed. A
    symlinked, non-regular or foreign-owned marker is tampering and refuses; a
    plain OSError only warns, so a failed time update never strands a round. A
    short write of a newly created marker removes it and refuses (exit 2). A
    missing marker, or one whose content is empty after stripping whitespace,
    is (re)created through the descriptor. The marker is opened read-only:
    setting times through a descriptor needs ownership, not write access, so a
    read-only marker still gets its heartbeat.
    """
    display = os.path.join(root_display, SESSION_MARKER)
    cannot = f"review-scratch: warning: cannot refresh session marker {quoted(display)}: "
    for attempt in range(2):
        try:
            fd = os.open(
                SESSION_MARKER,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=root_fd,
            )
        except FileNotFoundError:
            fd = None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise Refusal(f"session marker must be a regular file: {quoted(display)}")
            warnings.append(cannot + _error_text(exc))
            return
        if fd is not None:
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise Refusal(f"session marker must be a regular file: {quoted(display)}")
                if st.st_uid != os.geteuid():
                    raise Refusal(
                        f"session marker must be owned by the current user: {quoted(display)}"
                    )
                if os.read(fd, 4096).decode("utf-8", "replace").strip():
                    now = _now()
                    os.utime(fd, times=(now, now))
                    return
            except OSError as exc:
                warnings.append(cannot + _error_text(exc))
                return
            finally:
                with contextlib.suppress(OSError):  # the answer stands
                    os.close(fd)
            # A blank regular marker (as begin reads it) is a failed write's artifact: replace it.
            try:
                os.unlink(SESSION_MARKER, dir_fd=root_fd)
            except FileNotFoundError:
                pass
            except OSError as exc:
                warnings.append(cannot + _error_text(exc))
                return
        payload = (session + "\n").encode("utf-8")
        try:
            fd = os.open(
                SESSION_MARKER,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=root_fd,
            )
        except FileExistsError:
            if attempt == 0:
                continue
            warnings.append(cannot + "created concurrently")
            return
        except OSError as exc:
            warnings.append(cannot + _error_text(exc))
            return
        # One close on every path; the marker is unlinked only when the payload
        # did not land or the close failed, never because the time update failed.
        written = error = made = None
        try:
            made = os.fstat(fd)
            written = os.write(fd, payload)
            if written == len(payload):
                now = _now()
                os.utime(fd, times=(now, now))
        except OSError as exc:
            error = exc
        finally:
            try:
                os.close(fd)
            except OSError as exc:
                written, error = None, exc  # a full disk or quota can show only here
        if written != len(payload):
            _unlink_made(root_fd, SESSION_MARKER, made)
            if error is None:
                raise Refusal(f"short write to session marker {quoted(display)}")
        if error is not None:
            warnings.append(cannot + _error_text(error))
            if written is None:
                return  # the write failed, so no marker was recreated; after a failed time update it stands
        warnings.append(marker_recreated_warning(root_display))
        return


def marker_recreated_warning(root_display):
    """The warning for a session marker written into a root that had none, or
    only a blank one (empty or whitespace)."""
    return f"review-scratch: warning: root had no usable session marker; recreated: {quoted(root_display)}"


def _drop_recreated_warning(warnings, root_display):
    """Forget the recreated-marker warning: this run's marker is gone again."""
    recreated = marker_recreated_warning(root_display)
    warnings[:] = [item for item in warnings if item != recreated]


def _unlink_made(parent_fd, name, made):
    """Unlink name while it still holds the file made describes, one this command made."""
    if _still_at(parent_fd, name, made):
        _unlink_at(parent_fd, name)


def _unlink_at(parent_fd, name):
    """Unlink name, ignoring an error; True when it is gone."""
    try:
        os.unlink(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def check_lane_marker(path, st):
    """Refuse an existing lane marker that is not a regular file."""
    if st is not None and not stat.S_ISREG(st.st_mode):
        raise LaneRefusal(f"lane marker must be a regular file: {quoted(path)}")


def unmarked_lane_is_residue(round_fd, lane):
    """True when the lane directory under round_fd, which has no marker, is empty
    or holds only an empty tmp directory: all a lane begin stopped between its
    mkdir and its marker write leaves. Anything else may be another reviewer's,
    and a registered lane's tmp is cleared by a later begin, so begin refuses it.
    Opens follow no symlink and repair no permission; an error raises OSError.
    """
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    lane_fd = os.open(lane, flags, dir_fd=round_fd)
    try:
        names = os.listdir(lane_fd)
        if not names:
            return True
        if names != ["tmp"] or not stat.S_ISDIR(os.stat("tmp", dir_fd=lane_fd, follow_symlinks=False).st_mode):
            return False
        tmp_fd = os.open("tmp", flags, dir_fd=lane_fd)
        try:
            return not os.listdir(tmp_fd)
        finally:
            os.close(tmp_fd)
    finally:
        os.close(lane_fd)


def lane_marker_present_at(round_fd, lane):
    """Whether the lane's marker name exists under round_fd (any type: write_lane_marker
    judges a non-regular one); an error other than absence counts as present, so
    write_lane_marker reports it."""
    try:
        os.stat(LANE_MARKER_PREFIX + lane, dir_fd=round_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def check_unmarked_lane(round_fd, lane, lane_dir):
    """Refuse an existing lane directory with no marker unless it is a stopped
    lane begin's residue."""
    try:
        residue = unmarked_lane_is_residue(round_fd, lane)
    except OSError as exc:
        raise LaneRefusal(f"cannot inspect lane directory with no marker {quoted(lane_dir)}: {_error_text(exc)}")
    if not residue:
        raise LaneRefusal(
            f"lane directory exists without its marker: {quoted(lane_dir)}; begin left it in "
            f"place and cleared nothing in it; it registers only a lane it made, so choose "
            f"another --lane name, or move that directory out of the round and re-run"
        )


def _still_at(parent_fd, name, st):
    """Whether name under parent_fd is still the file or directory st describes; False on an
    error or when st is None (it was never read)."""
    if st is None:
        return False
    try:
        now = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError:
        return False
    return (now.st_dev, now.st_ino) == (st.st_dev, st.st_ino)


def confirm_registered_lane(round_fd, lane, lane_dir, made, lane_st):
    """After this run created the lane's marker, refuse a lane that gained anything
    but an empty tmp since it was judged: remove this run's own marker (never
    another begin's) so the content is never cleared as a lane's tmp. made: this
    run made the lane, so its rollback decides, and says, whether the lane stays;
    one it found is said to stay only while its name still holds it (lane_st)."""
    try:
        residue = unmarked_lane_is_residue(round_fd, lane)
        error = None
    except OSError as exc:
        residue, error = False, exc
    if residue:
        return
    removed = "begin removed its own marker"
    try:
        os.unlink(LANE_MARKER_PREFIX + lane, dir_fd=round_fd)
    except FileNotFoundError:
        pass
    except OSError as exc:
        removed = f"begin could not remove its own marker ({_error_text(exc)}), so remove it by hand"
    what = f"cannot inspect it: {_error_text(error)}" if error is not None else "it gained content"
    stays = " and left the lane in place" if not made and _still_at(round_fd, lane, lane_st) else ""
    raise LaneRefusal(
        f"lane directory {quoted(lane_dir)} changed before begin registered it ({what}); "
        f"{removed}{stays}; if that directory is still there, choose another --lane name or move it "
        f"out of the round, then re-run"
    )


def write_lane_marker(round_dir, lane, parent_fd):
    """Register a lane so a later begin clears only registered lane tmp; return
    True when this call created the marker, False when one was already there.

    One zero-length marker per lane: creation is atomic, so no registry file can
    be left truncated, and the lane name is the file name's suffix. The
    marker name is opened relative to parent_fd, the pinned round descriptor, so a
    swapped round path cannot redirect it.
    """
    marker_name = LANE_MARKER_PREFIX + lane
    path = os.path.join(round_dir, marker_name)
    try:
        fd = os.open(
            marker_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=parent_fd,
        )
    except FileExistsError:
        try:
            st = os.stat(marker_name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            raise LaneRefusal(f"cannot verify lane marker {quoted(path)}: vanished")
        except OSError as exc:
            raise LaneRefusal(f"cannot verify lane marker {quoted(path)}: {_error_text(exc)}")
        check_lane_marker(path, st)
        return False
    except OSError as exc:
        # An environmental create failure (I/O, an odd NAME_MAX), not a safety refusal:
        # exit 1 (3 for a full disk or quota, see main), as the other create failures.
        raise UsageError(f"cannot write lane marker {quoted(path)}: {_error_text(exc)}")
    try:
        os.close(fd)
    except OSError as exc:
        # It made this marker, so it removes it: a failed begin leaves no marker of its own.
        try:
            os.unlink(marker_name, dir_fd=parent_fd)
        except OSError:
            pass
        raise UsageError(f"cannot write lane marker {quoted(path)}: {_error_text(exc)}")
    return True


def write_begin_record(root_real, root_fd, round_fd, label):
    """Make label the newest round: put a fresh begin record in it, dated now or one
    second (some filesystems keep whole seconds) after the newest other round,
    whichever is later, so a clock set back never makes an older round win. Return
    the record's fstat. It is made under a name of this process alone and renamed
    over the old one, so a kill leaves the old record or the new, and the rename
    changes the round's ctime, which a delete that listed the round earlier checks."""
    path = os.path.join(root_real, label, BEGIN_RECORD)
    temporary = f"{BEGIN_RECORD}-{os.getpid()}-{os.urandom(4).hex()}"
    made = False
    try:
        others = [rank[1] for _, name, rank in scan_rounds(root_real, root_fd)[0] if name != label]
        stamp = max([int(_now() * 10**9)] + [other + 10**9 for other in others])
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=round_fd)
        made = True
        try:
            os.utime(fd, ns=(stamp, stamp))
            record_st = os.fstat(fd)
        finally:
            os.close(fd)
        os.replace(temporary, BEGIN_RECORD, src_dir_fd=round_fd, dst_dir_fd=round_fd)
    except (OSError, OverflowError) as exc:  # OverflowError: another round's record is dated at the last second there is
        if made:
            _unlink_at(round_fd, temporary)
        # Exit 1 (3 for a full disk or quota), as for a lane marker that cannot be written.
        raise UsageError(f"cannot write begin record {quoted(path)}: {_error_text(exc)}")
    return record_st


def check_dir_safety(path, role, private_root=False, dir_fd=None):
    """Refuse a root or target round another user could have tampered with.

    lstat, so a leaf swapped for a symlink is judged as a link (its mode has
    the group/other-write bits) instead of as its target. Inside a private root
    (private_root=True) only the owner is checked: no other user can reach a
    child, so its group/other bits are not a tampering signal. dir_fd stats the
    path's basename in that open directory instead.
    """
    try:
        if dir_fd is None:
            st = os.stat(path, follow_symlinks=False)
        else:
            st = os.stat(os.path.basename(path), dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return  # Already gone: there is nothing left to guard.
    except OSError as exc:
        raise Refusal(f"cannot verify {role} safety at {quoted(path)}: {_error_text(exc)}")
    if private_root:
        if st.st_uid != os.geteuid():
            raise Refusal(f"{role} must be owned by the current user: {quoted(path)}")
        return
    if st.st_uid != os.geteuid() or (st.st_mode & 0o022) != 0:
        raise Refusal(
            f"{role} must be owned by the current user with no group/other write bit: {quoted(path)}; "
            "use a private TMPDIR or a --root under a directory you own"
        )


def check_dir_safety_fd(fd, role, display_path):
    """check_dir_safety on an already-open descriptor (the pinned root)."""
    st = os.fstat(fd)
    if st.st_uid != os.geteuid() or (st.st_mode & 0o022) != 0:
        raise Refusal(
            f"{role} must be owned by the current user with no group/other write bit: "
            f"{quoted(display_path)}; use a private TMPDIR or a --root under a directory you own"
        )


def dir_unsafe_reason(path, private_root=False, dir_fd=None):
    """Return why a non-target candidate is not deletable, or None when it is.

    A vanished path counts as safe: there is nothing left to delete. A stat
    failure is unsafe but reported as unreadable, not as an ownership problem.
    dir_fd stats the path's basename in that open directory instead.
    """
    try:
        if dir_fd is None:
            st = os.stat(path, follow_symlinks=False)
        else:
            st = os.stat(os.path.basename(path), dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"unsafe or unreadable: {_error_text(exc)}"
    if private_root:
        return None if st.st_uid == os.geteuid() else "not owned by the current user"
    if st.st_uid != os.geteuid() or (st.st_mode & 0o022) != 0:
        return "not owned by the current user or group/other-writable"
    return None


def root_is_private(root_fd):
    return (os.fstat(root_fd).st_mode & 0o077) == 0


def report_unsafe(path, reason, warnings):
    warnings.append(f"review-scratch: warning: skipped {quoted(path)}: {reason}")


def _fchmod_private_dir(path, parent_fd=None, name=None, expect=None, chmod=True):
    """Open a directory 0o700, repairing a non-readable one through its parent.

    Returns the open descriptor; the caller closes it. With parent_fd the name
    is resolved relative to that pinned descriptor and the EACCES repair is
    open_dir_at's, so no step learns the parent by path.
    Without one, a PermissionError propagates: opening the parent by path is
    the re-resolution this helper refuses (only the root, whose failed open is
    the documented usage error, and a parent just made for it come without one).
    `name` is the entry to open under parent_fd, so a caller that created one name cannot open
    another; when omitted it is derived from path. With expect, a (st_dev, st_ino)
    pair, a directory opened that is not that one raises RootVanished untouched.
    With chmod=False the directory is only opened, its mode left as it is.
    """
    try:
        if parent_fd is None:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        else:
            fd = open_dir_at(
                parent_fd, name if name is not None else os.path.basename(path)
            )
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise Refusal(f"scratch path must be a plain directory: {quoted(path)}")
        raise
    if expect is not None:
        try:
            opened = os.fstat(fd)
        except OSError:
            os.close(fd)
            raise
        if (opened.st_dev, opened.st_ino) != expect:
            # Another directory took the name after the caller saw it: refuse, never touch it.
            os.close(fd)
            raise RootVanished(errno.ENOENT, os.strerror(errno.ENOENT), path)
    if not chmod:
        return fd
    try:
        # A child's deletion mark stays (cmd_begin refuses a marked round), and a mode that
        # needs no change is not written back: a mark set between the two calls would be
        # lost. It still is for a round with an owner bit missing or a group or other bit
        # set, which has to be written. A parent just made has none.
        if parent_fd is None:
            os.fchmod(fd, 0o700)
        else:
            st = os.fstat(fd)
            if stat.S_IMODE(st.st_mode) != _owner_mode(st):
                os.fchmod(fd, _owner_mode(st))
    except OSError:
        os.close(fd)
        raise
    return fd


class RootVanished(FileNotFoundError):
    """The root was gone when it came to open it (another session's sweep took it)."""


def _ensure_private_dir(path, seen=None):
    """Create path and any missing parents 0o700, never following a leaf link; a
    path already there keeps its mode.

    seen is the (st_dev, st_ino) the caller found at path, or None. Raises
    RootVanished when a path that already existed is gone at the open, or, with
    seen, when path is gone before this call makes it or the directory opened is
    not the one seen (another session's sweep moved or removed it, and maybe
    another directory took the name); a path made in that case is removed again
    when empty. Any other failure, including a parent that vanished before path
    was made or a path this call made that is gone at the open, stays OSError;
    one raised by the look at a path seen, or after the mkdir, carries
    found_existing, True when path was already there (this call did not make it).
    """
    if seen is not None:
        try:
            os.lstat(path)
        except FileNotFoundError as exc:
            raise RootVanished(*exc.args) from exc
        except OSError as exc:
            setattr(exc, "found_existing", True)
            raise
    missing = []
    probe = path
    while not os.path.lexists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        missing.append(probe)
        probe = parent
    for component in reversed(missing):
        if component == path:
            break  # made and opened below
        try:
            os.mkdir(component, 0o700)
        except FileExistsError:
            continue
        os.close(_fchmod_private_dir(component))
    created = False
    try:
        os.mkdir(path, 0o700)  # never re-creates a vanished parent: that stays OSError
        created = True
    except FileExistsError:
        pass
    if created and seen is not None:
        # Gone between the check above and the mkdir: refuse, not a fresh root.
        try:
            os.rmdir(path)
        except OSError:
            pass
        raise RootVanished(errno.ENOENT, os.strerror(errno.ENOENT), path)
    try:
        return _fchmod_private_dir(path, expect=seen, chmod=False)
    except RootVanished:
        raise
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and not created and not os.path.lexists(path):
            raise RootVanished(*exc.args) from exc
        # What this attempt met, for the caller's message: a path it did not make was there.
        setattr(exc, "found_existing", not created)
        raise


def ensure_private_root(path, seen=None):
    """Create the root 0o700, or open the one there with its mode unchanged, and return
    its open descriptor; the caller closes it.

    A non-readable root stays the documented exit 1. seen: the (st_dev, st_ino)
    begin found at the root before this call, so a root gone or replaced now was
    moved.
    """
    return _ensure_private_dir(path, seen)


def ensure_private_child(parent_fd, name, display_path):
    """Create name under parent_fd 0o700; return (its open descriptor, created).

    created is True only when this call's own mkdir made the directory, so a
    caller rolls back only what it made, never a directory another run made
    meanwhile. mkdir, the EACCES repair and the open all use the parent
    descriptor, so a swapped path component cannot redirect the chmod or the
    open into another tree. OSError filenames are rewritten to display_path so
    the create-failure report keeps naming the full path.
    """
    created = True
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        created = False
    except OSError as exc:
        raise OSError(exc.errno, exc.strerror, display_path) from exc
    try:
        return _fchmod_private_dir(display_path, parent_fd=parent_fd, name=name), created
    except OSError as exc:
        if created:
            # The caller never learns it made this one, so remove it here; rmdir
            # removes only an empty directory, so another run's contents stay.
            try:
                os.rmdir(name, dir_fd=parent_fd)
            except OSError:
                pass
        raise OSError(exc.errno, exc.strerror, display_path) from exc


def ensure_child_in_round(parent_fd, name, display_path):
    """ensure_private_child for a lane or tmp: its refusal names that path, not the round."""
    try:
        return ensure_private_child(parent_fd, name, display_path)
    except Refusal as exc:
        raise LaneRefusal(str(exc)) from exc


def validate_label(label):
    if not ROUND_RE.fullmatch(label):
        raise UsageError(f"label must match r<digits>: {label!r}")
    if len(os.fsencode(label)) > LABEL_MAX_BYTES:
        raise UsageError(f"label must be at most {LABEL_MAX_BYTES} bytes: {label!r}")


def validate_lane(lane):
    if lane is None:
        return
    if lane == "tmp":
        raise UsageError("lane name 'tmp' is reserved")
    if not LANE_RE.fullmatch(lane):
        raise UsageError(f"lane must match [a-z0-9][a-z0-9-]*: {lane!r}")
    if len(os.fsencode(lane)) > LANE_MAX_BYTES:
        raise UsageError(f"lane must be at most {LANE_MAX_BYTES} bytes: {lane!r}")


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


def _hours_text(hours):
    """The exact orphan age for a printed command: an integral value below 1e15
    as an int, any other value (a fraction, or a huge one such as 1e300) as
    repr(), so the command re-parses to the same age and stays short."""
    hours = float(hours)
    return str(int(hours)) if hours.is_integer() and abs(hours) < 1e15 else repr(hours)


def _below_minimum_hours(text):
    return f"orphan age must be 0 (disabled) or at least {MIN_ORPHAN_HOURS:g} hours: {text}"


def _underflowed(text, value):
    """A value whose float is 0 though a digit of its written mantissa is not zero
    (1e-400, or 0. and 400 zeros and a 1, in any digit form float() reads): only a
    zero as written disables the sweep. The digits are read one by one, since a
    long mantissa underflows to 0 by itself."""
    mantissa = re.split(r"[eE]", text, maxsplit=1)[0]
    return value == 0 and any(unicodedata.decimal(char, 0) for char in mantissa)


def orphan_hours_arg(text):
    """argparse type for --orphan-hours: a float, refusing one that underflowed to 0."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid float value: {text!r}")
    if _underflowed(text, value):
        raise argparse.ArgumentTypeError(_below_minimum_hours(text))
    return value


def resolve_orphan_hours(flag_value):
    """The sweep's idle age in hours; 0 disables the sweep. Mirrors resolve_min_free_gb."""
    source = ""  # named only when the value came from the variable
    if flag_value is not None:
        hours = flag_value
    else:
        env_value = os.environ.get("PACT_REVIEW_ORPHAN_HOURS")
        if env_value is None:
            hours = DEFAULT_ORPHAN_HOURS
        else:
            source = " (from PACT_REVIEW_ORPHAN_HOURS)"
            try:
                hours = float(env_value)
            except ValueError:
                raise UsageError(f"PACT_REVIEW_ORPHAN_HOURS is not a number: {env_value!r}")
            if _underflowed(env_value, hours):
                raise UsageError(f"{_below_minimum_hours(env_value)}{source}")
    if not math.isfinite(hours) or hours < 0:
        raise UsageError(f"orphan age must be a finite number >= 0 hours: {_hours_text(hours)}{source}")
    if 0 < hours < MIN_ORPHAN_HOURS:
        raise UsageError(f"{_below_minimum_hours(_hours_text(hours))}{source}")
    if not math.isfinite(hours * 7200):  # a root's record holds for two orphan ages, in seconds
        raise UsageError(
            "orphan age is too large: twice it in seconds must be a finite number: "
            f"{_hours_text(hours)}{source}"
        )
    return hours


def _round_rank(dir_fd, round_name, st):
    """How new a round is, larger is newer: (1, mtime_ns of its begin record), or
    (0, 0) without a plain file there, when the round number alone decides (what an
    older version's killed delete left has a fresh directory mtime). A record that
    cannot be read counts as one dated by the directory's mtime (st), so the error
    never makes the newest round the oldest. A prune that can read the record only
    after its repair chmod can keep a round that did not change, which the next prune
    removes: a test on the change times would delete a round begun since when the clock
    was set back. Nor does it see a begin on such a round, in a root without a lock,
    whose record is dated no later than that mtime. round_name "" is dir_fd itself."""
    try:
        record = os.stat(os.path.join(round_name, BEGIN_RECORD), dir_fd=dir_fd, follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError):
        return 0, 0
    except OSError:
        return 1, st.st_mtime_ns
    return (1, record.st_mtime_ns) if stat.S_ISREG(record.st_mode) else (0, 0)


def scan_rounds(root, fd, stats=None, command=None, keeps_root=False):
    """Round candidates newest first; ranks captured once at scan time.

    Returns (candidates, warnings, skipped): candidates are (path, label,
    _round_rank) tuples, a tie going to the higher number; entries that are not
    directories or cannot be read are returned as warnings and as skipped
    labels, and never become candidates. It lists fd, the root opened at
    root, never the path, so a root moved aside and back cannot swap the
    names listed; paths are root joined with each name, for display. With
    stats, each candidate's lstat is stored under its name, for
    remove_listed_rounds. With command (and stats), each candidate is looked at once
    more after every rank is read, so a link or another round put at its name in
    between never takes a kept slot: one gone is dropped, one changed is skipped with
    a warning (keeps_root as for _changed_round_warning).
    """
    candidates = []
    warnings = []
    skipped = []
    with os.scandir(fd) as entries:
        for entry in entries:
            if not ROUND_RE.fullmatch(entry.name):
                continue
            path = os.path.join(root, entry.name)
            if not entry.is_dir(follow_symlinks=False):
                warnings.append(_not_a_directory_warning(path))
                skipped.append(entry.name)
                continue
            try:
                entry_st = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue  # gone since the listing
            except OSError as exc:
                warnings.append(f"review-scratch: warning: skipped {quoted(path)}: {_error_text(exc)}")
                skipped.append(entry.name)
                continue
            if stats is not None:
                stats[entry.name] = entry_st
            # After the lstat: a begin that records in between changes the ctime too.
            candidates.append((path, entry.name, _round_rank(fd, entry.name, entry_st)))
    if command is not None and stats is not None:
        listed, candidates = candidates, []
        for item in listed:
            path, name, _ = item
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                st = stats[name]  # left to the removal, which checks it again
            if not stat.S_ISDIR(st.st_mode):
                warnings.append(_not_a_directory_warning(path))
                skipped.append(name)
            elif _listed_identity(st) != _listed_identity(stats[name]):
                warnings.append(_changed_round_warning(path, command, keeps_root))
                skipped.append(name)
            else:
                candidates.append(item)
    candidates.sort(key=lambda item: (item[2], int(item[1][1:])), reverse=True)
    return candidates, warnings, skipped


def _listed_identity(st):
    """(st_dev, st_ino, st_ctime_ns) of a round's lstat: a round removed and made
    again at its name, even on its freed inode, or one whose entries changed,
    differs in its ctime."""
    return st.st_dev, st.st_ino, st.st_ctime_ns


def _record_identity(dir_fd, round_name):
    """The _listed_identity of a round's begin record, or None when it cannot be read.
    A record begin puts in place of another differs in its inode, or, once a second
    begin reuses the first inode, in its ctime, also when both have the same date."""
    try:
        return _listed_identity(os.stat(os.path.join(round_name, BEGIN_RECORD), dir_fd=dir_fd, follow_symlinks=False))
    except OSError:
        return None


def _pin_round(root_fd, name, listed):
    """Hold a listed round open, so its inode cannot be freed and reused by a
    directory made at its name before its removal: (fd, _listed_identity of the
    held directory, taken after any repair, mode), or (None, why, None) when it
    cannot be held, or (None, None, None) when the name holds another directory
    than listed, or one changed since (listed is _listed_identity of its lstat).
    mode is the round's permission bits before open_dir_at's repair chmod made it
    readable, or None when no repair ran; _release_pin restores it on a keep.
    Raises FileNotFoundError when the name is gone."""
    mode = None
    try:
        if hasattr(os, "O_PATH"):
            pin = os.open(name, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
            checked = listed
        else:
            # A repair's chmod changes the ctime, so the ctime is checked before the
            # open (and again just before that chmod), and after a repair only the
            # (st_dev, st_ino) of the opened round.
            before = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
            if _listed_identity(before) != listed:
                return None, None, None
            repaired = []
            pin = open_dir_at(
                root_fd, name, expected=listed, check=lambda: repaired.append(True), apart=_apart_from(root_fd)
            )
            checked = listed[:2] if repaired else listed
            mode = stat.S_IMODE(before.st_mode) if repaired else None
    except _IdentityChanged:
        return None, None, None
    except _MountApart:
        return None, MOUNT_POINT, None  # found before the repair chmod: its mode is untouched
    except FileNotFoundError:
        raise  # gone since the listing: removed, as safe_remove_at counts it
    except OSError as exc:
        return None, _error_text(OSError(exc.errno, exc.strerror)), None  # the warning names the path
    try:
        pinned = os.fstat(pin)
    except OSError as exc:
        _restore_mode(pin, mode)
        os.close(pin)
        return None, _error_text(OSError(exc.errno, exc.strerror)), None
    held = _listed_identity(pinned)
    if held[: len(checked)] != checked:
        os.close(pin)  # another directory than the one repaired: its mode is not this one's
        return None, None, None
    return pin, held, mode


def _being_deleted(st):
    """Whether st is a round some command started to delete: clear_dir_fd sets the
    sticky bit, which no other step puts on a round, just before the first removal
    in it, and it stays until the round's rmdir, so a killed delete leaves it set."""
    return stat.S_ISDIR(st.st_mode) and bool(st.st_mode & stat.S_ISVTX)


def _owner_mode(st):
    """The 0o700 a repair or a delete gives a directory, keeping a round's deletion mark."""
    return 0o700 | (st.st_mode & stat.S_ISVTX)


def _give_owner_bits(fd):
    """Make a directory a delete has opened writable, only when an owner bit is missing:
    a mode written back would take off a mark another delete set since it was read. A
    round that lacks one can still lose such a mark here, as can one with a group or
    other bit in begin's open (_fchmod_private_dir)."""
    st = os.fstat(fd)
    if st.st_mode & 0o700 != 0o700:
        os.fchmod(fd, _owner_mode(st))


def _restore_mode(fd, mode):
    """Put back the permission bits a repair chmod replaced, when mode is recorded,
    keeping a deletion mark set since; a failure leaves the round readable."""
    if mode is not None:
        try:
            os.fchmod(fd, mode | (os.fstat(fd).st_mode & stat.S_ISVTX))
        except OSError:
            pass


def _pin_cap():
    """How many rounds may be held open at once: half the soft RLIMIT_NOFILE, so
    the removal walk keeps the other half."""
    soft, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    return sys.maxsize if soft == resource.RLIM_INFINITY else soft // 2


def _release_pin(pins, label, kept=False):
    """Close label's pin, if still open; for a round kept, first restore the mode
    its pin's repair replaced."""
    held = pins.pop(label, None)
    if held is not None:
        pin, mode = held
        if kept:
            _restore_mode(pin, mode)
        os.close(pin)


def release_pins(pins):
    """Close every pin still held; each is a round kept, so its mode comes back
    (without O_PATH, a pin still held is a round never removed)."""
    for label in list(pins):
        _release_pin(pins, label, kept=True)


def _pin_releaser(pins, label):
    """The confirmed callback for a listed round's removal. Without O_PATH the pin
    is a readable descriptor, which Darwin's rmdir refuses (EBUSY), so it is released
    once the removal's own first open has confirmed the round; an O_PATH pin is kept
    until the round is gone or the command ends."""
    if hasattr(os, "O_PATH"):
        return None
    return lambda: _release_pin(pins, label)


def remove_listed_rounds(root_fd, items, stats, pins, command, warnings, failures, pruned, keeps_root=False,
                         checks=None):
    """Remove the rounds in items ((path, label, rank) from scan_rounds) so that
    no round other than the one listed is removed. Each is compared with its
    lstat in stats (the listing's) and held open in pins, at most _pin_cap() at
    once and the last in items first (the oldest, or the round begin makes
    again), before any is removed; see _pin_releaser for when its removal
    releases the pin. A round that cannot be held is kept with the cannot-hold
    warning, one changed, made again or begun again since its lstat with the
    changed-round warning; one it had started to delete that then changed stays
    failed, with the partly-deleted warning; one already gone counts as pruned.
    Returns (listed, kept): the _listed_identity of each round tried, by label,
    as its last failed attempt left it (so a retry takes only that very
    directory, unchanged since), and the labels kept. A pin of a failed removal
    stays in pins for a retry; the caller closes what is left.
    keeps_root for a prune --keep 0: a round kept here keeps the root, and its warning says so.
    checks, when given, gets each tried round's begun-again check, by label, for that retry."""
    cap = _pin_cap()
    ranks = {label: rank for _, label, rank in items}
    begun = set()  # labels a begin recorded itself in after the listing
    opened = set()  # labels whose removal opened the very round listed, so a mark on it can be ours
    held = []  # (path, label, False when held, else why not, pin identity)
    for path, label, _ in reversed(items):
        listed = _listed_identity(stats[label])
        if len(pins) >= cap and not _name_taken_at(root_fd, label):
            pin, why, mode = None, FileNotFoundError, None
        elif len(pins) >= cap:
            pin, why, mode = None, f"{cap} rounds are held open already, half the descriptor limit; a later run removes it", None
        else:
            try:
                pin, why, mode = _pin_round(root_fd, label, listed)
            except FileNotFoundError:
                pin, why, mode = None, FileNotFoundError, None
        if pin is not None:
            pins[label] = (pin, mode)
            held.append((path, label, False, why))
        else:
            held.append((path, label, why, None))
    held.reverse()
    tried = {}
    kept = []
    # In listing order, so the summary names the rounds as it always has.
    for path, label, unheld, pinned in held:
        if unheld is FileNotFoundError:
            pruned.append(path)  # removed by someone else since the listing
            continue
        if unheld is not False:
            warnings.append(
                _changed_round_warning(path, command, keeps_root) if unheld is None
                else _unheld_round_warning(path, command, unheld, keeps_root)
            )
            kept.append(label)
            continue
        record = _record_identity(root_fd, label)  # before the check below, which sees a begin until here
        # With the pin's ctime: entries changed since it was taken keep the round too.
        if not _holds_listed(root_fd, label, pinned):
            _release_pin(pins, label, kept=True)
            warnings.append(_changed_round_warning(path, command, keeps_root))
            kept.append(label)
            continue
        identity = {label: pinned}

        def begun_again(dir_fd, name="", label=label, record=record):
            # A record not readable before the removal's repair chmod has its date alone to compare.
            now = _record_identity(dir_fd, name)
            replaced = record is not None and now is not None and now != record
            return replaced or _round_rank(dir_fd, name, stats[label]) > ranks[label]

        def begun_since(fd, label=label, again=begun_again):
            if again(fd):
                begun.add(label)
            return label in begun

        def confirmed(release=_pin_releaser(pins, label), check=begun_since, label=label):
            opened.add(label)
            if release is not None:
                release()
            return check

        if checks is not None:
            checks[label] = begun_again
        removed = safe_remove_at(root_fd, label, path, warnings, confirmed=confirmed, listed=identity)
        if label in begun:
            _release_pin(pins, label, kept=True)
            warnings.append(_changed_round_warning(path, command, keeps_root))
            kept.append(label)
            continue
        marked = False
        if removed and _identity_changed(removed):
            marked, begun_now = _changed_round_state(root_fd, label, begun_again)
            # Changed, and not known to be by this removal: when another command's delete
            # or a begin did that, it is no failure. A mark on a round this removal opened
            # counts as its own: the fstat that records how a try left it can have failed.
            if identity[label] == pinned and (begun_now or (marked and label not in opened)):
                _release_pin(pins, label, kept=True)
                warnings.append(_changed_round_warning(path, command, keeps_root))
                kept.append(label)
                continue
        tried[label] = identity[label]
        if removed:
            failures.extend(removed)
            if marked:  # its failures alone do not say that what was put in it goes too
                warnings.append(_partly_deleted_warning(path, command))
        else:
            pruned.append(path)
            _release_pin(pins, label)
            if _being_deleted(stats[label]) and not keeps_root:  # a prune --keep 0 removes every round
                warnings.append(_marked_round_warning(path, command))
    return tried, kept


def _changed_round_state(root_fd, name, begun_again):
    """(marked, begun) for a round whose removal found it changed: marked when it carries
    the deletion mark, else begun when a begin recorded itself in it since it was listed.
    Neither when it is gone or cannot be read: the caller drops what is no longer there."""
    try:
        if _being_deleted(os.stat(name, dir_fd=root_fd, follow_symlinks=False)):
            return True, False
        return False, begun_again is not None and begun_again(root_fd, name)
    except OSError:
        return False, False


def _marked_round_warning(path, command):
    """The warning for a round prune or begin removed whatever --keep says, since it was
    marked: a live one can have got its sticky bit from outside this script."""
    return (
        f"review-scratch: warning: {command} removed {quoted(path)}: it was marked as being deleted "
        "(its sticky bit was set), so --keep did not count it"
    )


def _changed_round_warning(path, command, keeps_root=False):
    """The warning for a listed round prune or begin keeps because, by the time it
    held it, the name held another directory or the round had changed (in use);
    keeps_root for a prune --keep 0, whose root it keeps too."""
    tail = ", so the root is kept" if keeps_root else ""
    return (
        f"review-scratch: warning: {command} kept {quoted(path)}: it changed after "
        f"{command} listed the root{tail}"
    )


def _unheld_round_warning(path, command, why, keeps_root=False):
    """The warning for a listed round prune or begin keeps because it cannot hold
    it open to check it; keeps_root as for _changed_round_warning."""
    tail = ", so the root is kept" if keeps_root else ""
    return (
        f"review-scratch: warning: {command} kept {quoted(path)}: cannot hold it open "
        f"to check it is the round listed: {why}{tail}"
    )


class _IdentityChanged(Exception):
    """A name reopened by a later attempt holds a directory other than the first
    open's. Not an OSError, so no handler for a failed open swallows it."""


class _MarkFailed(Exception):
    """A round could not be marked as being deleted, so nothing in it was removed;
    error is the OSError. Not an OSError, so no handler for a failed entry swallows it."""

    def __init__(self, error):
        super().__init__(error)
        self.error = error


class _MountApart(Exception):
    """open_dir_at found the directory it would repair on another device or mount
    than its caller allows, before its chmod; nothing was changed. Not an OSError,
    so no handler for a failed open swallows it."""


def open_dir_at(parent_fd, name, expected=None, check=None, apart=None):
    """Open a directory relative to its parent, refusing a symlink leaf.

    A mode-000 directory cannot be opened, so recover by chmodding the name
    first. With expected, the (st_dev, st_ino) of an earlier open of this name,
    a directory that differs raises _IdentityChanged before that chmod. apart,
    when given, is called with the entry's lstat and its O_PATH descriptor (None
    where there is none) before that chmod; True raises _MountApart, so a
    directory on another device or mount keeps its mode. On Linux it judges the
    O_PATH descriptor of the very entry the chmod changes; elsewhere it compares
    st_dev only, from a no-follow stat taken before the chmod, so a mount made at
    the name between that stat and the chmod has its mode changed. check, when
    given, is called just before that chmod and raises to stop it.
    Ownership and containment of the candidate were checked before the delete
    started. The chmod never follows a link another user could swap in at the
    name: on Linux it goes through an O_PATH descriptor of the very entry checked;
    elsewhere it is a no-follow chmod; with neither, the repair is skipped (the
    PermissionError stands) when another user owns or can write the parent, and
    otherwise a plain chmod runs, which only the user's own processes could
    redirect. A directory
    swapped in after the chmod is refused by the caller's check after the open;
    O_NOFOLLOW keeps the open and every later step from following a link.
    """
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    except PermissionError as denied:
        if hasattr(os, "O_PATH") and os.path.isdir(PROC_FD_DIR):
            path_fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent_fd)
            try:
                st = os.fstat(path_fd)
                if not _check_repair(st, expected, check, name, apart, path_fd):
                    raise
                os.chmod(os.path.join(PROC_FD_DIR, str(path_fd)), _owner_mode(st))
            finally:
                os.close(path_fd)
        else:
            st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            if not _check_repair(st, expected, check, name, apart):
                raise
            if os.chmod in os.supports_follow_symlinks:
                try:
                    os.chmod(name, _owner_mode(st), dir_fd=parent_fd, follow_symlinks=False)
                except (NotImplementedError, ValueError):
                    # CPython raises these when fchmodat refuses AT_SYMLINK_NOFOLLOW
                    # (ENOTSUP): the repair failed, so the denial stands.
                    raise denied from None
            else:
                parent = os.fstat(parent_fd)
                if parent.st_uid != os.geteuid() or parent.st_mode & 0o022:
                    raise  # a plain chmod would follow a link another user swapped in
                os.chmod(name, _owner_mode(st), dir_fd=parent_fd)
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)


def _check_repair(st, expected, check, name, apart=None, path_fd=None):
    """open_dir_at's checks before its repair chmod: False for a non-directory (the
    open's PermissionError then stands); raises for another directory, one mounted
    apart, or a failed check."""
    if not stat.S_ISDIR(st.st_mode):
        return False
    if expected is not None and _listed_identity(st)[: len(expected)] != expected:
        raise _IdentityChanged(name) from None
    if apart is not None and apart(st, path_fd):
        raise _MountApart(name) from None
    if check is not None:
        check()
    return True


class _Failure(tuple):
    """One failed delete step, (path, message); errno is its OSError's, or None."""

    errno: "int | None" = None


LIMIT_ERRNOS = frozenset({errno.EMFILE, errno.ENFILE})  # out of descriptors: per process, or system-wide
LIMIT_HINT = "; if this repeats, raise the open-file limit (ulimit -n)"


def _error_text(exc):
    """exc as a keep, failure, refusal or warning line shows it: an OSError from
    running out of descriptors also says which limit to raise if it repeats."""
    return f"{exc}{LIMIT_HINT}" if isinstance(exc, OSError) and exc.errno in LIMIT_ERRNOS else f"{exc}"


def _failure(path, exc):
    """The (path, message) failure for an OSError, carrying its errno."""
    item = _Failure((path, f"{type(exc).__name__}: {_error_text(exc)}"))
    item.errno = exc.errno
    return item


IDENTITY_CHANGED = "changed before removal"  # a name now holds a different directory
MOUNT_POINT = "mount point"  # a child on another device or mount, which the sweep's delete never enters


ASIDE_MOVED = "renamed away during the delete"  # the pinned name no longer holds the directory


class _AsideMoved(Exception):
    """The name a pinned delete started from no longer holds that directory, or
    (error set) could not be checked. Not an OSError, so the delete's own
    handlers let it through."""

    def __init__(self, name, error=None):
        super().__init__(name)
        self.error = error


def _identity_changed(failures):
    """True when a delete pass found a name holding a different directory: no retry."""
    return any(item[1] == IDENTITY_CHANGED for item in failures)


def _out_of_memory(path):
    """The failure for a MemoryError during the delete: transient, as ENOMEM."""
    item = _Failure((path, "MemoryError: out of memory"))
    item.errno = errno.ENOMEM
    return item


def clear_dir_fd(fd, display_path, failures, warnings, touch=None, keep=None, guard=None,
                 mount_fails=False, rounds=None, in_use=None, left_marked=None):
    """Remove every entry of an open directory, never following a symlink.

    rounds says which directory is a round to mark as being deleted (_being_deleted):
    "self", the one fd holds, or "children", each round-named directory directly in
    it (a sweep's aside); None marks nothing. The mark is set just before the first
    removal at any depth of that round, never by a listing, so a delete that stops
    before it (a mount, a guard) leaves the round unmarked. Under "children" it is
    taken off again when that first removal fails, since a sweep can then rename the
    root back with the round whole. It stays when the entry had vanished instead: the
    round's own session may have removed it, or another delete that the round is
    damaged by, and the error cannot tell which. It also stays when it cannot be taken
    off, and the first error is still the one raised. left_marked, a dict given with
    "children", then holds that round's name and (st_dev, st_ino) until this delete, or
    a later one given the same dict, removes something from it. When the mark cannot be
    set, nothing in the round is removed: "self" raises _MarkFailed, "children" records
    the round as a failure and goes on.

    in_use, when given with "self", is called with fd just before the mark is set and
    just after; when true the mark is taken off and _IdentityChanged raised, with
    nothing removed. begin writes its record and then looks for the mark, so of a
    begin and a delete at once at least one sees the other. That holds for two
    commands only. The root's lock (_lock_root) keeps any others out; in a root that
    cannot be locked, one killed before it takes the mark off again leaves the round
    marked, and one that lists it meanwhile takes the round for a started delete.

    keep, when given, names a top-level entry the walk leaves in place.

    guard, when given, is called before each rmdir, before each unlink at the
    top level, before the first unlink below it and again after every
    GUARD_EVERY_UNLINKS of those (counted across the walk), before unlinking a listed directory found swapped for a link or
    a file, and before each subdirectory's fchmod; it raises to stop the delete (the sweep's check that its aside
    still holds the directory). mount_fails records a child on another device
    or (Linux) mount as a failure instead of only warning about it, so the caller keeps what it
    would remove last.

    touch, when given, is called each time the walk enters a subdirectory and
    after every TOUCH_EVERY_ENTRIES entries; the sweep uses it to keep its
    aside's time current while a long delete runs, even inside one directory.

    Explicit stack, not recursion, so depth never hits Python's recursion
    limit. Each level streams its listing once: it unlinks every non-directory
    as it reads it, collects the names of its subdirectories, and closes the
    listing before it descends, so each level holds one descriptor and memory
    grows with subdirectories, not entries. There is no depth cap: a tree deeper
    than the descriptor limit allows fails with EMFILE once files at its upper
    levels are gone, and end and prune report the rest as a leftover (exit 4);
    the sweep only deletes a tree its walk accepted (WALK_DEPTH_LIMIT levels). A subdirectory is rmdir'd once its own
    subdirectories are done; when that rmdir finds it not empty (an entry the
    listing did not return, or one made since), it is reopened by name under its
    parent and listed and cleared once more before the failure is recorded. A name
    gone by then is already gone; a different directory under it records
    IDENTITY_CHANGED and clears nothing, and the caller then makes no second
    try; a link or file under it records the open's failure. An entry made while
    a directory is listed may or may not be returned by that listing. A
    MemoryError is recorded as an ENOMEM failure for the innermost open
    directory, never raised.
    """
    root_dev = os.fstat(fd).st_dev
    root_mount = [MOUNT_UNREAD]  # read at the first child, and again after a failed read
    seen = [0]
    unlinked = [0]  # unlinks below the top level, for the guard's GUARD_EVERY_UNLINKS check
    stack = []

    def remove(step, name, dir_fd):
        """Run os.unlink or os.rmdir on an entry, first marking the round it is in."""
        if rounds == "self":
            top = root
        elif rounds == "children" and len(stack) > 1 and ROUND_RE.fullmatch(stack[1]["name"]):
            top = stack[1]
        else:
            top = None
        if top is None or top.get("marked"):
            step(name, dir_fd=dir_fd)
            return
        try:
            mode = stat.S_IMODE(os.fstat(top["fd"]).st_mode)
            if not mode & stat.S_ISVTX:
                if guard is not None:
                    guard()
                if in_use is not None and in_use(top["fd"]):
                    raise _IdentityChanged()
                os.fchmod(top["fd"], mode | stat.S_ISVTX)
                try:
                    # Again: the round can be in use again since the checks above.
                    if guard is not None:
                        guard()
                    if in_use is not None and in_use(top["fd"]):
                        raise _IdentityChanged()
                except BaseException:
                    try:
                        os.fchmod(top["fd"], mode)
                    except OSError:
                        if left_marked is None:
                            raise
                        left_marked[top["name"]] = top["id"]
                    raise
        except OSError as exc:
            raise _MarkFailed(exc) from exc
        try:
            step(name, dir_fd=dir_fd)
        except FileNotFoundError:
            if left_marked is not None and not mode & stat.S_ISVTX:
                left_marked[top["name"]] = top["id"]
            raise  # the mark stays: another delete may have removed it
        except (OSError, MemoryError):
            if rounds == "children" and not mode & stat.S_ISVTX:
                try:
                    os.fchmod(top["fd"], mode)
                except OSError:
                    if left_marked is not None:
                        left_marked[top["name"]] = top["id"]
            raise  # the removal's own error, also when the mark could not be taken off
        top["marked"] = True
        if left_marked is not None:
            left_marked.pop(top["name"], None)

    def scan(frame):
        """Stream frame's listing: unlink non-directories, return subdirectory names."""
        names = []
        with os.scandir(frame["fd"]) as entries:
            for entry in entries:
                if frame["parent_fd"] is None and entry.name == keep:
                    continue
                seen[0] += 1
                if touch is not None and seen[0] % TOUCH_EVERY_ENTRIES == 0:
                    touch()
                try:
                    if not entry.is_symlink() and entry.is_dir(follow_symlinks=False):
                        names.append(entry.name)
                        continue
                    if guard is not None:
                        if frame["parent_fd"] is None:
                            guard()
                        else:
                            if unlinked[0] % GUARD_EVERY_UNLINKS == 0:
                                guard()
                            unlinked[0] += 1
                    remove(os.unlink, entry.name, frame["fd"])  # a link is removed, never followed
                except FileNotFoundError:
                    continue  # removed by someone else meanwhile: already gone
                except OSError as exc:
                    if exc.errno in (errno.EISDIR, errno.EPERM):
                        names.append(entry.name)  # a directory swapped in after the scan
                    else:
                        failures.append(_failure(os.path.join(frame["path"], entry.name), exc))
        return iter(names)

    def mount_point(path):
        """Record a child mounted apart from the root: a failure, or one warning."""
        if mount_fails:
            failures.append(_Failure((path, MOUNT_POINT)))
            return
        message = f"review-scratch: warning: skipped {quoted(path)}: mount point"
        if message not in warnings:
            warnings.append(message)

    def apart_from_root(st, path_fd):
        """open_dir_at's apart check, as the open child is judged below."""
        return st.st_dev != root_dev or (path_fd is not None and _other_mount(path_fd, fd, root_mount))

    def enter(parent, name, path, relisted=False, expected=None):
        """Open name under parent's fd and push its frame; record a failure instead."""
        try:
            child_fd = open_dir_at(parent["fd"], name, expected, check=guard, apart=apart_from_root)
        except _IdentityChanged:
            failures.append(_Failure((path, IDENTITY_CHANGED)))
            return
        except _MountApart:
            mount_point(path)  # found before its repair chmod, so its mode is untouched
            return
        except FileNotFoundError:
            return  # vanished after the scan or before the re-list: already gone
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR) and not relisted:
                # Swapped for a link or a file after the scan: unlink, never follow.
                if guard is not None:
                    guard()
                try:
                    remove(os.unlink, name, parent["fd"])
                except FileNotFoundError:
                    pass
                except OSError as unlink_exc:
                    failures.append(_failure(path, unlink_exc))
            else:
                failures.append(_failure(path, exc))
            return
        try:
            child_st = os.fstat(child_fd)
        except OSError as exc:
            os.close(child_fd)
            failures.append(_failure(path, exc))
            return
        if expected is not None and (child_st.st_dev, child_st.st_ino) != expected:
            os.close(child_fd)
            failures.append(_Failure((path, IDENTITY_CHANGED)))
            return
        try:
            other_mount = child_st.st_dev != root_dev or _other_mount(child_fd, fd, root_mount)
        except OSError as exc:
            os.close(child_fd)  # no mount id to compare: kept on that error, never entered
            failures.append(_failure(path, exc))
            return
        if other_mount:
            # A different-device child, or on Linux a child on another mount (a
            # same-device bind mount); a mount at the target itself is the caller's to find.
            os.close(child_fd)
            mount_point(path)
            return
        frame = {
            "fd": child_fd, "path": path, "parent_fd": parent["fd"], "name": name,
            "id": (child_st.st_dev, child_st.st_ino), "relisted": relisted,
            "failed_before": len(failures), "names": iter(()),
        }
        stack.append(frame)  # owned from here, so the finally below closes it
        try:
            if guard is not None:
                guard()  # before the fchmod: a resumed sweeper never changes a live directory's mode unchecked
            _give_owner_bits(child_fd)  # FIRST, so a read-only tree is deletable
            if touch is not None:
                touch()
            frame["names"] = scan(frame)
        except OSError as exc:
            stack.pop()
            os.close(child_fd)
            failures.append(_failure(path, exc))

    root = {"fd": fd, "path": display_path, "parent_fd": None, "name": None}
    try:
        try:
            root["names"] = scan(root)  # an OSError here raises, as its callers expect
        except MemoryError:
            failures.append(_out_of_memory(display_path))
            return
        stack.append(root)
        while stack:
            frame = stack[-1]
            try:
                name = next(frame["names"], None)
                if name is not None:
                    enter(frame, name, os.path.join(frame["path"], name))
                    continue
                stack.pop()
                if frame["parent_fd"] is None:
                    continue
                try:
                    # Checked while it is still open, so its inode cannot have been reused;
                    # closed before the rmdir, which Darwin refuses on an open directory.
                    holds = len(failures) == frame["failed_before"] and _name_holds(
                        frame["parent_fd"], frame["name"], frame["fd"]
                    )
                except FileNotFoundError:
                    holds = None  # removed by someone else meanwhile: already gone
                except OSError as exc:
                    holds = None
                    failures.append(_failure(frame["path"], exc))
                finally:
                    os.close(frame["fd"])
                if holds is False and len(failures) == frame["failed_before"]:
                    failures.append(_Failure((frame["path"], IDENTITY_CHANGED)))
                if not holds:
                    continue
                if guard is not None:
                    guard()
                try:
                    remove(os.rmdir, frame["name"], frame["parent_fd"])
                except FileNotFoundError:
                    pass  # removed by someone else meanwhile: already gone
                except OSError as exc:
                    if exc.errno in (errno.ENOTEMPTY, errno.EEXIST) and not frame["relisted"]:
                        parent = stack[-1]
                        enter(parent, frame["name"], frame["path"], relisted=True, expected=frame["id"])
                    else:
                        failures.append(_failure(frame["path"], exc))
            except _MarkFailed as failed:
                if rounds != "children":
                    raise
                failures.append(_failure(stack[1]["path"], failed.error))
                while len(stack) > 1:
                    os.close(stack.pop()["fd"])
            except MemoryError:
                # The innermost open directory: a child is on the stack while it is listed.
                failures.append(_out_of_memory(stack[-1]["path"] if stack else display_path))
                return
    finally:
        for frame in stack:
            if frame["parent_fd"] is not None:
                os.close(frame["fd"])


MOUNT_UNREAD = object()  # a cached mount id not read yet, or whose last read failed


def _mount_id(fd):
    """fd's mount id from /proc/self/fdinfo (Linux); None, so only st_dev is
    compared, where /proc/self/fdinfo does not exist (no /proc, not Linux) or the
    file has no well-formed mnt_id line. Any other failure to read it, such as
    running out of descriptors, raises its OSError, so the caller keeps the
    directory on that error and never takes it for the same mount; a
    /proc/self/fdinfo that is a symlink or not a directory, checked before the
    read, raises an OSError with no errno (never judged again)."""
    try:
        mode = os.lstat("/proc/self/fdinfo").st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None  # no /proc/self/fdinfo and no link there: only st_dev is compared
    except OSError as exc:
        raise OSError(exc.errno, f"cannot check its mount: {exc.strerror}") from exc
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        what = "is a symlink" if stat.S_ISLNK(mode) else "is not a directory"
        raise OSError(f"cannot check its mount: /proc/self/fdinfo {what}")  # no errno, so never judged again
    try:
        with open(f"/proc/self/fdinfo/{fd}", "rb") as info:
            data = info.read(4096)
    except OSError as exc:
        # Never a mount it saw: the caller keeps the directory on this errno.
        raise OSError(exc.errno, f"cannot check its mount: {exc.strerror}") from exc
    for line in data.splitlines():
        if line.startswith(b"mnt_id:"):
            try:
                return int(line[len(b"mnt_id:"):])
            except ValueError:
                return None
    return None


def _mounted_apart(fd, parent_fd):
    """True when fd is on another device than parent_fd or, where mount ids can be
    read (Linux), on another mount: a mount at fd's directory or between the two."""
    return os.fstat(fd).st_dev != os.fstat(parent_fd).st_dev or _other_mount(fd, parent_fd, [MOUNT_UNREAD])


def _other_mount(fd, root_fd, root_mount):
    """True when fd is on another mount than root_fd; False when either mount id
    is None, which leaves only the st_dev check; raises _mount_id's OSError when
    either cannot be read. root_mount is a one-item list caching root_fd's id
    across calls; a failed read leaves it MOUNT_UNREAD, so the next call reads it
    again rather than taking it as unknown."""
    if root_mount[0] is MOUNT_UNREAD:
        root_mount[0] = _mount_id(root_fd)
    root = root_mount[0]
    if root is None:
        return False
    mount = _mount_id(fd)
    return mount is not None and mount != root


def _name_holds(parent_fd, name, fd):
    """True when name under parent_fd is still the directory fd holds; a missing
    name raises FileNotFoundError. The rmdir that follows is a separate call, so a
    rename of an empty directory into the name between the two is not covered."""
    st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    held = os.fstat(fd)
    return (st.st_dev, st.st_ino) == (held.st_dev, held.st_ino)


def _same_as_first(seen, key, fd, whole=True):
    """True unless fd is a different directory from the one first opened under key;
    seen maps each key to the (st_dev, st_ino) of its first open, or to a
    _listed_identity, whose ctime is compared too unless whole is False."""
    st = os.fstat(fd)
    first = seen.setdefault(key, (st.st_dev, st.st_ino))
    size = len(first) if whole else 2
    return _listed_identity(st)[:size] == first[:size]


def _apart_from(ref_fd):
    """open_dir_at's apart check against ref_fd, as _mounted_apart judges an open
    directory: another device, or on Linux another mount."""
    def apart(st, path_fd):
        if st.st_dev != os.fstat(ref_fd).st_dev:
            return True
        return path_fd is not None and _other_mount(path_fd, ref_fd, [MOUNT_UNREAD])
    return apart


def _reopen_dir_at(parent_fd, name, seen, key, mount_ref=None):
    """open_dir_at for a name an attempt may open again; None when it holds a
    directory other than the one first opened under key, found before any chmod
    (seen maps each key to its first open's (st_dev, st_ino), or to a
    _listed_identity). Without seen there is no check. With mount_ref, a
    directory to repair that is mounted apart from it raises _MountApart before
    the chmod."""
    repaired = []
    try:
        fd = open_dir_at(
            parent_fd, name, None if seen is None else seen.get(key), check=lambda: repaired.append(True),
            apart=None if mount_ref is None else _apart_from(mount_ref),
        )
    except _IdentityChanged:
        return None
    # The repair chmod changes the ctime; open_dir_at compared it just before.
    return _kept_if_same(fd, seen, key, whole=not repaired)


def _kept_if_same(fd, seen, key, whole=True):
    """fd when it is the directory first opened under key (or seen is None);
    otherwise close it and return None. whole as for _same_as_first."""
    if seen is None:
        return fd
    try:
        same = _same_as_first(seen, key, fd, whole)
    except BaseException:
        os.close(fd)
        raise
    if same:
        return fd
    os.close(fd)
    return None


def _remove_tree_at(parent_fd, name, display_path, failures, warnings, seen, confirmed=None, track=False):
    """Remove name relative to an open parent descriptor; never re-resolve it.
    A directory other than the one an earlier attempt opened under name records
    IDENTITY_CHANGED and nothing in it is removed; see open_dir_at for the one
    window in which its mode can still change. confirmed, when given, runs once
    this open has been checked, before anything in the directory is touched; what it
    returns is clear_dir_fd's in_use. With
    track, seen[name] becomes the directory's _listed_identity as this attempt
    leaves it (an fstat error keeps the earlier one: a retry then fails when that
    one holds a change time, and checks only (st_dev, st_ino) when it does not)."""
    try:
        fd = _reopen_dir_at(parent_fd, name, seen, name, mount_ref=parent_fd)
    except _MountApart:
        failures.append(_Failure((display_path, MOUNT_POINT)))  # found before its repair chmod
        return
    if fd is None:
        failures.append(_Failure((display_path, IDENTITY_CHANGED)))
        return
    try:
        in_use = None if confirmed is None else confirmed()
        if _mounted_apart(fd, parent_fd):
            failures.append(_Failure((display_path, MOUNT_POINT)))  # a mount at the target: nothing in it is touched
            return
        _give_owner_bits(fd)
        try:
            clear_dir_fd(fd, display_path, failures, warnings, rounds="self", in_use=in_use)
        except _IdentityChanged:  # a begin recorded itself in it: nothing was removed
            failures.append(_Failure((display_path, IDENTITY_CHANGED)))
            return
        except _MarkFailed as failed:
            failures.append(_failure(display_path, failed.error))
            return
        # Checked while it is still open, so its inode cannot have been reused;
        # closed before the rmdir, which Darwin refuses on an open directory.
        holds = _name_holds(parent_fd, name, fd)
    finally:
        if track:
            try:
                seen[name] = _listed_identity(os.fstat(fd))
            except OSError:
                pass
        os.close(fd)
    if not holds:
        failures.append(_Failure((display_path, IDENTITY_CHANGED)))
        return
    os.rmdir(name, dir_fd=parent_fd)


def rmdir_at(parent_fd, name, display_path):
    """Remove an empty directory name under parent_fd; a missing one is no failure,
    and a non-empty one stays and is reported, so nothing inside it is lost."""
    try:
        os.rmdir(name, dir_fd=parent_fd)
    except FileNotFoundError:
        return []
    except OSError as exc:
        return [(display_path, f"{type(exc).__name__}: {_error_text(exc)}")]
    return []


def _changed_children(failures, root_real):
    """Names directly under root_real holding a failure recorded as IDENTITY_CHANGED,
    so no later pass of the same command deletes them."""
    names = set()
    for path, message in failures:
        if message == IDENTITY_CHANGED:
            first = os.path.relpath(path, root_real).split(os.sep, 1)[0]
            if first not in (os.curdir, os.pardir):
                names.add(first)
    return names


def _drop_failures_under(failures, root_real, name):
    """Drop the failures at or under root_real's child name: a round reported as
    kept (late, or changed and not partly deleted) is not also a failed one."""
    failures[:] = [
        item for item in failures
        if os.path.relpath(item[0], root_real).split(os.sep, 1)[0] != name
    ]


def safe_remove_at(parent_fd, name, display_path, warnings, expected=None, confirmed=None, listed=None):
    """Remove name inside an already-open root descriptor, retrying once; return
    [(leftover, error)] on failure. With expected, the (st_dev, st_ino) of the
    directory meant, a name holding another one fails with IDENTITY_CHANGED on
    the first open, before anything in it is touched. confirmed, when given, runs
    each time an attempt's first open has been checked (a caller's pin on the
    directory is released there, before any rmdir: Darwin refuses to remove a
    directory a descriptor holds open). listed, for a round prune or begin listed,
    is a dict holding name's _listed_identity in place of expected: each open
    compares its ctime too, and a failed attempt replaces it with the round's as
    that attempt left it, so the retry, and the caller's after it, take only that
    very directory, unchanged since. Without listed, a failed attempt records the
    same, so the retry too takes only that directory, never one that reused its
    inode.

    The descriptor is the containment boundary: every retry re-opens the same
    name under the same fd, so retargeting the --root path cannot move the
    deletion to another tree. Never shutil.rmtree(ignore_errors=True): a
    silently undeleted tree would leave the caller reporting success while the
    disk stays full.
    """
    failures = []
    if listed is not None:
        seen = listed
    else:
        seen = {} if expected is None else {name: expected}
    for _ in range(2):
        failures = []
        try:
            _remove_tree_at(
                parent_fd, name, display_path, failures, warnings, seen, confirmed, track=True
            )
        except OSError as exc:
            failures.append((display_path, f"{type(exc).__name__}: {_error_text(exc)}"))
        if not failures:
            return []
        if _identity_changed(failures):
            return failures
        try:
            os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return []
        except OSError:
            pass
    return failures


def inspect_warning(path, exc, warnings):
    warnings.append(f"review-scratch: warning: cannot inspect {quoted(path)}: {_error_text(exc)}")


def _clear_tmp_once(round_path, failures, warnings, parent_fd, name, seen):
    """Empty <round>/tmp without removing tmp itself.

    lstat, not islink/isdir: those return False on EACCES, which would skip a
    mode-000 retained round's tmp silently. An inspection failure warns and
    leaves the tree alone; only a delete failure reaches the exit-4 report.
    The round is opened as name relative to parent_fd, so a retargeted --root
    cannot redirect the clear. seen maps "." (the round) and "tmp" to the
    (st_dev, st_ino) first opened under them: whenever "." is known (begin
    records it before the first attempt, otherwise the first open does), the
    round's name is checked against it before anything else, and a round or tmp
    other than the first records IDENTITY_CHANGED and is kept with its
    contents; see open_dir_at for the window in which its mode can still change.
    A tmp on another device or mount than parent_fd (a mount at the round or at
    tmp) records MOUNT_POINT and nothing in it is cleared.
    """
    tmp = os.path.join(round_path, "tmp")
    expected = seen.get(os.curdir)
    if expected is not None:
        # With the round's identity known (from begin's stat of the round just before
        # the clear, or from the first attempt's open on a retry), its name is checked
        # first, so a round swapped in that cannot be searched (mode 000) is reported,
        # not just warned about below.
        try:
            rst = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError:
            rst = None
        if rst is not None and (rst.st_dev, rst.st_ino) != expected:
            failures.append(_Failure((round_path, IDENTITY_CHANGED)))
            return
    try:
        st = os.stat(os.path.join(name, "tmp"), dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError as exc:
        inspect_warning(tmp, OSError(exc.errno, exc.strerror, tmp), warnings)
        return
    if stat.S_ISLNK(st.st_mode):
        warnings.append(f"review-scratch: warning: skipped {quoted(tmp)}: symlink")
        return
    if not stat.S_ISDIR(st.st_mode):
        return
    try:
        round_fd = _reopen_dir_at(parent_fd, name, seen, os.curdir, mount_ref=parent_fd)
    except FileNotFoundError:
        return
    except OSError as exc:
        inspect_warning(round_path, exc, warnings)
        return
    except _MountApart:
        failures.append(_Failure((round_path, MOUNT_POINT)))  # found before its repair chmod
        return
    if round_fd is None:
        failures.append(_Failure((round_path, IDENTITY_CHANGED)))
        return
    try:
        try:
            tmp_fd = _reopen_dir_at(round_fd, "tmp", seen, "tmp", mount_ref=parent_fd)
        except OSError as exc:
            inspect_warning(tmp, exc, warnings)
            return
        except _MountApart:
            failures.append(_Failure((tmp, MOUNT_POINT)))  # found before its repair chmod
            return
        if tmp_fd is None:
            failures.append(_Failure((tmp, IDENTITY_CHANGED)))
            return
        try:
            if _mounted_apart(tmp_fd, parent_fd):
                failures.append(_Failure((tmp, MOUNT_POINT)))  # a mount at the round or its tmp: nothing in it is cleared
                return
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


def registered_lanes(round_fd, round_path, warnings):
    """Lane names registered by a begin --lane call inside this round.

    A marker is one regular file named .pact-review-lane-<lane>; a symlinked or
    non-regular marker is skipped and reported, never followed.
    """
    lanes = []
    try:
        entries = os.scandir(round_fd)
    except OSError as exc:
        inspect_warning(round_path, exc, warnings)
        return lanes
    with entries:
        for entry in entries:
            if not entry.name.startswith(LANE_MARKER_PREFIX):
                continue
            marker = os.path.join(round_path, entry.name)
            lane = entry.name[len(LANE_MARKER_PREFIX):]
            if (
                lane == "tmp"
                or not LANE_RE.fullmatch(lane)
                or len(os.fsencode(lane)) > LANE_MAX_BYTES
            ):
                warnings.append(
                    f"review-scratch: warning: skipped lane marker {quoted(marker)}: "
                    "invalid lane name"
                )
                continue
            try:
                st = os.stat(entry.name, dir_fd=round_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError as exc:
                inspect_warning(marker, exc, warnings)
                continue
            if not stat.S_ISREG(st.st_mode):
                warnings.append(
                    f"review-scratch: warning: skipped lane marker {quoted(marker)}: "
                    "not a regular file"
                )
                continue
            lanes.append(lane)
    return lanes


def _clear_lane_tmps_once(round_path, failures, warnings, parent_fd, name, seen):
    """Empty <round>/<registered lane>/tmp for the lanes registered in the round.

    Only a lane with a begin-written marker is cleared, so a cold reviewer's
    clone (a direct child of the round) keeps its own tmp/; the round's own tmp
    is handled by clear_tmp. The round is opened as name relative to parent_fd,
    so a retargeted --root cannot redirect it. seen maps "." (the round), each
    lane and each "<lane>/tmp" to the (st_dev, st_ino) first opened under it,
    by this pass or by clear_tmp sharing the same seen: one other than the
    first records IDENTITY_CHANGED, checked before the permission repair of a
    directory that cannot be opened, and is kept with its contents; see
    open_dir_at for the window in which its mode can still change.
    """
    try:
        round_fd = _reopen_dir_at(parent_fd, name, seen, os.curdir, mount_ref=parent_fd)
    except FileNotFoundError:
        return
    except OSError as exc:
        inspect_warning(round_path, exc, warnings)
        return
    except _MountApart:
        failures.append(_Failure((round_path, MOUNT_POINT)))  # found before its repair chmod
        return
    if round_fd is None:
        failures.append(_Failure((round_path, IDENTITY_CHANGED)))
        return
    try:
        for lane in registered_lanes(round_fd, round_path, warnings):
            lane_path = os.path.join(round_path, lane)
            try:
                lane_fd = _reopen_dir_at(round_fd, lane, seen, lane, mount_ref=parent_fd)
            except FileNotFoundError:
                continue
            except _MountApart:
                failures.append(_Failure((lane_path, MOUNT_POINT)))  # found before its repair chmod
                continue
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    # A registered lane swapped for a link or a plain file:
                    # report it, as the symlinked-tmp branch above does, and
                    # never follow it. lstat decides the reason because
                    # O_DIRECTORY on a symlink reports ENOTDIR on Linux.
                    try:
                        lane_st = os.stat(
                            lane, dir_fd=round_fd, follow_symlinks=False
                        )
                    except OSError:
                        lane_st = None
                    if lane_st is not None and stat.S_ISLNK(lane_st.st_mode):
                        reason = "symlink"
                    else:
                        reason = "not a directory"
                    warnings.append(
                        f"review-scratch: warning: skipped {quoted(lane_path)}: {reason}"
                    )
                    continue
                inspect_warning(lane_path, exc, warnings)
                continue
            if lane_fd is None:
                failures.append(_Failure((lane_path, IDENTITY_CHANGED)))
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
                        f"{quoted(os.path.join(lane_path, 'tmp'))}: symlink"
                    )
                    continue
                if not stat.S_ISDIR(lane_tmp_st.st_mode):
                    continue
                try:
                    lane_tmp_fd = _reopen_dir_at(
                        lane_fd, "tmp", seen, os.path.join(lane, "tmp"), mount_ref=parent_fd
                    )
                except _MountApart:
                    # Found before its repair chmod: nothing in it is touched.
                    failures.append(_Failure((os.path.join(lane_path, "tmp"), MOUNT_POINT)))
                    continue
                except OSError as exc:
                    inspect_warning(os.path.join(lane_path, "tmp"), exc, warnings)
                    continue
                if lane_tmp_fd is None:
                    failures.append(
                        _Failure((os.path.join(lane_path, "tmp"), IDENTITY_CHANGED))
                    )
                    continue
                try:
                    if _mounted_apart(lane_tmp_fd, parent_fd):
                        # A mount at the round, the lane or its tmp: nothing in it is cleared.
                        failures.append(_Failure((os.path.join(lane_path, "tmp"), MOUNT_POINT)))
                        continue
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
                except OSError as exc:
                    inspect_warning(os.path.join(lane_path, "tmp"), exc, warnings)
                finally:
                    os.close(lane_tmp_fd)
            finally:
                os.close(lane_fd)
    finally:
        os.close(round_fd)


def _clear_retrying(clear_once, round_path, failures, warnings, parent_fd, name, seen):
    """Run clear_once, retrying once with the retry's failures replaced; a warning the
    first try gave is not repeated. When a try raises, the failures of every try so far
    are kept, each path once."""
    start = len(warnings)
    earlier = []
    for attempt in range(2):
        attempt_failures = []
        tried = len(warnings)
        try:
            clear_once(round_path, attempt_failures, warnings, parent_fd, name, seen=seen)
        except Exception:
            failures.extend(dict([*earlier, *attempt_failures]).items())
            raise
        finally:
            warnings[tried:] = [item for item in warnings[tried:] if item not in warnings[start:tried]]
        if not attempt_failures:
            return
        if attempt == 1 or _identity_changed(attempt_failures):
            failures.extend(attempt_failures)
            return
        earlier = attempt_failures


def clear_tmp(round_path, failures, warnings, parent_fd, name, seen):
    """Clear a retained round's tmp (see _clear_retrying). seen is the round's
    first-open record, shared with clear_lane_tmps."""
    _clear_retrying(_clear_tmp_once, round_path, failures, warnings, parent_fd, name, seen)


def clear_lane_tmps(round_path, failures, warnings, parent_fd, name, seen):
    """Clear retained lane tmps (see _clear_retrying). seen is the round's first-open
    record, shared with clear_tmp."""
    _clear_retrying(_clear_lane_tmps_once, round_path, failures, warnings, parent_fd, name, seen)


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


def _escape_unprintable(char):
    """The JSON \\uXXXX escape of one character, a surrogate pair above the BMP."""
    code = ord(char)
    if code > 0xFFFF:
        code -= 0x10000
        return f"\\u{0xD800 + (code >> 10):04x}\\u{0xDC00 + (code & 0x3FF):04x}"
    return f"\\u{code:04x}"


def quoted(text):
    """Text JSON-quoted for one stderr line: a name from inside a root can hold any
    character, and a newline in it must not start a line of its own.

    Every character str.isprintable() rejects is written as a JSON escape: \\n,
    \\t, \\r, \\b and \\f as json.dumps writes them, \\uXXXX for any other. So a
    Unicode line separator (NEL, U+2028, U+2029) cannot split the line and a
    direction override cannot reorder it; printable non-ASCII stays readable.
    json.loads returns the original text for every path or argument the OS can
    yield, since os.fsdecode maps an undecodable byte only to U+DC80-U+DCFF. A
    lone high surrogate directly followed by a lone low one, which no such text
    holds, reads back as the one character that pair encodes.
    """
    return "".join(
        char if char.isprintable() else _escape_unprintable(char)
        for char in json.dumps(text, ensure_ascii=False)
    )


def format_failures(failures):
    return "".join(f"; failed={quoted(path)}: {quoted(error)}" for path, error in failures)


def label_list(paths):
    return ",".join(os.path.basename(path) for path in paths) or "-"


def write_exit3(message, warnings, failures, root_real, root_st):
    """An exit-3 refusal still reports collected warnings and failed= leftovers, and
    says when the root has left its name."""
    sys.stderr.write(f"{message}{format_failures(failures)}\n")
    place = _root_at_name(root_real, root_st)
    if place != "here":
        sys.stderr.write(_moved_root_warning(root_real, place, "begin command") + "\n")
    for warning in warnings:
        sys.stderr.write(warning + "\n")


def rmdir_root(root_real, root_st, progress):
    """rmdir the emptied root through its parent's descriptor, checking dev/ino.

    Returns (failures, gone): gone is True when nothing is at the name any more
    (another session's sweep moved the root aside), so nothing was removed.
    Clears progress.left_root as soon as the root is removed, so an exit 5 on any
    later error, the close here included, says nothing of it.
    """
    name = os.path.basename(root_real)
    try:
        parent_fd = os.open(os.path.dirname(root_real), os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        return [(root_real, f"{type(exc).__name__}: {_error_text(exc)}")], False
    try:
        try:
            st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return [], True
        if (st.st_dev, st.st_ino) != (root_st.st_dev, root_st.st_ino):
            return [(root_real, "root changed before removal")], False
        try:
            os.rmdir(name, dir_fd=parent_fd)
        except FileNotFoundError:
            return [], True  # moved aside since the stat
        progress.left_root = None
    except OSError as exc:
        return [(root_real, f"{type(exc).__name__}: {_error_text(exc)}")], False
    finally:
        os.close(parent_fd)
    return [], False


def _moved_root_warning(root_real, place, run="prune"):
    """prune's (or, by run, end's or begin's) line for a root found "gone" or "replaced" with what
    it left or kept in it."""
    if place == "gone":
        return (
            f"review-scratch: warning: root {quoted(root_real)} was moved aside or removed during the {run}"
            f" with what this {run} left in it; if a sweep moved it aside, that sweep can delete it at "
            "any moment, kept rounds included"
        )
    return (
        f"review-scratch: warning: root {quoted(root_real)} was replaced during the {run}: another "
        f"directory or file is at that name now, so anything this {run} left is no longer at that "
        "path; if a sweep moved the root aside, that sweep can delete it at any moment, kept "
        "rounds included"
    )


def _root_at_name(root_real, root_st):
    """Whether root_real still names the directory root_st describes: "here",
    "gone" (nothing is there: a sweep moved the root aside, or a command removed it) or "replaced". An
    error reads as "here", since nothing shows the root left."""
    try:
        st = os.lstat(root_real)
    except FileNotFoundError:
        return "gone"
    except OSError:
        return "here"
    return "here" if (st.st_dev, st.st_ino) == (root_st.st_dev, root_st.st_ino) else "replaced"


def look_at_left_root(root_real, root_st):
    """prune --keep 0's look at a root it leaves, taken again when an exit 5 stops it
    before its line on the root is printed: (place, entries), where place is
    _root_at_name's answer and entries lists every (name, lstat) in the root,
    sorted by name, with None for the lstat of one that cannot be read. entries is
    None when the root is not at its name or cannot be listed, so an unreadable root
    never reads as an empty one."""
    try:
        fd = os.open(root_real, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return _root_at_name(root_real, root_st), None
    try:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != (root_st.st_dev, root_st.st_ino):
            return "replaced", None
        entries = []
        with os.scandir(fd) as found:
            for entry in found:
                try:
                    entries.append((entry.name, entry.stat(follow_symlinks=False)))
                except FileNotFoundError:
                    continue
                except OSError:
                    entries.append((entry.name, None))
    except OSError:
        return "here", None
    finally:
        with contextlib.suppress(OSError):  # the answer stands
            os.close(fd)
    return "here", sorted(entries, key=lambda item: item[0])


def _left_on_other_mount(fd, root_real):
    """Why a sweep keeps the root open at fd for its mount, as _SweepCandidate._identity judges
    it: another mount than its parent's, or a lasting error reading either; None otherwise."""
    parent_fd = os.open(os.path.dirname(root_real), os.O_RDONLY | os.O_DIRECTORY)
    try:
        return MOUNT_ROOT_REASON if _other_mount(fd, parent_fd, [MOUNT_UNREAD]) else None
    except OSError as exc:
        return None if _judged_again(exc) else f"cannot judge: {quoted(root_real)}: {_error_text(exc)}"
    finally:
        with contextlib.suppress(OSError):  # the answer stands
            os.close(parent_fd)


def left_root_warning(root_real, entries):
    """What a later sweep does to a root prune --keep 0 leaves holding entries, as
    look_at_left_root gives them; when it could not read them all, the line says so
    and only that a sweep may remove the root. The sweep keeps a
    root not named SWEEP_ROOT_RE, that _candidate_unsafe refuses, on another mount
    (_left_on_other_mount), or whose marker does not name it; it selects any other
    by its marker or, with no marker, by an rNN directory or by being empty."""
    if not SWEEP_ROOT_RE.fullmatch(os.path.basename(root_real)):
        unsafe = UNSWEPT_NAME_REASON
    else:
        try:
            unsafe = _candidate_unsafe(os.lstat(root_real), os.stat(os.path.dirname(root_real)).st_dev)
            if unsafe is None:
                fd = os.open(root_real, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    unsafe = _left_on_other_mount(fd, root_real)
                    found = None if unsafe else read_session_marker_at(fd, root_real, owned=True)
                finally:
                    with contextlib.suppress(OSError):  # the answer stands
                        os.close(fd)
                if found is not None and found != os.path.basename(root_real)[len(ROOT_PREFIX):]:
                    unsafe = MARKER_MISMATCH_REASON
        except Refusal as exc:
            unsafe = None if _judged_again(exc) else f"{MARKER_REFUSED_PREFIX}{exc}"
        except OSError:
            unsafe = None
    if unsafe == "group/other-accessible":
        unsafe += ", until a begin of this session makes it private"
    if unsafe is not None:
        return (
            f"review-scratch: warning: a later sweep keeps root {quoted(root_real)} without judging it: {unsafe}; "
            "remove it by hand once what it holds is no longer needed"
        )
    if entries is None or any(st is None for _, st in entries):
        return (
            f"review-scratch: warning: prune could not read everything in root {quoted(root_real)}, so its look was "
            "incomplete: a later sweep may remove that root with everything in it once it is idle past the orphan "
            "age, so move what you want to keep to a place outside it first"
        )
    if not entries or any(
        name == SESSION_MARKER or (ROUND_RE.fullmatch(name) and stat.S_ISDIR(st.st_mode)) for name, st in entries
    ):
        return (
            f"review-scratch: warning: a later sweep can remove root {quoted(root_real)} with everything in it "
            "once it is idle past the orphan age, so move what you want to keep to a place outside it"
        )
    return (
        f"review-scratch: warning: root {quoted(root_real)} has no session marker, so a later sweep keeps it "
        "until this session marks it again (begin, end and a prune with --keep above 0 re-create the marker); "
        "remove it by hand once what it holds is no longer needed"
    )


def _leftover_active(st):
    """A leftover belongs to a running sweeper while it changed (mtime or ctime)
    within LEFTOVER_ACTIVE_SECONDS, which a running sweeper's stamps keep it under,
    and is dated at most FUTURE_SLACK_SECONDS ahead (a clock set back says nothing).
    Its PID is not read: a sweeper in another PID namespace would look dead."""
    changed = max(st.st_mtime, st.st_ctime)
    now = _now()
    return now - changed < LEFTOVER_ACTIVE_SECONDS and changed <= now + FUTURE_SLACK_SECONDS


def _has_round_dir(fd):
    """True when a direct child is an rNN directory, the helper's own structure."""
    with os.scandir(fd) as entries:
        return any(
            ROUND_RE.fullmatch(entry.name) and entry.is_dir(follow_symlinks=False)
            for entry in entries
        )


def _is_empty_dir(fd):
    """True when the directory open at fd has no entries."""
    with os.scandir(fd) as entries:
        return next(entries, None) is None


def check_sweep_parent_arg(parent):
    """The --parent argument check, with no disk access: absolute, no '..'."""
    if not os.path.isabs(parent) or ".." in parent.split(os.sep):
        raise UsageError(f"sweep parent must be an absolute path without '..': {quoted(parent)}")


def open_sweep_parent(parent):
    """Open the directory the sweep scans and gate it (owner and sticky/private).

    A symlinked parent is followed on purpose (macOS /tmp), as validate_root
    allows; every later step is relative to the returned descriptor.
    """
    check_sweep_parent_arg(parent)
    display = os.path.normpath(parent)
    try:
        fd = os.open(display, os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        raise SweepParentRefusal(f"cannot open sweep parent {quoted(display)}: {_error_text(exc)}") from exc
    try:
        st = os.fstat(fd)
    except OSError as exc:
        os.close(fd)
        raise SweepParentRefusal(f"cannot open sweep parent {quoted(display)}: {_error_text(exc)}") from exc
    owner_ok = st.st_uid in (0, os.geteuid())
    mode_ok = bool(st.st_mode & stat.S_ISVTX) or (st.st_mode & 0o022) == 0
    if not (owner_ok and mode_ok):
        os.close(fd)
        raise SweepParentRefusal(
            "sweep parent must be owned by root or the current user and be sticky "
            f"or not group/other-writable: {quoted(display)}"
        )
    return fd, display


def _not_a_directory_warning(path):
    """The warning scan_rounds writes for a round-named non-directory; cmd_prune matches it."""
    return f"review-scratch: warning: skipped {quoted(path)}: not a directory"


def judge_liveness_fd(root_fd, display, now, threshold_s, deadline=None,
                      entry_cap=True, touch=None, facts=None):
    """Judge a pinned candidate; see _judge_walk.

    When facts holds "walk_on" (a callable taking the entries counted so far)
    and it returns true at the first fresh entry, the walk goes on for up to
    WALK_ON_LIMIT more entries so facts["newest_dated"] covers the entries it
    reached; the verdict stays fresh whatever stops that walk.
    """
    verdict = _judge_walk(root_fd, display, now, threshold_s, deadline, entry_cap, touch,
                          facts)
    if facts is not None and "first" in facts:
        return facts["first"]
    return verdict


def _error_verdict(exc):
    """The walk verdict for an OSError: "error" (judged again) for a transient or
    race errno, "persistent-error" (the by-hand advice, lasting) for any other."""
    return "error" if _judged_again(exc) else "persistent-error"


def _judged_again(exc):
    """True for an errno a later sweep judges again rather than keeping for good: a
    transient one, or a race with a change to the tree (WALK_RACE_ERRNOS). The walk
    and every check of a root or aside before it share this rule; exc may be the
    Refusal of a marker that could not be read."""
    return exc.errno in TRANSIENT_ERRNOS or exc.errno in WALK_RACE_ERRNOS


def _judge_walk(root_fd, display, now, threshold_s, deadline, entry_cap, touch, facts):
    """Judge a pinned candidate: ("fresh"|"stale"|"no-evidence"|"entry-limit"|"walk-limit"|"mount-point"|"unreadable"|"error"|"persistent-error"|"budget", detail).

    What counts is in HELP_SWEEP: files and directories below the candidate.
    Each directory's entries are judged before its subdirectories, and the walk
    returns at the first fresh one unless facts' "walk_on" goes on (see
    judge_liveness_fd). Freshness is judged against now; an entry is ahead
    when it is dated over 1 h past a clock read after its stat. A file is dated
    by the later of its mtime and ctime (the root's own marker, when it has a
    second link, by its mtime), a searchable subdirectory (any x bit) by its mtime,
    and one with no x bit by the later of its mtime and ctime. A subdirectory that cannot be read gives
    "unreadable" when it is searchable; a vanished entry is skipped. A walk that ends with no other
    verdict, found no fresh entry, and skipped one dated over 1 h ahead gives
    no-evidence with FUTURE_DETAIL, however old its other entries are. With a
    deadline (a _monotonic() value) a walk still running stops with "budget". With
    entry_cap a walk past WALK_LIMIT entries stops with "entry-limit"; one past
    WALK_DEPTH_LIMIT directories deep always stops with "walk-limit". touch, when
    given, is called at most once per STAMP_EVERY_SECONDS, checked every CLOCK_EVERY_ENTRIES
    entries and before each subdirectory the walk enters (the re-check stamps its
    aside with it); apart from that it makes no mutation. Any other OSError
    keeps the root: "error" for a transient or race errno (_error_verdict), else
    "persistent-error". facts, when given, receives "newest_dated"
    (the newest counted entry the walk reached).
    """
    stack = []
    current = display
    counted = False
    future = False  # an entry was skipped only for a time over 1 h ahead
    visited = 0
    touched = _monotonic()

    def out_of_time():
        return deadline is not None and _monotonic() >= deadline

    def fresh(child):
        """The fresh verdict, or None when the walk goes on (see judge_liveness_fd)."""
        if facts is not None:
            if "first" in facts:
                return None
            walk_on = facts.get("walk_on")
            if walk_on is not None and walk_on(visited):
                facts["first"] = ("fresh", child)
                facts["first_at"] = visited
                return None
        return ("fresh", child)

    def counted_at(mtime):
        if facts is not None:
            facts["newest_dated"] = max(facts.get("newest_dated", mtime), mtime)

    def maybe_touch():
        nonlocal touched
        if touch is not None and _monotonic() - touched >= STAMP_EVERY_SECONDS:
            touch()
            touched = _monotonic()

    try:
        root_dev = os.fstat(root_fd).st_dev
        root_mount = [MOUNT_UNREAD]  # read at the first child, and again after a failed read

        def scan(fd, path):
            """Judge fd's non-directories; return (verdict, []) or (None, subdirs)."""
            nonlocal counted, future, visited, current
            subdirs = []
            with os.scandir(fd) as entries:
                for entry in entries:
                    child = os.path.join(path, entry.name)
                    current = child
                    visited += 1
                    if facts is not None and "first" in facts and (
                        visited - facts["first_at"] > WALK_ON_LIMIT
                    ):
                        return facts["first"], []
                    if entry_cap and visited > WALK_LIMIT:
                        return ("entry-limit", child), []
                    if visited % CLOCK_EVERY_ENTRIES == 0:
                        if out_of_time():
                            return ("budget", child), []
                        maybe_touch()
                    try:
                        st = os.stat(entry.name, dir_fd=fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # removed between the listing and the stat
                    if stat.S_ISDIR(st.st_mode):
                        if st.st_dev != root_dev:
                            return ("mount-point", f"mount point at {quoted(child)}"), []
                        subdirs.append((entry.name, child, st))
                        # A searchable directory is walked, so its mtime shows every change in
                        # it; only an unsearchable one is dated by its ctime too (see below).
                        dated = st.st_mtime if st.st_mode & 0o111 else max(st.st_mtime, st.st_ctime)
                        # A clock read after the stat, so a long walk reads no live entry as ahead.
                        if dated > _now() + FUTURE_SLACK_SECONDS:
                            future = True
                            continue
                        counted_at(dated)
                        if dated >= now - threshold_s:
                            verdict = fresh(child)
                            if verdict:
                                return verdict, []
                        counted = True
                        continue
                    linked = st.st_nlink > 1
                    if linked and not (
                        fd == root_fd and entry.name == SESSION_MARKER and stat.S_ISREG(st.st_mode)
                    ):
                        continue
                    # A heartbeat sets the marker's mtime; making or removing a link moves only its ctime.
                    dated = st.st_mtime if linked else max(st.st_mtime, st.st_ctime)
                    if dated > _now() + FUTURE_SLACK_SECONDS:
                        future = True
                        continue
                    counted_at(dated)
                    if dated >= now - threshold_s:
                        verdict = fresh(child)
                        if verdict:
                            return verdict, []
                    if not linked:  # a linked marker's heartbeat keeps the root; an old one is no date to delete it by
                        counted = True
            return None, subdirs

        verdict, subdirs = scan(root_fd, display)
        if verdict:
            return verdict
        stack.append((root_fd, iter(subdirs), False))
        while stack:
            fd, subdirs, owned = stack[-1]
            item = next(subdirs, None)
            if item is None:
                stack.pop()
                if owned:
                    os.close(fd)
                continue
            name, child, dir_st = item
            current = child
            if out_of_time():
                return ("budget", child)
            maybe_touch()  # entering empty or unreadable directories adds no entries
            if len(stack) > WALK_DEPTH_LIMIT:
                return ("walk-limit", f"deeper than {WALK_DEPTH_LIMIT} directories at {quoted(child)}")
            try:
                child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                continue  # removed after its parent was listed
            except PermissionError:
                child_fd = None
            if child_fd is not None:
                try:
                    other_mount = _other_mount(child_fd, root_fd, root_mount)
                except OSError:
                    os.close(child_fd)  # judged as this walk error, never as the same mount
                    raise
                if other_mount:
                    os.close(child_fd)  # a same-device bind mount (Linux); another device is caught above
                    return ("mount-point", f"mount point at {quoted(child)}")
            if child_fd is not None:
                stack.append((child_fd, iter(()), True))  # owned from here, so finally closes it
                try:
                    verdict, child_subdirs = scan(child_fd, child)
                except PermissionError:
                    stack.pop()
                    os.close(child_fd)
                else:
                    if verdict:
                        return verdict
                    stack[-1] = (child_fd, iter(child_subdirs), True)
                    continue
            if dir_st.st_mode & 0o111:
                if facts is not None:  # its record lapses once this directory changes
                    facts["unreadable"] = {
                        "path": child[len(display) + 1:], "dev": dir_st.st_dev, "ino": dir_st.st_ino,
                        "ctime_ns": dir_st.st_ctime_ns,
                    }
                # An unreadable directory gives no age to trust: keep the candidate. A
                # leftover aside too: a root in which this walk finds one is never moved aside,
                # so a live session made it after the move, or it lay below a directory no one
                # could search, which a delete made searchable before it stopped.
                return ("unreadable", f"unreadable directory {quoted(child)}")
            # No one may search it, so nothing below it can be created or changed through a
            # path, and making it searchable again is a chmod that sets its ctime: the later
            # of its mtime and ctime bounds every such write. This is the only directory
            # below the candidate whose ctime is read: a searchable one is walked, so its
            # mtime and its entries show every write below it, while its ctime also moves
            # with a chmod or a tool that restores times (systemd-tmpfiles after cleaning
            # /tmp, or a delete of ours that stopped after its fchmod), which is no
            # activity. Not covered: a process holding a descriptor or cwd below it can
            # still write there without changing either time. Accepted because a live
            # session would have to do nothing else for the whole orphan age, with no marker
            # heartbeat. Also not covered: a privileged writer (CAP_DAC_OVERRIDE) that
            # ignores the missing x bit, and a bind mount of one of its subdirectories made
            # elsewhere, whose writes land below it through the other path. Accepted because
            # both need deliberate privileged action on another session's scratch, which a
            # helper-made root never invites. The scan of its parent already counted it by
            # that time (or set future), so it is skipped here.
            continue
    except OSError as exc:
        return (_error_verdict(exc), f"{quoted(current)}: {_error_text(exc)}")
    except MemoryError:
        # Transient: kept unrecorded, and a later sweep judges it again.
        return ("error", f"{quoted(current)}: MemoryError: out of memory")
    finally:
        for fd, _, owned in stack:
            if owned:
                with contextlib.suppress(OSError):  # the answer stands
                    os.close(fd)
    if counted and not future:
        return ("stale", "")
    # An entry dated over 1 h ahead may be live: it keeps the root whatever else is old.
    return ("no-evidence", FUTURE_DETAIL if future else "")


def remove_pinned_tree(parent_fd, name, fd, display, warnings, touch=None, left_marked=None):
    """Delete a pinned directory: clear through fd, then rmdir name if dev/ino match.

    Owns fd and closes it, on Darwin before the rmdir (EBUSY on an open directory
    there); the caller never closes it again. touch and left_marked are passed to clear_dir_fd.

    The session marker goes last, and only once everything else is gone: a
    failed delete keeps it, so the sweep can rename the remainder back. A child
    on another device or (Linux) mount counts as a failed entry ('mount point'), so it keeps it.

    With touch, name must still hold the pinned directory before each try,
    before and after each touch, before each fchmod, rmdir, top-level unlink
    and unlink of a link or file found in place of a listed directory, before
    the first unlink below the top level and again after every
    GUARD_EVERY_UNLINKS of those, and
    before the second pass and before the marker; when it does not
    (a begin renamed it back to its root while this delete was stopped), the
    delete stops and returns one ASIDE_MOVED failure; when name cannot be
    checked, it stops and returns that error after the failures that led to the
    pass it stopped in. With touch, a name found free once the tree is emptied,
    at the final check or at the rmdir,
    returns one ASIDE_MOVED failure while fd's directory still has a link (a
    begin renamed it back, or it was moved), else nothing (another sweeper
    removed it); this is decided before fd is closed, so its inode is not reused.
    At Darwin's rmdir fd is closed already, so there it is always ASIDE_MOVED.
    A name found holding any other entry (a directory, file or link) at the final
    check, once the tree is emptied and the marker gone, returns one
    IDENTITY_CHANGED failure (exit 4), not ASIDE_MOVED: nothing of the judged
    directory is left to keep where it now is, and the entry now at the name was
    never judged, so it is kept and named as a failed delete, as for any delete
    whose emptied directory's name was taken.

    The window left: a delete resumed after that rename removes, before a check
    stops it, the one entry it had just checked (an empty directory, or a
    top-level entry such as the marker) or up to GUARD_EVERY_UNLINKS files of
    the directory it was emptying, or gives the one directory it was entering
    the owner permissions it lacks.
    """
    failures = []
    pinned_id = []  # (st_dev, st_ino) of fd, set only when touch is given

    def guard():
        if not pinned_id:
            return
        try:
            now_st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            raise _AsideMoved(name) from None
        except OSError as exc:
            raise _AsideMoved(name, exc) from None
        if (now_st.st_dev, now_st.st_ino) != pinned_id[0]:
            raise _AsideMoved(name)

    def guarded_touch():
        guard()
        if touch is not None:
            touch()
        guard()

    def name_gone():
        if not pinned_id:
            return []
        try:
            held = fd is None or os.fstat(fd).st_nlink > 0
        except OSError as exc:
            return [_failure(display, exc)]
        return [_Failure((display, ASIDE_MOVED))] if held else []

    walk_touch = None if touch is None else guarded_touch
    walk_guard = None if touch is None else guard
    previous = []  # the failed first pass, when the retry stops at a check
    try:
        try:
            if touch is not None:
                first = os.fstat(fd)
                pinned_id.append((first.st_dev, first.st_ino))
                guard()
            for _ in range(2):
                previous, failures = failures, []
                try:
                    guard()  # the retry too: never a mode change on a root taken back
                    os.fchmod(fd, 0o700)
                    clear_dir_fd(
                        fd, display, failures, warnings, walk_touch, keep=SESSION_MARKER,
                        guard=walk_guard, mount_fails=True, rounds="children", left_marked=left_marked,
                    )
                    if not failures:
                        guard()
                        # Entries made since the first pass go first; the marker only once none failed.
                        clear_dir_fd(
                            fd, display, failures, warnings, walk_touch, keep=SESSION_MARKER,
                            guard=walk_guard, mount_fails=True, rounds="children", left_marked=left_marked,
                        )
                    if not failures:
                        guard()
                        try:
                            os.unlink(SESSION_MARKER, dir_fd=fd)
                        except FileNotFoundError:
                            pass
                        except OSError as exc:
                            failures.append(_failure(os.path.join(display, SESSION_MARKER), exc))
                except OSError as exc:
                    failures.append(_failure(display, exc))
                if not failures or _identity_changed(failures):
                    break
            pinned = os.fstat(fd)
        except OSError as exc:
            failures.append(_failure(display, exc))
            pinned = None
        except _AsideMoved as moved:
            if moved.error is None:
                failures = [_Failure((display, ASIDE_MOVED))]
            else:
                failures = (failures or previous) + [_failure(display, moved.error)]
            pinned = None
        if failures or pinned is None:
            return failures
        try:
            st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return name_gone()
        except OSError as exc:
            return [_failure(display, exc)]
        if (st.st_dev, st.st_ino) != (pinned.st_dev, pinned.st_ino):
            return [_Failure((display, IDENTITY_CHANGED))]
        if sys.platform == "darwin":
            closing, fd = fd, None  # before the close: a failing one is not repeated below
            os.close(closing)
        try:
            os.rmdir(name, dir_fd=parent_fd)
        except FileNotFoundError:
            return name_gone()
        except OSError as exc:
            return [_failure(display, exc)]
        return []
    finally:
        if fd is not None:
            with contextlib.suppress(OSError):  # what was deleted, or failed, stands
                os.close(fd)


RENAME_NOREPLACE = 1  # Linux renameat2 flag
RENAME_EXCL = 0x4  # macOS renameatx_np flag
# errnos meaning the call or its flag is unsupported here; the rename-back falls back.
NOREPLACE_UNSUPPORTED = frozenset(
    code
    for code in (getattr(errno, name, None) for name in ("ENOSYS", "EINVAL", "ENOTSUP", "EOPNOTSUPP"))
    if code is not None
)
_noreplace_call = []  # filled once: [callable or None]


def _native_noreplace():
    """libc's dir_fd-relative no-replace rename as (fn, flag), or None where absent."""
    if not _noreplace_call:
        found = None
        try:
            import ctypes

            libc = ctypes.CDLL(None, use_errno=True)
            if sys.platform.startswith("linux"):
                fn, flag = libc.renameat2, RENAME_NOREPLACE
            elif sys.platform == "darwin":
                fn, flag = libc.renameatx_np, RENAME_EXCL
            else:
                fn, flag = None, 0
            if fn is not None:
                fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
                fn.restype = ctypes.c_int
                found = (fn, flag)
        except (ImportError, OSError, AttributeError):
            found = None
        _noreplace_call.append(found)
    return _noreplace_call[0]


def _rename_noreplace_at(src, dst, dir_fd):
    """Rename src to dst under dir_fd without replacing dst.

    Returns True when done, False when no native call exists or the call or its
    flag is unsupported (NOREPLACE_UNSUPPORTED), so the caller falls back; raises FileExistsError
    when dst exists and OSError for any other failure.
    """
    native = _native_noreplace()
    if native is None:
        return False
    import ctypes

    fn, flag = native
    if fn(dir_fd, os.fsencode(src), dir_fd, os.fsencode(dst), flag) == 0:
        return True
    err = ctypes.get_errno()
    if err in NOREPLACE_UNSUPPORTED:
        return False
    raise OSError(err, os.strerror(err), dst)


def _entry_at(dir_fd, name):
    """What is at name, not followed: "directory", "other" (a file or a symlink),
    None when the name is free, or the error when it cannot be inspected."""
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return exc
    return "directory" if stat.S_ISDIR(st.st_mode) else "other"


def fresh_root_warning(deleted, path, kind, present=True):
    """The sweep's warning for an aside it deleted while its original name was
    taken again: by a fresh root (kind "directory") or by anything else, or could
    not be inspected (kind is the error). deleted is the name the sweep found it
    under (path itself for a root it moved aside). present is False when only the
    check before the delete saw the entry."""
    # A root moved aside by this sweep is named by its own path, which the new entry now holds.
    what = f"the earlier root at {quoted(deleted)}" if deleted == path else quoted(deleted)
    head = f"review-scratch: warning: sweep deleted {what}, judged idle past the orphan age"
    if kind == "directory":
        made = "has made" if present else "had made"
        return (
            f"{head}, while its session {made} a fresh root at {quoted(path)}; "
            f"that session's earlier rounds are lost"
        )
    if isinstance(kind, OSError):
        return (
            f"{head}, while the name {quoted(path)} could not be inspected: {_error_text(kind)}; "
            f"if its session made a fresh root there, that session's earlier rounds are lost"
        )
    return f"{head}, while a non-directory entry {'is' if present else 'was'} at {quoted(path)}"


def _name_taken_at(dir_fd, name):
    """Whether anything is at name; an error reads as taken, since it does not show the name free."""
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _restore_undeleted_aside(parent_fd, aside, aside_display, tag, fst):
    """Rename an aside whose delete failed back to pact-review-TAG, never
    replacing anything at that name (where no native no-replace rename exists
    (renameat2 on Linux, renameatx_np on macOS), or the filesystem refuses it
    (ENOSYS, EINVAL, ENOTSUP or EOPNOTSUPP), it checks that name and then
    renames, so an empty directory made there between the two is replaced); the
    restored path, or None when it stays aside.

    Only when its own marker still names TAG (the rule a live leftover's rename
    back follows): a remainder without one would no longer be a sweep candidate
    at the root's name, so it stays aside, where a later sweep can finish it.
    """
    target = ROOT_PREFIX + tag
    try:
        fd = os.open(aside, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != (fst.st_dev, fst.st_ino):
            return None
        if read_session_marker_at(fd, aside_display, owned=True) != tag:
            return None
    except (OSError, Refusal):
        return None
    finally:
        with contextlib.suppress(OSError):  # the answer stands
            os.close(fd)
    try:
        if not _rename_noreplace_at(aside, target, parent_fd):
            if _name_taken_at(parent_fd, target):
                return None
            os.rename(aside, target, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    except OSError:
        return None
    return os.path.join(os.path.dirname(aside_display), target)


def _candidate_unsafe(st, parent_dev):
    if stat.S_ISLNK(st.st_mode):
        return "symlink"
    if not stat.S_ISDIR(st.st_mode):
        return "not a directory"
    if st.st_uid != os.geteuid():
        return "foreign owner"
    if st.st_mode & 0o022:
        return "group/other-writable"
    if st.st_mode & 0o077:
        return "group/other-accessible"  # prune calls such a root shared, so its marker can outlive late entries
    if st.st_dev != parent_dev:
        return "other device"
    return None


def _open_own_root(parent_fd, own_session, parent_dev):
    """The sweeper's own root under the parent, pinned; None when absent or unsafe."""
    try:
        fd = os.open(
            ROOT_PREFIX + own_session,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            dir_fd=parent_fd,
        )
    except OSError:
        return None
    try:
        unsafe = _candidate_unsafe(os.fstat(fd), parent_dev)
    except OSError:
        unsafe = "unreadable"
    if unsafe is not None:
        os.close(fd)
        return None
    return fd


def _read_sweep_cache_bytes(own_fd):
    """The cache file's raw bytes, or None when it is missing, unreadable, not a
    regular file, another user's or oversized. Raises an OSError of TRANSIENT_ERRNOS:
    the file may be intact."""
    try:
        fd = os.open(SWEEP_CACHE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=own_fd)
    except OSError as exc:
        if exc.errno in TRANSIENT_ERRNOS:
            raise
        return None
    try:
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.geteuid()
            or st.st_size > SWEEP_CACHE_MAX_BYTES
        ):
            return None
        return os.read(fd, SWEEP_CACHE_MAX_BYTES + 1)
    except OSError as exc:
        if exc.errno in TRANSIENT_ERRNOS:
            raise
        return None
    finally:
        with contextlib.suppress(OSError):  # the answer stands
            os.close(fd)


def _read_sweep_cache(own_fd, pdisp):
    """The roots an earlier sweep kept unjudged: {name: record}; {} on any doubt.

    The record lives in the sweeper's OWN root, never in the judged root, whose
    times it would refresh. A missing, foreign, oversized or malformed file
    reads as empty, so the sweep walks as if there were no cache. A record whose
    session root is not a root name directly in the directory holding own_fd's
    root, the open sweep parent (compared by device and inode, so any spelling of
    that directory matches), is dropped; a kept one names its root under pdisp,
    the parent as displayed. A passing error is raised, as _read_sweep_cache_bytes does.
    """
    raw = _read_sweep_cache_bytes(own_fd)
    if raw is None:
        return {}
    try:
        parent_st = os.stat("..", dir_fd=own_fd)
    except OSError as exc:
        if exc.errno in TRANSIENT_ERRNOS:
            raise
        return {}
    parent_id = (parent_st.st_dev, parent_st.st_ino)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):  # too deeply nested reads as malformed
        return {}
    if not isinstance(data, dict):
        return {}
    records = {}
    for name, record in data.items():
        if not _valid_record(record, parent_id) or type(record.get("from_root", False)) is not bool:
            continue
        record = _without_bad_entry(_root_under(record, pdisp))
        if record is None:
            continue  # a cannot-delete record whose stuck entry is malformed lapses
        record = _keep_fields_checked(record)
        held = record.get("held")
        if held is not None:
            # A cannot-delete record kept inside a live record; any other shape is dropped.
            if (
                record["reason"] == LIVE_REASON
                and _valid_record(held, parent_id)
                and type(held.get("from_root", False)) is bool
                and held["reason"].startswith(CANNOT_DELETE_REASON)
            ):
                held = _without_bad_entry(_root_under(held, pdisp))  # None when its entry is malformed
            else:
                held = None
            if held is not None:
                record = {**record, "held": _keep_fields_checked(held)}
            else:
                record = {key: value for key, value in record.items() if key != "held"}
        records[name] = record
    return records


def _keep_fields_checked(record):
    """record without its "tail" unless it is one the keeps write: it names the advice
    a keep gave beyond the reason, beside the only reason that keep records. It comes
    from a file another process can write; without it record_advice gives the advice
    the reason alone gives."""
    reason, tail = record["reason"], record.get("tail")
    if tail == "empty-young":
        valid = reason == NO_MARKER_REASON
    elif tail == "empty-future":
        valid = reason == NO_MARKER_FUTURE_REASON
    else:
        valid = tail in ("mismatch", "mismatch-untagged") and reason == MARKER_MISMATCH_REASON
    if valid:
        return record
    return {key: value for key, value in record.items() if key != "tail"}


def _valid_record(record, parent_id):
    """A cache record with integer stamps, a printable string reason (it goes on a
    warning line unquoted, and the sweep writes no other), a valid time and, when
    it names one, a session root that is a root name directly in the directory
    whose (device, inode) is parent_id."""
    return (
        isinstance(record, dict)
        and all(type(record.get(key)) is int for key in ("dev", "ino", "mtime_ns", "ctime_ns"))
        and isinstance(record.get("reason"), str)
        and record["reason"].isprintable()
        and _valid_when(record.get("when"))
        and ("root" not in record or _valid_root(record["root"], parent_id))
    )


def _valid_root(root, parent_id):
    """A record's session root: an absolute path naming
    pact-review-TAG in the directory whose (device, inode) is parent_id. Its
    directory is stat'ed through symlinks, so /tmp and /private/tmp both match
    the parent they name; a directory that cannot be stat'ed matches nothing,
    but a passing error is raised, so no good record is dropped for it."""
    if not (
        isinstance(root, str)
        and os.path.isabs(root)
        and SWEEP_ROOT_RE.fullmatch(os.path.basename(root)) is not None
    ):
        return False
    try:
        st = os.stat(os.path.dirname(root))
    except (OSError, ValueError) as exc:
        if getattr(exc, "errno", None) in TRANSIENT_ERRNOS:
            raise
        return False
    return (st.st_dev, st.st_ino) == parent_id


def _root_under(record, pdisp):
    """The record with its session root, if it names one, spelled under pdisp, so
    a warning names the aside and the root it came from under one spelling."""
    if "root" not in record:
        return record
    return {**record, "root": os.path.join(pdisp, os.path.basename(record["root"]))}


def _without_bad_entry(record):
    """The record, without its stuck entry or unreadable directory when malformed;
    None for a cannot-delete record whose stuck entry is malformed, which lapses so
    the root is judged again rather than held on its own four stamps."""
    if "dir" in record and not _valid_unreadable_dir(record["dir"]):
        record = {key: value for key, value in record.items() if key != "dir"}
    if "entry" in record and not _valid_entry(record["entry"]):
        if record["reason"].startswith(CANNOT_DELETE_REASON):
            return None
        return {key: value for key, value in record.items() if key != "entry"}
    return record


def _valid_when(when):
    """A record time a float can hold: a finite number from 0 up to 2**53."""
    if type(when) not in (int, float):
        return False
    return 0 <= when < 2 ** 53  # nan fails both comparisons; inf fails the second


def _valid_entry(entry):
    """A stuck entry: a relative path inside the aside and its int device, inode and
    change time."""
    if not (
        isinstance(entry, dict)
        and isinstance(entry.get("path"), str)
        and type(entry.get("dev")) is int
        and type(entry.get("ino")) is int
        and type(entry.get("ctime_ns")) is int
    ):
        return False
    path = entry["path"]
    return (
        path not in ("", os.curdir)
        and "\0" not in path
        and not os.path.isabs(path)
        and os.pardir not in path.split(os.sep)
    )


def _sweep_cache_hit(record, fst, now, threshold_s):
    """Same directory, unchanged times, and recorded within the orphan age.

    A cannot-delete record with a stuck entry matches on dev/ino alone (another
    sweeper's rename and stamps change the aside's name and times, not what it
    is), and _stuck_entry_matches then pins it to that aside. One without an
    entry needs all four stamps, so a rename makes the next sweep try again. A
    live record also matches on dev/ino alone: later activity in the root only
    shows more activity. It is dated by the newest counted entry the walk
    reached, capped at now, so a root whose evidence later stops counting
    (hard-linked or removed) can turn stale before it lapses; begin then
    leaves that root until it lapses, at most one orphan age after that entry. With
    no fst (the entry's own lstat failed) only the age counts.
    """
    pinned = (
        record["reason"].startswith(CANNOT_DELETE_REASON) and "entry" in record
    ) or record["reason"] == LIVE_REASON  # more activity never voids "live"
    ident = ("dev", "ino") if pinned else ("dev", "ino", "mtime_ns", "ctime_ns")
    same = fst is None or all(record[key] == getattr(fst, "st_" + key) for key in ident)
    return same and 0 <= now - record["when"] < threshold_s


def _unreadable_keep(verdict, facts):
    """The record field for an unreadable-directory keep: that directory's identity
    and change time, which a chmod making it readable again changes."""
    if verdict == "unreadable" and "unreadable" in facts:
        return {"dir": facts["unreadable"]}
    return None


def _valid_unreadable_dir(item):
    """A stored unreadable directory: a stuck entry's shape and no other key."""
    return _valid_entry(item) and set(item) == {"path", "dev", "ino", "ctime_ns"}


def _unreadable_dir_unchanged(record, fd):
    """True unless record names an unreadable directory that is gone or changed
    (its permissions restored, or another directory now at its path)."""
    return _unchanged_beneath(record.get("dir"), fd)


def _stuck_entry_matches(record, fd):
    """A cannot-delete record's stuck entry is still in the aside, the same file.

    The aside's own device and inode can be reused by a new directory once it is
    gone; the entry the delete could not remove pins the match to that aside. A
    record with no entry (the aside itself would not go) is matched by its four
    stamps in _sweep_cache_hit instead. Its change time must match too, so an entry
    re-made on a reused inode does not inherit the record.
    """
    return _unchanged_beneath(record.get("entry"), fd)


def _unchanged_beneath(item, fd):
    """True when a record names no item, or its path below fd still has the device,
    inode and change time stored. One an error hides counts as unchanged, so its root is kept."""
    if item is None:
        return True
    try:
        st = _lstat_beneath(fd, item["path"])
        return (st.st_dev, st.st_ino, st.st_ctime_ns) == (item["dev"], item["ino"], item["ctime_ns"])
    except OSError as exc:
        return exc.errno not in WALK_RACE_ERRNOS
    except (TypeError, KeyError, ValueError):  # malformed, or a path that names nothing on disk
        return False


def _lstat_beneath(dir_fd, rel, open_flag=os.O_RDONLY):
    """lstat rel below dir_fd, following no symlink at any component.

    Each directory component is opened with O_NOFOLLOW from the one before, so
    a symlinked intermediate directory raises OSError instead of being followed.
    open_flag O_PATH needs only search permission on each component.
    """
    parts = rel.split(os.sep)
    opened = []
    current = dir_fd
    try:
        for part in parts[:-1]:
            current = os.open(part, open_flag | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            opened.append(current)
        return os.stat(parts[-1], dir_fd=current, follow_symlinks=False)
    finally:
        for fd in opened:
            os.close(fd)


def _state_beneath(dir_fd, rel, display_path, what="cannot inspect"):
    """path_state for rel below dir_fd, following no component: None when absent,
    else its lstat; any other error refuses with what, the path and the error."""
    try:
        if hasattr(os, "O_PATH"):  # opens each component with search permission only, as lstat needs
            return _lstat_beneath(dir_fd, rel, os.O_PATH)
        # shortcut: without O_PATH an intermediate symlink is followed, as lstat of the path would.
        return os.stat(rel, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError as exc:
        error = OSError(exc.errno, exc.strerror, display_path)  # name the whole path, as lstat would
        raise Refusal(f"{what} {quoted(display_path)}: {_error_text(error)}")


def _record_window(record, threshold_s):
    """How long a cache record holds: two orphan ages for one that came from a root."""
    return 2 * threshold_s if record.get("from_root") is True else threshold_s


def _cached_record(cache_in, name, kind, fst, threshold_s, fd=None):
    """The record for this entry: by name, or for an aside renamed since, by dev/ino.

    The dev/ino matches are first narrowed to those valid now: within their window
    and, with fd, whose stuck entry is still in the aside (a stamp-only one by its
    stamps). Of those, one with a stuck entry ranks above a stamp-only one when fd
    is open, then the newest wins. One kept inside a live record ("held") came from
    a root, and one under another name (the root's, or an earlier aside's) is of an
    aside moved since, which its session may have used in between: either is returned
    marked from_root, so the root's rules apply to it.
    """
    record = cache_in.get(name)
    if kind == "leftover" and (
        record is None
        or not _sweep_cache_hit(record, fst, _now(), _record_window(record, threshold_s))
        or (fd is not None and not _stuck_entry_matches(record, fd))
    ):
        # A named record that no longer holds does not hide a valid one found by dev/ino.
        named = record
        now = _now()
        candidates = []
        for key, top in cache_in.items():
            for item, nested in ((top, False), (top.get("held"), True)):
                if (
                    item is None
                    or not item["reason"].startswith(CANNOT_DELETE_REASON)
                    or (item["dev"], item["ino"]) != (fst.st_dev, fst.st_ino)
                ):
                    continue
                if nested or key != name:
                    item = {**item, "from_root": True}
                if not _sweep_cache_hit(item, fst, now, _record_window(item, threshold_s)):
                    continue
                if fd is not None and not _stuck_entry_matches(item, fd):
                    continue
                candidates.append(item)
        if candidates:
            record = max(
                candidates, key=lambda item: (fd is not None and "entry" in item, item["when"])
            )
        else:
            record = named
    return record


def _sweep_cache_identity(own_fd):
    """What is at the cache name: (dev, ino, mode, size, mtime_ns, ctime_ns), None when absent.

    Any other stat failure returns a value equal to nothing, so the write is skipped.
    """
    try:
        st = os.stat(SWEEP_CACHE, dir_fd=own_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError:
        return object()
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _write_sweep_cache(own_fd, records, previous, seen, warnings):
    """Replace the cache with this sweep's records; best effort, unchanged is a no-op.

    seen is _sweep_cache_identity from before the read. When the entry at the
    name has changed since (another sweep of this session wrote it), nothing is
    written, so that sweep's records are not dropped. This is not a lock: a
    change between this check and the replace or unlink is still lost.
    An empty directory at the name is removed first; a non-empty one stays.
    With no records the name is then unlinked, so an entry the read rejected
    (unreadable, malformed, too deep, non-regular, foreign) is not re-read by every run.
    Records that would take the file past SWEEP_CACHE_MAX_BYTES, which the read
    rejects whole, are dropped oldest first by their "when", with one warning.
    """
    if _sweep_cache_identity(own_fd) != seen:
        return
    if seen is not None and stat.S_ISDIR(seen[2]):
        try:
            os.rmdir(SWEEP_CACHE, dir_fd=own_fd)
        except OSError:
            pass
    if not records:
        _unlink_at(own_fd, SWEEP_CACHE)
        return
    # Encoded before the tmp exists, so only an OSError can follow its open.
    encoded = json.dumps(records, sort_keys=True).encode("utf-8")
    if len(encoded) > SWEEP_CACHE_MAX_BYTES:
        # A dropped record is a hint lost: the next sweep judges that root again.
        newest = sorted(records, key=lambda name: records[name]["when"], reverse=True)
        low, high = 0, len(newest) - 1  # high is the largest count that may still fit
        while low < high:
            mid = (low + high + 1) // 2
            subset = {n: records[n] for n in newest[:mid]}
            if len(json.dumps(subset, sort_keys=True).encode("utf-8")) <= SWEEP_CACHE_MAX_BYTES:
                low = mid
            else:
                high = mid - 1
        kept = {n: records[n] for n in newest[:low]}
        warnings.append(
            f"review-scratch: warning: sweep record file would pass {SWEEP_CACHE_MAX_BYTES} bytes: "
            f"dropped the {len(records) - low} oldest record(s); a later sweep judges those roots again"
        )
        records = kept
        if not records:
            _unlink_at(own_fd, SWEEP_CACHE)
            return
        encoded = json.dumps(records, sort_keys=True).encode("utf-8")
    try:
        if records == previous and _read_sweep_cache_bytes(own_fd) == encoded:
            return  # a file holding entries the read dropped is rewritten
    except OSError:
        pass  # these records are current, so writing them loses nothing
    data = memoryview(encoded)
    tmp = f"{SWEEP_CACHE}.{os.getpid()}.tmp"
    _unlink_at(own_fd, tmp)
    try:
        fd = os.open(
            tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=own_fd
        )
    except OSError:
        return
    try:
        try:
            while data:  # a short write is retried; a failure leaves the tmp unused
                written = os.write(fd, data)
                if written <= 0:
                    raise OSError(errno.EIO, "short write to the sweep cache")
                data = data[written:]
        finally:
            os.close(fd)
        os.replace(tmp, SWEEP_CACHE, src_dir_fd=own_fd, dst_dir_fd=own_fd)
    except OSError:
        _unlink_at(own_fd, tmp)


def _sweep_one(parent_fd, pdisp, name, own_session, parent_dev, threshold_s,
               dry_run, warnings, result, cache_in=None, cache_out=None,
               deadline=None, left=None):
    """Judge and, when stale, remove one parent entry; the order is fixed.

    cache_in holds the roots an earlier sweep kept unjudged (see
    _read_sweep_cache); a hit only keeps a root, never deletes one. Every root
    kept unjudged by the walk is recorded in cache_out. A root whose first walk
    would start, or is still running, past deadline, or that is judged stale
    once it has passed, is left where it was (never moved aside) and added to
    left, as is one a budget record skips; a re-check after the rename that
    runs out moves the root back and adds it to left; a delete is never cut short.
    Each root left after a walk (one that ran out, one judged stale past deadline,
    one moved back) gets a budget record, so a later round-start begin skips it
    while the record holds (the sweep command still judges it); one never walked keeps only an
    earlier record, and one left as an aside because its name is taken gets none.
    """
    return _SweepCandidate(
        parent_fd, pdisp, name, own_session, parent_dev, threshold_s, dry_run,
        warnings, result, cache_in, cache_out, deadline, left,
    ).run()


class _SweepCandidate:
    """One _sweep_one call: the shared state, the helpers each step uses, and the
    steps in their fixed order. A step returns True once the entry's outcome is
    recorded (a skip, an unjudged keep, a failure or a dry-run sweep), so run()
    stops there; the helpers that record an outcome return True for that."""

    kind: str
    tag: str
    st: os.stat_result
    fd: int
    fst: os.stat_result
    new: str
    new_display: str

    def __init__(self, parent_fd, pdisp, name, own_session, parent_dev, threshold_s,
                 dry_run, warnings, result, cache_in, cache_out, deadline, left):
        self.parent_fd, self.pdisp, self.name = parent_fd, pdisp, name
        self.own_session, self.parent_dev, self.threshold_s = own_session, parent_dev, threshold_s
        self.dry_run, self.warnings, self.result = dry_run, warnings, result
        self.deadline = deadline
        self.display = os.path.join(pdisp, name)
        self.cache_in = {} if cache_in is None else cache_in
        self.cache_out = {} if cache_out is None else cache_out
        self.left = [] if left is None else left
        self.leftover_match = None
        self.owned = False
        self.new = ""  # the aside's name, once _move_aside has chosen it
        self.found = self.cached = None
        self.stamp_failed = []
        self.undeletable = None  # a held cannot-delete record of a root renamed back, set below
        self.empty_unmarked = False  # an empty no-marker root idle past the orphan age, set below

    def run(self):
        if self._classify() or self._precheck() or self._open():
            return None
        try:
            for step in (
                self._identity, self._vouch, self._spare, self._found_live_record, self._held_record,
                self._cached_keep, self._budget_order, self._first_walk, self._held_guard,
                self._move_aside, self._recheck,
            ):
                if step():
                    return None
            self._delete()
            return None
        except Exception as exc:
            if self.new and _still_at(self.parent_fd, self.new, self.fst):  # no fst before _identity
                root = os.path.join(self.pdisp, ROOT_PREFIX + self.tag)
                self.fail(self.new_display, f"left aside by an unexpected error, from {root}: {type(exc).__name__}: {_error_text(exc)}")
            raise
        finally:
            if self.owned:
                os.close(self.fd)

    def judge(self, fd, where, deadline, touch=None, facts=None, since=None):
        # Only a round-start begin caps the entries a walk visits; the sweep command walks all.
        # since: only a change after it counts (a held root, whose failed delete re-dated
        # what it entered or emptied before its record was dated).
        now = _now()
        window = self.threshold_s if since is None else min(self.threshold_s, max(0.0, now - since))
        return judge_liveness_fd(
            fd, where, now, window, deadline, entry_cap=self.deadline is not None,
            touch=touch, facts=facts,
        )

    def out_of_time(self):
        return self.deadline is not None and _monotonic() >= self.deadline

    def skip(self, reason):
        self.result["skipped"].append({"path": self.display, "reason": reason})
        return True

    def quiet_skip(self, reason, tail=None):
        """Skip a cached keep without a warning; the line a fresh keep prints rides on
        the skip, for a begin refused or failed after its sweep to list (exit 1, 2 or 3)
        and an exit 3 to count."""
        self.result["skipped"].append(
            {"path": self.display, "reason": reason, "quiet": unjudged_warning(self.display, reason, False, tail)}
        )
        return True

    def held_skip(self, stopped):
        """Skip a root an earlier delete failed on, whose walk stopped short: no line,
        since the root may be live, except when begin is refused or fails after its
        sweep (exit 1, 2 or 3)."""
        kept = f"an earlier sweep could not delete it, and this sweep did not finish checking it: {stopped}"
        self.result["skipped"].append({
            "path": self.display,
            "reason": f"not judged: {stopped}; an earlier sweep could not delete it",
            "quiet": unjudged_warning(self.display, kept),
        })
        return True

    def fail(self, path, error):
        self.result["failed"].append({"path": path, "error": error})
        return True

    def unjudged(self, reason, again=False, tail=None):
        """Keep a root no liveness verdict was reached for, and say so on stderr."""
        self.warnings.append(unjudged_warning(self.display, reason, again, tail))
        return self.skip(reason)

    def budget_record(self, entry_st):
        """A budget record for an entry the round-start budget left after walking it."""
        return {
            "dev": entry_st.st_dev, "ino": entry_st.st_ino, "mtime_ns": entry_st.st_mtime_ns,
            "ctime_ns": entry_st.st_ctime_ns, "reason": BUDGET_REASON, "when": _now(),
        }

    def kept_on_error(self, reason, transient, entry_st=None):
        """Keep a root an error stopped this sweep from judging. An existing record
        that still holds stays as it was (keep_record), and the line matches what the
        next sweep does: with none it tries the root again, which a passing error (transient;
        see _judged_again) likely clears and any other likely does not (so that
        line also gives the by-hand advice, and begin's exit 3 counts it as lasting);
        with a record it acts on that record (_kept_unwalked)."""
        carried = self.keep_record(entry_st)
        if carried is not None and self._stuck_changed(carried):
            del self.cache_out[self.name]
            carried = None
        if carried is None:
            if transient:
                return self.unjudged(reason, again=True)
            return self.unjudged(reason, tail=PERSISTENT_ERROR_TAIL)
        return self._kept_unwalked(reason, carried)

    def _stuck_changed(self, record):
        """Whether the entry or directory record names is gone or changed, so no later sweep
        uses the record (_unchanged_beneath)."""
        item = record.get("entry") or record.get("dir")
        if item is not None:
            item = {**item, "path": os.path.join(self.name, item["path"])}
        return not _unchanged_beneath(item, self.parent_fd)

    def _kept_unwalked(self, reason, record):
        """Keep an entry an error stopped this sweep from judging while it carries record,
        with that record's advice (record_advice). Never the stale line, not even for a
        cannot-delete record: its session may have used the entry since."""
        return self.unjudged(
            reason,
            tail=f"an earlier record of it ({quoted(record['reason'])}) is kept, so a later "
            f"sweep acts on that record: {record_advice(record)}",
        )

    def keep_record(self, entry_st):
        """Keep the entry's existing record, unchanged, when this sweep reaches no
        conclusion about it (its 'when' is never extended), and return it. A record the
        next sweep would not use (past its age, or of another directory; kept_on_error also
        drops one whose stuck entry or directory has changed) is dropped;
        one held inside a live record that has lapsed takes that record's place. With
        no entry_st nothing says which directory is there, so the record under this
        name counts by its age alone: no record's advice names a session."""
        if entry_st is None:
            record = self.cache_in.get(self.name)
        else:
            record = _cached_record(self.cache_in, self.name, self.kind, entry_st, self.threshold_s)
        for item in (record, record.get("held")) if record is not None else ():
            if item is not None and _sweep_cache_hit(item, entry_st, _now(), self.record_window(item)):
                self.cache_out[self.name] = item
                return item
        return None

    def record_window(self, record):
        """How long record holds this entry: two orphan ages for a cannot-delete record
        of a root, or of an aside it came from a root to (from_root), else one."""
        if self.kind == "root" and record["reason"].startswith(CANNOT_DELETE_REASON):
            return 2 * self.threshold_s
        return _record_window(record, self.threshold_s)

    def kept_unsafe(self, reason, entry_st):
        """Report a root of this user's that the safety gate keeps for good; a
        symlink, a non-directory or another user's entry is not reported.
        Recorded like a no-marker root, so a round-start begin warns once until
        the record lapses at the orphan age, but each time for its own session's
        aside; the sweep command reports it each run."""
        if reason not in ("group/other-writable", "group/other-accessible", "other device", MOUNT_ROOT_REASON):
            return self.skip(reason)
        cached = self.cache_in.get(self.name)
        if (
            cached is not None
            and cached["reason"] == reason
            and _sweep_cache_hit(cached, entry_st, _now(), self.threshold_s)
        ):
            self.cache_out[self.name] = cached  # keeps its first time, so it expires at the orphan age
            reason = f"{reason} (cached)"
            return self.unjudged(reason) if self.deadline is None or self._spared() else self.quiet_skip(reason)
        self.cache_out[self.name] = {
            "dev": entry_st.st_dev, "ino": entry_st.st_ino, "mtime_ns": entry_st.st_mtime_ns,
            "ctime_ns": entry_st.st_ctime_ns, "reason": reason, "when": _now(),
        }
        return self.unjudged(reason)

    def kept_stale(self, reason):
        """Keep a root judged stale that could not be moved aside, and say so."""
        self.warnings.append(stale_kept_warning(self.display, reason))
        return self.skip(reason)

    def stamp(self, fd):
        """Refresh an aside's time so a concurrent sweeper reads it as active."""
        try:
            now = _now()
            os.utime(fd, times=(now, now))
        except OSError as exc:
            if not self.stamp_failed:  # once per aside: a long delete calls this often
                self.stamp_failed.append(exc)
                self.warnings.append(
                    f"review-scratch: warning: cannot refresh the sweep aside's time "
                    f"{quoted(self.new_display)}: {_error_text(exc)}"
                )

    def restore_root(self, source=None):
        """Rename a live leftover aside (at source, by default its own name)
        back to its session root's name, never replacing anything at that name
        (where no native no-replace rename exists (renameat2 on Linux,
        renameatx_np on macOS), or the filesystem refuses it (ENOSYS, EINVAL,
        ENOTSUP or EOPNOTSUPP), it checks that name and then renames, so an
        empty directory made there between the two is replaced); the restored
        path, or None when the name is taken, the rename fails or source holds
        another directory (what is there is then kept as it is)."""
        source = self.name if source is None else source
        target = ROOT_PREFIX + self.tag
        if self._name_lost(source, self.fst):
            return None
        try:
            if not _rename_noreplace_at(source, target, self.parent_fd):
                if _name_taken_at(self.parent_fd, target):
                    return None
                os.rename(source, target, src_dir_fd=self.parent_fd, dst_dir_fd=self.parent_fd)
        except OSError:
            return None
        restored = os.path.join(self.pdisp, target)
        self.warnings.append(
            f"review-scratch: warning: sweep found {quoted(self.display)} live and renamed it back "
            f"to {quoted(restored)}"
        )
        return restored

    def unjudged_walk(self, reason, fd, permanent=True, tail=None, keep=None):
        """unjudged() for a walk verdict; a permanent one is recorded so the next
        sweep skips the walk. A transient error (a vanished path, EMFILE) is not.
        keep holds the record fields record_advice rebuilds tail from."""
        if not permanent:
            return self.unjudged(reason, again=True)
        try:
            cst = os.fstat(fd)
        except OSError:
            return self.unjudged(reason, tail=tail)
        if self.undeletable is None:  # a held cannot-delete record outlasts a non-verdict
            self.cache_out[self.name] = {
                "dev": cst.st_dev, "ino": cst.st_ino, "mtime_ns": cst.st_mtime_ns,
                "ctime_ns": cst.st_ctime_ns, "reason": reason, "when": _now(), **(keep or {}),
            }
        return self.unjudged(reason, tail=tail)

    def recorded(self, reason):
        """This root's cache record when it holds reason and still matches, else None."""
        cached = self.cache_in.get(self.name)
        if (
            cached is not None
            and cached["reason"] == reason
            and _sweep_cache_hit(cached, self.fst, _now(), self.threshold_s)
        ):
            return cached
        return None

    def kept_unvouched(self, reason, tail=None, keep=None):
        """Keep a root whose marker cannot vouch for it (none and no rNN, another
        session's, not a regular file), recorded so a round-start begin skips it
        silently while the record holds, unless it is its own session's aside; the
        sweep command reports it each run."""
        cached = self.recorded(reason)
        if cached is not None:
            # Keeps its first time, so it expires at the orphan age, but the advice of the
            # marker read now: a marker rewritten in place changes no time of the root.
            record = {key: value for key, value in cached.items() if key != "tail"}
            self.cache_out[self.name] = {**record, **(keep or {})}
            reason = f"{reason} (cached)"
            # A round-start begin (the only caller with a deadline) repeats it only for its own aside.
            if self.deadline is None or self._spared():
                return self.unjudged(reason, tail=tail)
            return self.quiet_skip(reason, tail)
        return self.unjudged_walk(reason, self.fd, tail=tail, keep=keep)

    def renamed_away(self, deleting=False):
        """Report an aside that left its name while this sweep held it (a begin took it back,
        or someone moved it): no place is named for it, and nothing is said of what is at
        that name now, if anything. deleting: this sweep had begun its delete."""
        self.warnings.append(
            f"{WARNING_PREFIX}sweep gave up on {quoted(self.new_display)}: its name no "
            "longer holds the directory this sweep was working on, so that directory, if it still "
            "exists, is kept where it now is"
            + ("; this sweep had begun to delete it, so part of it may already be gone" if deleting else "")
        )
        return self.skip(ASIDE_MOVED)

    def _name_lost(self, name, st):
        """True when nothing, or another directory than st, is at name; an error says nothing."""
        try:
            return not os.path.samestat(os.stat(name, dir_fd=self.parent_fd, follow_symlinks=False), st)
        except FileNotFoundError:
            return True
        except OSError:
            return False

    def rename_back(self, why, moved=None):
        """Move the aside (moved, the stat of what the rename took, by default the
        directory this sweep judged) back to its name without replacing anything (where no
        native no-replace rename exists (renameat2 on Linux, renameatx_np on
        macOS), or the filesystem refuses it (ENOSYS, EINVAL, ENOTSUP or
        EOPNOTSUPP), it checks that name and then renames, so an empty directory
        made there between the two is replaced); True when done, else the
        outcome is already recorded (warned skip or failure). Another directory at the
        aside's name is left there, since this sweep never judged it, unless it takes
        the name between that look and the rename, which then moves it."""
        moved = self.fst if moved is None else moved
        if self._name_lost(self.new, moved):
            self.renamed_away()
            return False
        aside = os.path.join(self.pdisp, self.new)  # "/name", not "//name", under the parent "/"
        taken = f"{why}; left as {aside} because {self.name} exists"
        # The warning line quotes the path; the skip reason keeps it bare, since the
        # summary line JSON-quotes each reason whole.
        taken_warning = (
            f"{WARNING_PREFIX}{why}{LEFT_ASIDE_MARK}{quoted(aside)}"
            f"{LEFT_ASIDE_JOIN}{quoted(self.name)}{LEFT_ASIDE_TAIL}"
        )
        try:
            # Native no-replace makes the existence check atomic; elsewhere check, then rename.
            if not _rename_noreplace_at(self.new, self.name, self.parent_fd):
                if _name_taken_at(self.parent_fd, self.name):
                    if self._name_lost(self.new, moved):
                        self.renamed_away()
                        return False
                    self.warnings.append(taken_warning)
                    self.skip(taken)
                    return False
                os.rename(self.new, self.name, src_dir_fd=self.parent_fd, dst_dir_fd=self.parent_fd)
        except FileExistsError:
            if self._name_lost(self.new, moved):
                self.renamed_away()
                return False
            self.warnings.append(taken_warning)
            self.skip(taken)
            return False
        except OSError as exc:
            if self._name_lost(self.new, moved):
                self.renamed_away()
                return False
            self.fail(self.display, f"rename back failed, left as {aside}: {_error_text(exc)}")
            return False
        return True

    def _classify(self):
        root_match = SWEEP_ROOT_RE.fullmatch(self.name)
        self.leftover_match = SWEEP_LEFTOVER_RE.fullmatch(self.name)
        if root_match:
            self.kind, self.tag = "root", root_match.group(1)
            if self.tag == self.own_session:
                return self.skip("own session")
        elif self.leftover_match:
            self.kind, self.tag = "leftover", self.leftover_match.group(1)
        else:
            return self.skip(UNSWEPT_NAME_REASON)

    def _precheck(self):
        try:
            self.st = os.stat(self.name, dir_fd=self.parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return self.skip("vanished")
        except OSError as exc:
            return self.kept_on_error(f"unreadable: {_error_text(exc)}", _judged_again(exc))
        reason = _candidate_unsafe(self.st, self.parent_dev)
        if reason is not None:
            return self.kept_unsafe(reason, self.st)
        if self._spared():
            return None
        if self.leftover_match and _leftover_active(self.st):
            cached = self.keep_record(self.st)
            if cached is not None and cached["reason"].startswith(CANNOT_DELETE_REASON):
                kept, entry = f"{cached['reason']} (cached)", cached.get("entry")
                if entry is not None:  # looked up from the parent: the aside is not open yet
                    entry = {**entry, "path": os.path.join(self.name, entry["path"])}
                # Its own name on the record: this session's own failed delete left it. Under
                # another name it was moved since, maybe by a sweeper still running. Once the
                # stuck entry has changed, the error is out of date: a later sweep tries again.
                if self._rooted(cached) or not _unchanged_beneath(entry, self.parent_fd):
                    return self.skip(kept)
                return self.unjudged(kept)
            return self.skip("sweeper running")
        if (
            self.leftover_match
            and max(self.st.st_mtime, self.st.st_ctime) > _now() + FUTURE_SLACK_SECONDS
        ):
            # A clock set back: its date says nothing about a running sweeper.
            self.warnings.append(
                f"review-scratch: warning: sweep found {quoted(self.display)} dated more than "
                f"{FUTURE_SLACK_SECONDS / 3600:g} h ahead, so it is judged instead of being "
                f"taken for a running sweeper's"
            )

    def _open(self):
        try:
            self.fd = os.open(
                self.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.parent_fd
            )
        except FileNotFoundError:
            return self.skip("vanished")  # renamed or removed since the lstat, as by another sweeper
        except OSError as exc:
            return self.kept_on_error(f"cannot open: {_error_text(exc)}", _judged_again(exc), self.st)
        self.owned = True

    def _identity(self):
        try:
            self.fst = os.fstat(self.fd)
        except OSError as exc:
            return self.kept_on_error(
                f"cannot judge: {quoted(self.display)}: {_error_text(exc)}", _judged_again(exc), self.st
            )
        if (self.fst.st_dev, self.fst.st_ino) != (self.st.st_dev, self.st.st_ino):
            return self.skip("changed during check")
        reason = _candidate_unsafe(self.fst, self.parent_dev)
        if reason is not None:
            return self.kept_unsafe(reason, self.fst)
        try:
            other_mount = _other_mount(self.fd, self.parent_fd, [MOUNT_UNREAD])
        except OSError as exc:
            return self.kept_on_error(
                f"cannot judge: {quoted(self.display)}: {_error_text(exc)}", _judged_again(exc), self.fst
            )
        if other_mount:
            return self.kept_unsafe(MOUNT_ROOT_REASON, self.fst)  # a same-device mount at the root or aside itself

    def _vouch(self):
        try:
            self.found = read_session_marker_at(self.fd, self.display, owned=True)
        except Refusal as exc:
            reason = f"{MARKER_REFUSED_PREFIX}{exc}"
            if _judged_again(exc):
                return self.kept_on_error(reason, True, self.fst)
            held = self._held_match(_cached_record(
                self.cache_in, self.name, self.kind, self.fst, self.threshold_s, self.fd
            ), unmoved=True)
            if held is not None:
                # A failed delete's record outlasts a lasting marker error: kept as it was.
                self.cache_out[self.name] = held
                return self._kept_unwalked(reason, held)
            return self.kept_unvouched(f"{MARKER_REFUSED_PREFIX}{exc}")
        if self.found is not None and self.found != self.tag:
            return self.kept_unvouched(
                MARKER_MISMATCH_REASON, tail=mismatch_tail(self.found), keep=mismatch_keep(self.found)
            )
        # A leftover's sweeper-made name is its evidence: a half-finished deletion
        # may have taken its marker and rounds, so only a root needs an rNN child.
        if self.found is None and self.kind == "root":
            try:
                empty = _is_empty_dir(self.fd)
            except OSError as exc:
                return self.kept_on_error(
                    f"cannot judge: {quoted(self.display)}: {_error_text(exc)}", _judged_again(exc), self.fst
                )
            if empty:
                # Only the root's own times can date an empty one (a begin whose marker
                # write failed leaves one): idle past the orphan age, it is swept.
                changed = max(self.fst.st_mtime, self.fst.st_ctime)
                if changed > _now() + FUTURE_SLACK_SECONDS:
                    return self.kept_unvouched(
                        NO_MARKER_FUTURE_REASON, tail=EMPTY_FUTURE_TAIL, keep={"tail": "empty-future"}
                    )
                if _now() - changed < NEW_ROOT_SECONDS:
                    return self.unjudged(NEW_ROOT_REASON)
                if _now() - changed < self.threshold_s:
                    return self.kept_unvouched(
                        NO_MARKER_REASON, tail=EMPTY_YOUNG_TAIL, keep={"tail": "empty-young"}
                    )
                self.empty_unmarked = True
                return None
            # Recorded and unchanged: skip the listing; a new rNN directory changes its times.
            if self.recorded(NO_MARKER_REASON) is not None:
                return self.kept_unvouched(NO_MARKER_REASON)
            try:
                helper_made = _has_round_dir(self.fd)
            except OSError as exc:
                return self.kept_on_error(
                    f"cannot judge: {quoted(self.display)}: {_error_text(exc)}", _judged_again(exc), self.fst
                )
            if not helper_made:
                if self.fst.st_ctime > _now() + FUTURE_SLACK_SECONDS:
                    # A clock set back: its change time says nothing about a begin in progress.
                    return self.kept_unvouched(NO_MARKER_FUTURE_REASON)
                if _now() - self.fst.st_ctime < NEW_ROOT_SECONDS:
                    # Possibly a root another session's begin has made and not yet marked.
                    return self.unjudged(NEW_ROOT_REASON)
                return self.kept_unvouched(NO_MARKER_REASON)

    def _spared(self):
        """Whether this is an aside of begin's own session, which may hold rounds nobody was
        told of: only a begin's sweep has a deadline."""
        return self.deadline is not None and self.kind == "leftover" and self.tag == self.own_session

    def _spare(self):
        # After _vouch: begin's own look leaves out an aside its mode or marker disqualifies.
        if self._spared():
            self.keep_record(self.fst)
            return self.skip("own session")

    def _found_live_record(self):
        self.cached = _cached_record(
            self.cache_in, self.name, self.kind, self.fst, self.threshold_s, self.fd
        )
        if (
            self.deadline is not None
            and self.cached is not None
            and self.cached["reason"] == LIVE_REASON
            and _sweep_cache_hit(self.cached, self.fst, _now(), self.threshold_s)
        ):
            # Found live by the sweep command past begin's limits: a round-start begin
            # neither walks it nor warns until the record lapses at the orphan age.
            self.cache_out[self.name] = self.cached
            return self.skip(f"{LIVE_REASON} (cached)")

    def _held_record(self):
        # A cannot-delete record under a root's name (an aside renamed back) keeps
        # the root only once the walk below judges it stale: its session may resume.
        # The failed delete re-dated what it entered or emptied before the record was
        # dated, so the walk counts only changes after the record's date; the record
        # holds for two orphan ages and is never re-dated, so the delete is then tried again.
        # A live record can carry one inside it (held), which the same rules apply to.
        held = self._held_match(self.cached)
        if held is not None:
            self.undeletable = held
            self.cache_out[self.name] = self.undeletable
        if self._rooted(self.cached) or (
            self.kind == "root"
            and self.cached is not None
            and self.cached["reason"].startswith(CANNOT_DELETE_REASON)
        ):
            # Also when a one-off error failed the match above: _cached_keep would match it unwalked.
            self.cached = None

    def _rooted(self, cached):
        # One that came from a root, or was found under another name (from_root), holds
        # the aside as it would the root, never unwalked.
        return self.kind == "leftover" and cached is not None and cached.get("from_root") is True

    def _held_match(self, cached, unmoved=False):
        """The cannot-delete record cached holds for this root, itself or inside a live
        record, while it still matches (two orphan ages, the same stuck entry); else None.
        unmoved: also that of an aside not moved since (one orphan age), which
        _cached_keep otherwise matches."""
        held = cached
        if cached is not None and cached["reason"] == LIVE_REASON:
            held = cached.get("held")
        if (
            (unmoved or self.kind == "root" or self._rooted(cached))
            and held is not None
            and held["reason"].startswith(CANNOT_DELETE_REASON)
            and _sweep_cache_hit(held, self.fst, _now(), self.record_window(held))
            and _stuck_entry_matches(held, self.fd)
        ):
            return held
        return None

    def _cached_keep(self):
        if (
            self.cached is not None
            and self.cached["reason"] != LIVE_REASON
            # A budget record is _budget_order's, which skips the root in a round-start
            # begin only; a marker record has its own lookup above, so one whose marker
            # has since been fixed is judged, not kept.
            and self.cached["reason"] not in (
                BUDGET_REASON, NO_MARKER_REASON, NO_MARKER_FUTURE_REASON, MARKER_MISMATCH_REASON
            )
            and not self.cached["reason"].startswith(MARKER_REFUSED_PREFIX)
            # The sweep command has no entry cap, so it judges an entry-limit keep again.
            and not (self.deadline is None and self.cached["reason"].startswith(ENTRY_LIMIT_REASON))
            and _sweep_cache_hit(self.cached, self.fst, _now(), self.threshold_s)
            and _stuck_entry_matches(self.cached, self.fd)
            and _unreadable_dir_unchanged(self.cached, self.fd)
        ):
            self.cache_out[self.name] = self.cached  # keeps its first time, so it expires at the orphan age
            return self.unjudged(f"{self.cached['reason']} (cached)")

    def _budget_order(self):
        if (
            self.deadline is not None
            and self.cached is not None
            and self.cached["reason"] == BUDGET_REASON
            and _sweep_cache_hit(self.cached, self.fst, _now(), self.threshold_s)
        ):
            # A round-start begin does not walk again a root whose walk overran an
            # earlier budget; the sweep command (no deadline) judges it.
            self.cache_out[self.name] = self.cached  # keeps its first time, so it expires at the orphan age
            self.left.append(self.display)
            return self.skip(OVERRUN_SKIP)
        if self.out_of_time():
            if self.undeletable is not None and self.kind == "root":
                # A held root is not left for a later sweep, which would only keep it again;
                # a held aside is, since a later sweep renames it back once it finds it live.
                return self.held_skip("time budget spent before its walk")
            # Not reached in time: keep an earlier order hint so it stays last.
            if self.cached is not None and self.cached["reason"] == BUDGET_REASON:
                self.cache_out[self.name] = self.cached
            self.left.append(self.display)
            return self.skip("sweep time budget spent")

    def _first_walk(self):
        facts = {}
        if self.deadline is None and self.kind == "root":
            # The sweep command records a root found live where a round-start begin
            # would stop at its entry limit or time budget and warn (an earlier live
            # record re-dates); such a walk goes on past the first fresh entry.
            cached_live = (
                self.cached is not None and self.cached["reason"] in (BUDGET_REASON, LIVE_REASON)
            )
            facts["walk_on"] = lambda seen: seen > WALK_LIMIT or cached_live
        verdict, detail = self.judge(
            self.fd, self.display, self.deadline, facts=facts,
            since=self.undeletable["when"] if self.undeletable is not None else None,
        )
        if verdict == "no-evidence" and self.kind == "leftover":
            # It passed the activity gate: a half-deleted aside with nothing to date is
            # dead; one holding an entry dated ahead may be live, so it counts as found live.
            verdict = "fresh" if detail == FUTURE_DETAIL else "stale"
        # The walk can be long: no line below may name, or give advice on, another directory
        # that took the name meanwhile.
        try:
            named = os.stat(self.name, dir_fd=self.parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return self.skip("changed during check")
        except OSError as exc:
            if verdict not in ("budget", "fresh"):
                verdict = "error" if _judged_again(exc) else "persistent-error"
                detail = f"{quoted(self.display)}: {_error_text(exc)}"
        else:
            if not os.path.samestat(named, self.fst):
                return self.skip("changed during check")
        if (
            self.undeletable is not None
            and verdict in ("budget", "entry-limit")
            # A held aside's entry-limit keep takes the line below that asks for the
            # sweep command, which renames it back once it finds it live.
            and not (verdict == "entry-limit" and self.kind == "leftover")
        ):
            # A round-start begin stopped short of a verdict: the held record keeps the
            # root unchanged; the root may be live, so no stale line, and only a begin
            # refused or failed after its sweep (exit 1, 2 or 3) names it.
            limit = "entry limit" if verdict == "entry-limit" else "time budget"
            if verdict == "budget" and self.kind == "leftover":
                # A later sweep renames a held aside back once it finds it live.
                self.left.append(self.display)
                return self.skip(
                    f"not judged: walk stopped at the {limit}; an earlier sweep could not delete it"
                )
            return self.held_skip(f"walk stopped at the {limit}")
        if verdict == "budget":
            # The walk itself ran out: the next round-start begin skips it while the record holds.
            self.cache_out[self.name] = self.budget_record(self.fst)
            self.left.append(self.display)
            return self.skip("sweep time budget spent")
        if verdict == "no-evidence" and not detail and self.empty_unmarked:
            verdict = "stale"  # dated by its own times in _vouch
        if verdict == "no-evidence" and self.empty_unmarked:
            # Something dated ahead was put into it after _vouch found it empty: no marker or
            # round vouches for it, so the next sweep judges what it now holds.
            return self.unjudged(REFILLED_REASON, again=True)
        if verdict == "fresh":
            return self._record_fresh(detail, facts)
        if verdict == "no-evidence":
            return self.unjudged_walk(_no_evidence_reason(detail), self.fd)
        if verdict in ("walk-limit", "entry-limit"):
            return self.unjudged_walk(verdict, self.fd)
        if verdict in ("mount-point", "unreadable"):
            return self.unjudged_walk(f"cannot judge: {detail}", self.fd, keep=_unreadable_keep(verdict, facts))
        if verdict in ("error", "persistent-error") and self.undeletable is not None:
            # The held record stays (cache_out) and acts at the next sweep: its advice, not "not recorded".
            return self._kept_unwalked(f"cannot judge: {detail}", self.undeletable)
        if verdict == "persistent-error":
            return self.unjudged(f"cannot judge: {detail}", tail=PERSISTENT_ERROR_TAIL)
        if verdict != "stale":
            return self.unjudged_walk(f"cannot judge: {detail}", self.fd, permanent=False)
        if self.undeletable is not None:
            return self._keep_held(self.undeletable)
        if self.dry_run:
            self.result["swept"].append(self.display)
            return True
        if self.out_of_time():
            # A round-start begin moves no root aside once its budget is spent, so
            # the budget never leaves a new aside behind; recorded like a walk that
            # ran out, so the next begin does not walk it first again.
            self.cache_out[self.name] = self.budget_record(self.fst)
            self.left.append(self.display)
            return self.skip("sweep time budget spent")

    def _record_fresh(self, detail, facts):
        if self.kind == "leftover" and self.found == self.tag and not self.dry_run:
            restored = self.restore_root()
            if restored is not None:
                if self.undeletable is not None:
                    # The held record follows the root back to its name.
                    self.cache_out[ROOT_PREFIX + self.tag] = {
                        key: value for key, value in self.cache_out.pop(self.name).items()
                        if key != "from_root"
                    }
                detail = _rebase_path(detail, self.display, restored)
                return self.skip(f"live: {detail}; restored to {restored}")
        if "first" in facts:
            # Record the live verdict, dated by the newest counted entry the walk
            # reached (not past now). A root whose evidence later stops counting
            # can turn stale sooner; begin leaves it until the record lapses, at
            # most one orphan age after that entry, the sweep command not.
            try:
                cst = os.fstat(self.fd)
            except OSError:
                pass
            else:
                self.cache_out[self.name] = {
                    "dev": cst.st_dev, "ino": cst.st_ino, "mtime_ns": cst.st_mtime_ns,
                    "ctime_ns": cst.st_ctime_ns, "reason": LIVE_REASON,
                    "when": min(facts["newest_dated"], _now()),
                }
                if self.undeletable is not None:
                    # Kept inside, not re-dated, so a later stale verdict keeps the root again.
                    self.cache_out[self.name]["held"] = self.undeletable
        return self.skip(f"live: {detail}")

    def _keep_held(self, held):
        """Keep a held root or aside this sweep's walk judged stale, with its
        remove-by-hand line; _held_record's copy of the record stays as it was."""
        reason = f"{held['reason']} (cached)"
        self.warnings.append(undeletable_warning(self.display, reason, held.get("root")))
        return self.skip(reason)

    def _held_guard(self):
        # Whatever the steps above decided, a root or aside an earlier sweep could not
        # delete is never moved aside or deleted: it is kept as a stale held root is,
        # with its record left as it was.
        if self.undeletable is not None:
            return self._keep_held(self.undeletable)

    def _move_aside(self):
        # A leftover too is moved into a new aside named with this sweeper's PID:
        # the rename picks one deleter, and the stamps then keep it active.
        self.new = f"{SWEEPING_PREFIX}{self.tag}-{os.getpid()}-{os.urandom(4).hex()}"
        self.new_display = os.path.join(self.pdisp, self.new)
        try:
            os.stat(self.new, dir_fd=self.parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        except OSError as exc:
            return self.kept_stale(f"cannot check sweep name {quoted(self.new)}: {_error_text(exc)}")
        else:
            return self.kept_stale(f"sweep name in use: {quoted(self.new)}")
        try:
            # No-replace where the platform has it, so an empty directory that
            # took the aside name since the check above is never replaced;
            # elsewhere check again just before the rename, as rename_back does.
            if not _rename_noreplace_at(self.name, self.new, self.parent_fd):
                if _name_taken_at(self.parent_fd, self.new):
                    return self.kept_stale(f"sweep name in use: {quoted(self.new)}")
                os.rename(self.name, self.new, src_dir_fd=self.parent_fd, dst_dir_fd=self.parent_fd)
        except FileNotFoundError:
            return self.skip("vanished")  # another sweeper moved or removed it first
        except FileExistsError:
            return self.kept_stale(f"sweep name in use: {quoted(self.new)}")
        except OSError as exc:
            return self.kept_stale(f"rename failed: {_error_text(exc)}")

        try:
            st2 = os.stat(self.new, dir_fd=self.parent_fd, follow_symlinks=False)
        except OSError as exc:
            # Still aside for all this sweep knows, so the line names the aside.
            error = OSError(exc.errno, exc.strerror, self.new_display)
            return self.fail(self.new_display, f"cannot check the aside after the rename: {_error_text(error)}")
        if (st2.st_dev, st2.st_ino) != (self.fst.st_dev, self.fst.st_ino):
            # The name held another directory by the time of the rename (a root
            # recreated by its live session): put it back, never leave it aside.
            if self.rename_back("changed before the rename", st2):
                self.skip("changed before the rename")
            return True
        # Stamp the aside so a concurrent sweeper reads it as active (_leftover_active);
        # the delete below re-stamps it at most once per STAMP_EVERY_SECONDS.
        self.stamp(self.fd)

    def _recheck(self):
        # Under the same deadline: one that runs out moves the root back for a later sweep.
        # It re-stamps the aside as it goes, so a long walk stays active to other sweepers.
        facts = {}
        verdict, detail = self.judge(
            self.fd, self.new_display, self.deadline, touch=lambda: self.stamp(self.fd), facts=facts
        )
        if verdict == "no-evidence" and self.kind == "leftover":
            verdict = "fresh" if detail == FUTURE_DETAIL else "stale"
        if verdict == "no-evidence" and not detail:
            try:
                if _is_empty_dir(self.fd):
                    # This root was judged idle past the orphan age before the move, and an
                    # empty directory holds nothing to lose: whatever emptied it since (its own
                    # session's prune --keep 0 or end, or anything else) left no entry whose age
                    # could keep it. A begin that still writes into it through a descriptor
                    # opened before the move checks its root's path again once it has made
                    # its round's directories, and refuses and removes them when the root has
                    # moved, so it reports no round this delete takes; a round made before the
                    # move keeps the root from being empty.
                    verdict = "stale"
            except OSError as exc:
                # Kept, renamed back and warned about below, like any re-check error.
                verdict, detail = _error_verdict(exc), f"{quoted(self.new_display)}: {_error_text(exc)}"
        if verdict in ("stale", "no-evidence") and self.empty_unmarked:
            # Only its emptiness let its own times date it: anything moved in since (old,
            # dated ahead or undatable) has no marker or round to vouch for it, so it goes
            # back unrecorded and the next sweep judges what it now holds.
            try:
                if not _is_empty_dir(self.fd):
                    verdict = "refilled"
            except OSError as exc:
                verdict, detail = _error_verdict(exc), f"{quoted(self.new_display)}: {_error_text(exc)}"
        if verdict != "stale":
            # The rename back's own warning names this verdict when the name is taken.
            if verdict == "budget":
                why = "sweep time budget spent at the re-check"
            elif verdict in ("walk-limit", "entry-limit"):
                why = f"{verdict} after rename"
            elif verdict in ("mount-point", "unreadable", "error", "persistent-error"):
                why = f"cannot judge after rename: {detail}"
            elif verdict == "no-evidence":
                why = _no_evidence_reason(detail, " after rename")
            elif verdict == "refilled":
                why = f"{REFILLED_REASON} after rename"
            else:
                why = "live after rename"
            if verdict == "fresh" and self.kind == "leftover" and self.found == self.tag:
                # As on the first walk: a live leftover goes back to its session's root name.
                restored = self.restore_root(self.new)
                if restored is not None:
                    detail = _rebase_path(detail, self.new_display, restored)
                    return self.skip(f"live after rename: {detail}; restored to {restored}")
            if not self.rename_back(why):
                return True  # still in the aside, so its details keep naming the aside
            # Back under its name: what the details name is there now, not in the aside.
            why = _rebase_path(why, self.new_display, self.display)
            detail = _rebase_path(detail, self.new_display, self.display)
            if verdict == "budget":
                # Keyed on its times after the move back: the rename and stamps changed them.
                try:
                    bst = os.stat(self.name, dir_fd=self.parent_fd, follow_symlinks=False)
                except OSError:
                    bst = None
                if bst is not None and (bst.st_dev, bst.st_ino) == (self.fst.st_dev, self.fst.st_ino):
                    self.cache_out[self.name] = self.budget_record(bst)
                self.left.append(self.display)
                return self.skip("sweep time budget spent")
            if verdict == "persistent-error":
                return self.unjudged(why, tail=PERSISTENT_ERROR_TAIL)
            if verdict != "fresh":
                return self.unjudged_walk(
                    why, self.fd, permanent=verdict not in ("error", "refilled"), keep=_unreadable_keep(verdict, facts)
                )
            return self.skip(f"live after rename: {detail}")

    def _delete(self):
        # A fresh root at the session's name (an older plugin's begin, a begin
        # after the aside sat unchanged for an hour or while it is dated more
        # than an hour ahead, a begin that cannot list the parent, or a mkdir by
        # hand) takes its session's heartbeat, not this aside: this aside is still
        # judged dead and deleted, but the loss of its rounds is reported. The
        # name is checked before and after the delete, since a long delete gives
        # the session time to return.
        fresh_root = ROOT_PREFIX + self.tag
        taken_before = _entry_at(self.parent_fd, fresh_root)
        self.owned = False
        stamped = []  # when the delete last stamped the aside; the first offer always stamps

        def touch():
            # Wall-clock time, as other sweepers judge the aside; a step either way re-stamps.
            now = _now()
            if not stamped or abs(now - stamped[0]) >= STAMP_EVERY_SECONDS:
                self.stamp(self.fd)
                stamped[:] = [now]

        left_marked = {}
        failures = remove_pinned_tree(
            self.parent_fd, self.new, self.fd, self.new_display, self.warnings, touch=touch, left_marked=left_marked,
        )
        if [item[1] for item in failures] == [ASIDE_MOVED]:
            # A begin took the aside back as its root, or it was moved, while this delete was stopped.
            outcome = self.renamed_away(deleting=True)
            self._warn_of_marked_rounds(left_marked)
            return outcome
        if failures:
            self._record_undeleted(failures)
            self._warn_of_marked_rounds(left_marked)
        else:
            self.result["swept"].append(self.display)
            taken_after = _entry_at(self.parent_fd, fresh_root)
            taken = "directory" if "directory" in (taken_before, taken_after) else taken_after or taken_before
            if taken is not None:
                self.warnings.append(fresh_root_warning(
                    self.display, os.path.join(self.pdisp, fresh_root), taken,
                    present=taken == taken_after,
                ))
        return None

    def _warn_of_marked_rounds(self, left_marked):
        """Name each round in left_marked (clear_dir_fd's) where it now is, while it is there and
        still marked: under the session's root name when that holds this directory, else
        under the aside's."""
        root_name = ROOT_PREFIX + self.tag
        name = root_name if _still_at(self.parent_fd, root_name, self.fst) else self.new
        for label, pinned in sorted(left_marked.items()):
            try:
                st = os.stat(os.path.join(name, label), dir_fd=self.parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                st = None  # cannot tell: warn
            if st is None or ((st.st_dev, st.st_ino) == pinned and _being_deleted(st)):
                self.warnings.append(
                    f"{WARNING_PREFIX}sweep removed nothing from round {quoted(os.path.join(self.pdisp, name, label))} "
                    "but left it marked as being deleted, because an entry of it vanished first or the mark "
                    "could not be taken off: the round may be whole, and its session's next begin or prune removes it, "
                    "so first copy what is still needed out of it to a place outside any review root"
                )

    def _record_undeleted(self, failures):
        for path, error in failures:
            self.fail(path, error)
        # Recorded so later sweeps keep the aside, with a line saying so, instead
        # of failing on it again at every sweep; a hit only ever keeps it. A delete
        # stopped only by transient errors (such as running out of descriptors) is
        # not recorded: a later sweep judges it again.
        transient = all(getattr(item, "errno", None) in TRANSIENT_ERRNOS for item in failures)
        # The record quotes a failure that lasts, never a one-off beside its by-hand advice.
        first = next(
            (item for item in failures if getattr(item, "errno", None) not in TRANSIENT_ERRNOS), failures[0]
        )
        restored = None
        try:
            ast = os.stat(self.new, dir_fd=self.parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError:
            ast = None
        if ast is not None:
            if (ast.st_dev, ast.st_ino) != (self.fst.st_dev, self.fst.st_ino):
                return  # as above: what is at the name now, if anything, was never judged
            record = {
                "dev": ast.st_dev, "ino": ast.st_ino, "mtime_ns": ast.st_mtime_ns,
                "ctime_ns": ast.st_ctime_ns,
                "reason": f"{CANNOT_DELETE_REASON}: {first[1]}", "when": _now(),
                "root": os.path.join(self.pdisp, ROOT_PREFIX + self.tag),
            }
            rel = os.path.relpath(first[0], self.new_display)
            if rel != os.curdir and not (rel == os.pardir or rel.startswith(os.pardir + os.sep)):
                try:
                    est = _lstat_beneath(self.parent_fd, os.path.join(self.new, rel))
                except OSError:
                    est = None
                if est is not None:
                    record["entry"] = {
                        "path": rel, "dev": est.st_dev, "ino": est.st_ino, "ctime_ns": est.st_ctime_ns,
                    }
            restored = _restore_undeleted_aside(
                self.parent_fd, self.new, self.new_display, self.tag, self.fst
            )
            if restored is None:
                if not transient:
                    self.cache_out[self.new] = record
            else:
                # The record moves with it (same device and inode). Later sweeps judge
                # the root first and honour the record only when it is stale, so a
                # session that resumes into it keeps it. The stamps after the rename
                # matter only to a record with no stuck entry, which needs all four.
                root_name = ROOT_PREFIX + self.tag
                record["root"] = os.path.join(self.pdisp, root_name)
                try:
                    rst = os.stat(root_name, dir_fd=self.parent_fd, follow_symlinks=False)
                except OSError:
                    rst = None
                if rst is not None and (rst.st_dev, rst.st_ino) == (
                    self.fst.st_dev, self.fst.st_ino
                ) and not transient:
                    record["mtime_ns"], record["ctime_ns"] = rst.st_mtime_ns, rst.st_ctime_ns
                    self.cache_out[root_name] = record
                # The failed entries now live under the restored root; an item
                # outside the aside (another entry's) is left as it is.
                for item in self.result["failed"]:
                    rel = os.path.relpath(item["path"], self.new_display)
                    if rel == os.curdir:
                        item["path"] = restored
                    elif not (rel == os.pardir or rel.startswith(os.pardir + os.sep)):
                        item["path"] = os.path.join(restored, rel)
                self.warnings.append(
                    f"review-scratch: warning: sweep could not delete {quoted(self.new_display)} and "
                    f"renamed it back to {quoted(restored)}, since its own marker names that session"
                )
        # After the rename-back, so the line names where the remainder is now.
        left = restored or self.new_display
        by_hand = f"remove it{UNDELETABLE_TAIL}"
        if transient:
            verdict = self._rest_verdict(left)
            if verdict == ("no-evidence", "") and restored is not None:
                # A sweep deletes such an aside, but keeps such a root.
                tail = f"nothing left in it has a date to judge, so {by_hand}"
            elif verdict in (("stale", ""), ("no-evidence", "")):
                tail = f"not recorded, so {ASIDE_AGAIN_TAIL if restored is None else JUDGED_AGAIN_TAIL}"
            elif verdict is not None and verdict[0] in ("unreadable", "mount-point"):
                tail = f"it holds a directory no sweep can judge, so {by_hand}"
            else:
                tail = f"not recorded, so {IDLE_AGAIN_TAIL}"
        else:
            tail = by_hand
        reason = f"{CANNOT_DELETE_REASON}: {first[1]}"
        if not _still_at(self.parent_fd, os.path.basename(left), self.fst):
            # Last, after every look by name above: no advice for a directory never judged.
            self.warnings.append(
                f"{WARNING_PREFIX}sweep could not delete the directory it judged stale, last at "
                f"{quoted(left)}: {quoted(reason)}; that name no longer holds it, or could not be "
                "checked, so the sweep has not judged what is there now"
            )
            return
        self.warnings.append(f"{UNJUDGED_PREFIX}{quoted(left)}{STALE_MARK}{quoted(reason)}; {tail}")

    def _rest_verdict(self, path):
        """The verdict on what a failed delete left at path, None when it cannot be told: each
        entry the delete removed re-dated the directory that held it, so the rest may read as
        live. The delete may have outlasted begin's budget, so the walk can run
        REST_WALK_SECONDS from here even when that budget is spent."""
        try:
            fd = os.open(
                os.path.basename(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.parent_fd
            )
        except OSError:
            return None
        try:
            deadline = self.deadline
            if deadline is not None:
                deadline = max(deadline, _monotonic() + REST_WALK_SECONDS)
            return self.judge(fd, path, deadline)
        finally:
            with contextlib.suppress(OSError):  # the answer stands
                os.close(fd)


def sweep_parent(parent, own_session, orphan_hours, dry_run, warnings, result=None,
                 deadline=None, left=None):
    """Remove other sessions' review roots under parent that are idle past the age.

    Returns {"swept": [paths], "skipped": [{path, reason}], "failed": [{path, error}]}.
    A caller-supplied result is filled in place, so it keeps what was already
    swept when the sweep raises partway. With a deadline (a _monotonic() value)
    no root's walk starts after it passes and a first walk stops at it; each
    such root is appended to left. Every aside of own_session is then kept too, since
    only a begin passes one. A root the budget leaves after walking it (a
    first walk that ran out, a stale root left unmoved, a re-check that ran out
    and moved it back) is recorded so the next budgeted sweep skips it (also
    appended to left) while the record holds, and visits it last once it lapses.
    """
    left = [] if left is None else left
    if result is None:
        result = {"swept": [], "skipped": [], "failed": []}
    if orphan_hours == 0:
        return result  # disabled: the parent is not even opened
    parent_fd, pdisp = open_sweep_parent(parent)
    try:
        try:
            parent_dev = os.fstat(parent_fd).st_dev
            with os.scandir(parent_fd) as entries:
                names = sorted(
                    entry.name
                    for entry in entries
                    if entry.name.startswith((ROOT_PREFIX, SWEEPING_PREFIX))
                )
        except OSError as exc:
            raise SweepParentRefusal(f"cannot read sweep parent {quoted(pdisp)}: {_error_text(exc)}") from exc
        threshold_s = orphan_hours * 3600
        own_fd = _open_own_root(parent_fd, own_session, parent_dev)
        try:
            seen = _sweep_cache_identity(own_fd) if own_fd is not None else None
            try:
                cache_in = _read_sweep_cache(own_fd, pdisp) if own_fd is not None else {}
            except OSError:  # a passing one: the file may be intact, so it is not written
                cache_in, seen = {}, object()
            cache_out = {}
            if deadline is not None:
                # Roots whose walk ran out last time go last, so one large root
                # cannot keep the others from ever being reached.
                names.sort(key=lambda item: cache_in.get(item, {}).get("reason") == BUDGET_REASON)
            for name in names:
                _sweep_one(
                    parent_fd, pdisp, name, own_session, parent_dev, threshold_s,
                    dry_run, warnings, result, cache_in, cache_out,
                    deadline=deadline, left=left,
                )
            if own_fd is not None and not dry_run:
                _write_sweep_cache(own_fd, cache_out, cache_in, seen, warnings)
        finally:
            if own_fd is not None:
                os.close(own_fd)
    finally:
        os.close(parent_fd)
    return result


def _lock_root(root_fd, root_real, command, deadline):
    """Take the lock that lets one begin, prune or end at a time work in a root, held
    until root_fd is closed or the process ends; False when root_real no longer names
    the open root, so the caller opens it again. Everything a command decides on must
    be read after this. Where the lock cannot be taken (any error but a busy one)
    the command goes on without it."""
    while True:
        busy = False
        try:
            fcntl.flock(root_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            busy = True
        except OSError:
            pass
        try:
            if _root_moved(root_fd, root_real):
                return False
        except OSError as exc:
            raise Refusal(f"cannot check root {quoted(root_real)}: {_error_text(exc)}")
        if not busy:
            return True
        if _monotonic() >= deadline:
            raise Refusal(
                f"another review-scratch command is working in root {quoted(root_real)}; {command} waited "
                f"{ROOT_LOCK_SECONDS:g} s and removed and made no round; re-run {command} once that command has ended"
            )
        time.sleep(ROOT_LOCK_RETRY_SECONDS)


def _open_locked_root(root_real, command):
    """Open and lock the root for end or prune; None when it is absent."""
    deadline = _monotonic() + ROOT_LOCK_SECONDS
    for _ in range(ROOT_LOCK_OPENS):
        root_state = path_state(root_real)
        if root_state is None:
            return None
        if not stat.S_ISDIR(root_state.st_mode):
            raise Refusal(f"root exists and is not a directory: {quoted(root_real)}")
        check_dir_safety(root_real, "root")
        try:
            root_fd = os.open(root_real, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise Refusal(f"cannot open root {quoted(root_real)}: {_error_text(exc)}")
        try:
            if _lock_root(root_fd, root_real, command, deadline):
                return root_fd
        except BaseException:
            os.close(root_fd)
            raise
        os.close(root_fd)
    raise Refusal(f"root moved while {command} was opening it: {quoted(root_real)}; re-run {command}")


def _root_moved(root_fd, root_real):
    """True unless root_real still names the root the command holds open (a path it
    cannot stat counts as moved); raises OSError when the open root cannot be read."""
    try:
        path_st = os.stat(root_real, follow_symlinks=False)
    except OSError:
        return True
    pinned_st = os.fstat(root_fd)
    return (path_st.st_dev, path_st.st_ino) != (pinned_st.st_dev, pinned_st.st_ino)


def ensure_root_at_path(root_fd, root_real, before_round=False, creating=False):
    """Refuse (exit 2) unless root_real still names the root begin holds open:
    another session's sweep may have moved it aside to delete it."""
    try:
        moved = _root_moved(root_fd, root_real)
    except OSError as exc:
        raise Refusal(f"cannot check root {quoted(root_real)}: {_error_text(exc)}")
    if moved:
        raise Refusal(root_moved_refusal(root_real, before_round, creating))


def root_moved_refusal(root, before_round=False, creating=False):
    """begin's refusal when its root left its path: while begin was opening it or
    reading its marker and rounds, (before_round) later, before begin could
    create the round, or (creating) while begin was creating it."""
    if creating:
        return (
            f"root moved while begin was creating the round (most likely another "
            f"session's sweep): {quoted(root)}; re-run begin"
        )
    if before_round:
        return (
            f"root moved before begin could create the round (most likely another "
            f"session's sweep): {quoted(root)}; re-run begin"
        )
    return (
        f"root moved while begin was opening or reading it (most likely another session's sweep): "
        f"{quoted(root)}; re-run begin"
    )


def _refuse_passing(exc):
    """Refuse for a passing error in begin's look for its own aside or its rename back: a
    begin that took it for no aside would make a fresh root and leave the rounds aside."""
    if exc.errno in TRANSIENT_ERRNOS:
        raise Refusal(
            "cannot look for, or rename back, an earlier root of this session that a sweep moved "
            f"aside: {_error_text(exc) if isinstance(exc, OSError) else exc}; re-run begin"
        ) from exc


def _own_tag_asides(root_real, session, failed):
    """(path, lstat) of each aside of this session's tag beside root_real, in name order:
    a directory of this user on the parent's device, whatever its permissions. Anything else at
    such a name is no root a sweep of this user moved. Empty when the parent cannot be read.
    failed is called with each error but a missing parent or aside.
    """
    parent = os.path.dirname(root_real)
    try:
        parent_dev = os.stat(parent).st_dev
        with os.scandir(parent) as entries:
            names = sorted(entry.name for entry in entries if entry.name.startswith(SWEEPING_PREFIX))
    except FileNotFoundError:
        return []
    except OSError as exc:
        failed(exc)
        return []
    asides = []
    for name in names:
        match = SWEEP_LEFTOVER_RE.fullmatch(name)
        if match is None or match.group(1) != session:
            continue
        aside = os.path.join(parent, name)
        try:
            st = os.lstat(aside)
        except FileNotFoundError:
            continue
        except OSError as exc:
            failed(exc)
            continue
        if stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and st.st_dev == parent_dev:
            asides.append((aside, st))
    return asides


def root_moved_line(root_fd, root_real, session, command="begin"):
    """A warning naming where the root begin (or command) holds now is, when root_real no longer
    names it, else None. The new place is found among this session's asides by the
    held directory's identity; another name is reported as unknown. The line ends with
    COPY_ADVICE, which _Progress.collected drops beside a line that has it.
    """
    try:
        held = os.fstat(root_fd)
    except OSError:
        return None
    try:
        named = os.lstat(root_real)
        if (named.st_dev, named.st_ino) == (held.st_dev, held.st_ino):
            return None
    except FileNotFoundError:
        pass
    except OSError:
        return None
    aside = next(
        (aside for aside, st in _own_tag_asides(root_real, session, lambda _exc: None)
         if (st.st_dev, st.st_ino) == (held.st_dev, held.st_ino)),
        None,
    )
    return (
        f"review-scratch: warning: root moved since {command} opened it: {quoted(root_real)} is at "
        f"{'an unknown place' if aside is None else quoted(aside)}; the paths given here name it as it was; {COPY_ADVICE}"
    )


def _open_to_others(st):
    return bool(st.st_mode & 0o077)


def _own_asides(root_real, session, errors=None):
    """[(path, lstat, used, unread)] of the asides a sweep made of this session's root,
    in name order: the one rule begin's refusal, restore_own_aside and
    own_aside_warnings share. An aside whose own marker names another session is
    not one of them.

    used is the marker's mtime, which only the session's own begin, end and prune
    set (their heartbeat; a sweeper's stamps, renames and deletes leave it). One dated
    ahead says nothing but that the session used the aside: it ranks below every
    other date, above the -inf of an aside with no marker. unread is
    None for an aside begin can rename back (its marker names the session, or it
    has none and only its name carries the tag), else why its marker cannot be read,
    that it is not a session tag, which names no other session either, or that the aside
    has a group or other permission, so others may have changed it. An error that
    hides an aside goes to the list errors; without that list any passing error refuses
    (_refuse_passing).
    """
    asides = []
    failed = _refuse_passing if errors is None else errors.append
    for aside, st in _own_tag_asides(root_real, session, failed):
        used, unread = float("-inf"), None
        try:
            fd = os.open(aside, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue  # gone since the listing
        except OSError as exc:
            if errors is None:
                _refuse_passing(exc)
            asides.append((aside, st, used, f"cannot open it: {_error_text(exc)}"))
            continue
        try:
            found = read_session_marker_at(fd, aside, owned=True)
            if found is not None and found != session:
                if SESSION_RE.fullmatch(found):
                    continue
                unread = "its marker is not a session tag"
            elif found is not None:
                refreshed = os.stat(SESSION_MARKER, dir_fd=fd, follow_symlinks=False).st_mtime
                used = refreshed if refreshed <= _now() + FUTURE_SLACK_SECONDS else -sys.float_info.max
        except (OSError, Refusal) as exc:
            if errors is None:
                _refuse_passing(exc)
            unread = _error_text(exc) if isinstance(exc, OSError) else str(exc)
        finally:
            with contextlib.suppress(OSError):  # the answer stands
                os.close(fd)
        if unread is None and _open_to_others(st):
            unread = "it has a group or other permission"
        asides.append((aside, st, used, unread))
    return asides


def _aside_to_restore(asides):
    """The path of the aside, of _own_asides' list, that begin renames back: the most
    recently used one whose marker names this session or that has none, the aside's
    own times breaking a tie; None when there is none."""
    ranked = [
        (used, max(st.st_mtime, st.st_ctime), aside) for aside, st, used, unread in asides if unread is None
    ]
    return max(ranked, key=lambda item: item[:2])[2] if ranked else None


# A rename changes no date a sweep judges by; begin would refresh the marker too, but prunes.
REFRESH_ADVICE = f"at once run {REFRESH_COMMAND} on it, which only puts off its deletion by another session's sweep"
# No list of the rounds that survive: --keep, short free space or a started delete can take any of them.
COPY_BEFORE_SWEEP = "run no sweep before that copy, even if another line says to"
COPY_ADVICE = (
    "a later begin, prune or sweep can delete any round in an aside, renamed back or not, so once no sweep is running, "
    "first copy every round you still need out of every aside of this session to a place outside any review root; "
    + COPY_BEFORE_SWEEP
)


def active_aside_refusal(root_real, session):
    """begin's refusal when its root is absent and an aside a sweep made of it changed
    lately, or None. It promises to rename the aside back only when begin would.

    A sweep renames a root it judged idle to SWEEPING_PREFIX + TAG + '-PID-HEX'
    and re-stamps it while it re-checks and deletes it, so only an aside of this
    session's tag with no group or other permission counts (a sweep keeps any other, and the
    chmod that opened it changed its ctime), and only while its later
    of mtime and ctime is under LEFTOVER_ACTIVE_SECONDS old and at most
    FUTURE_SLACK_SECONDS ahead. An older aside (a sweeper that died) or one dated
    further ahead (a clock set back) does not count, or every begin of this
    session would refuse until another session swept it. A parent that cannot be
    listed or an entry that cannot be inspected counts as holding none, except for a
    passing error, which refuses.
    """
    asides = _own_asides(root_real, session)
    active = next(((aside, used, unread) for aside, st, used, unread in asides if _leftover_active(st) and not _open_to_others(st)), None)
    if active is None:
        return None
    aside, used, unread = active
    start = (
        f"root moved aside by a sweep: {quoted(root_real)} is at {quoted(aside)}; the sweep may still be "
        f"running, or may have died or failed; re-run begin once that path is gone or "
        f"has been unchanged for {LEFTOVER_ACTIVE_SECONDS / 3600:g} h"
    )
    restored = _aside_to_restore(asides)
    if aside == restored:
        return (
            f"{start}, when begin renames it back to {quoted(root_real)}; {COPY_ADVICE}; "
            f"to go on without that wait, then rename the aside back yourself and {REFRESH_ADVICE}"
        )
    if unread is not None:
        why = unread
    elif used <= -sys.float_info.max:  # _own_asides' ranks for no date and for one ahead
        why = "its session marker is missing, empty or dated ahead, so nothing shows when it was last used"
    else:
        why = "another was used more recently"
    other = "" if restored is None else f", but renames {quoted(restored)} back instead"
    return f"{start}; begin will not rename it back ({why}){other}; {COPY_ADVICE}"


def _look_failed_warning(exc):
    error = quoted(f"{type(exc).__name__}: {_error_text(exc)}")
    # A failed look can hide an aside, which the sweep command would delete.
    return f"review-scratch: warning: could not look for other roots of this session: {error}; {COPY_ADVICE}"


def _advice_once(lines):
    """lines without the COPY_ADVICE that ends any after the first that gives it."""
    kept, given = [], False
    for line in lines:
        kept.append(line.removesuffix(f"; {COPY_ADVICE}") if given else line)
        given = given or COPY_BEFORE_SWEEP in line
    return kept


def own_aside_warnings(root_real, session, emptied=None):
    """The warning naming every aside of this session's root (_own_asides), whatever
    its age, when a sweep left any, and one for each error that can hide an aside.
    The directory at the root's name is left out (a sweep can move the root aside and back
    during the look), and so is emptied, the stat of a root with nothing left in it.

    When a different root holds the root's name, no aside may be renamed
    back over it; what is needed is copied out instead, and one that begin does not rename
    back (_own_asides' unread) is named with that reason. With no root, what is
    needed is copied out of every aside first; then one can be renamed back, but none
    with such a reason.
    """
    errors = []
    found = _own_asides(root_real, session, errors)
    failed = [_look_failed_warning(exc) for exc in errors]
    root_present, left_out = True, [] if emptied is None else [emptied]
    try:
        left_out.append(os.lstat(root_real))
    except FileNotFoundError:
        root_present = False
    except OSError:
        pass  # no sign that the name is free
    found = [item for item in found if not any(os.path.samestat(item[1], st) for st in left_out)]
    unreadable = [f"{quoted(aside)} ({unread})" for aside, _, _, unread in found if unread is not None]
    if root_present:
        asides = [quoted(aside) if unread is None else f"{quoted(aside)} ({unread})" for aside, _, _, unread in found]
    else:
        asides = [quoted(aside) for aside, _, _, unread in found if unread is None]
    warning = _aside_warning(root_real, asides, root_present, len(found) - len(unreadable)) if asides else None
    if root_present or not unreadable:
        return _advice_once(failed if warning is None else [warning, *failed])
    if warning is None:
        warning = f"review-scratch: warning: root moved aside by a sweep: {quoted(root_real)} is absent"
    return _advice_once([
        f"{warning}; begin will not rename back {', '.join(unreadable)}" + ("" if asides else f"; {COPY_ADVICE}"),
        *failed,
    ])


def _aside_warning(root_real, asides, root_present, judged):
    """own_aside_warnings' text for asides, each quoted (with why begin does not rename it
    back, if so), that can be renamed back, or only copied out of when root_present.
    Begin can pass over the one with the latest rounds, so none is called older. judged
    counts those with no such reason: no sweep judges one with a reason, so only the
    others are said to be at risk from one."""
    if len(asides) == 1:
        which, it = "the aside", "the aside"
    else:
        which, it = "an aside" if judged == len(asides) else "an aside named without a reason", "that aside"
    risk = "" if not judged else (
        f"; once {which} has been unchanged for {LEFTOVER_ACTIVE_SECONDS / 3600:g} h, a sweep can "
        f"discard it when it judges {it} idle"
    )
    if len(asides) > 1:
        listed = ", ".join(asides)
        if root_present:
            return (
                f"review-scratch: warning: root moved aside by a sweep: other roots of this "
                f"session are at {listed} while {quoted(root_real)} holds a different root; the asides may hold "
                f"later rounds than that root; the sweeps may "
                f"still be running, or may have died or failed; once no sweep is running, copy "
                f"what you need out of them to a place outside any review root; {COPY_BEFORE_SWEEP}; never rename one over {quoted(root_real)}: that "
                f"fails, or puts the aside inside that root{risk}"
            )
        return (
            f"review-scratch: warning: root moved aside by a sweep: roots of this "
            f"session are at {listed} while {quoted(root_real)} is absent; the sweeps may still be "
            f"running, or may have died or failed; {COPY_ADVICE}; then rename one back to {quoted(root_real)}, never over "
            f"it once it exists, and {REFRESH_ADVICE}, or leave them: a begin run after they have been unchanged "
            f"for {LEFTOVER_ACTIVE_SECONDS / 3600:g} h renames the most recently used one back itself"
        )
    aside = asides[0]
    if root_present:
        return (
            f"review-scratch: warning: root moved aside by a sweep: another root of this "
            f"session is at {aside} while {quoted(root_real)} holds a different root; the aside may hold "
            f"later rounds than that root; the sweep may still "
            f"be running, or may have died or failed; once no sweep is running, copy what you "
            f"need out of it to a place outside any review root; {COPY_BEFORE_SWEEP}; never rename it over {quoted(root_real)}: that fails, or "
            f"puts the aside inside that root{risk}"
        )
    return (
        f"review-scratch: warning: root moved aside by a sweep: {quoted(root_real)} is at {aside}; "
        f"the sweep may still be running, or may have died or failed; {COPY_ADVICE}; then rename the aside back to "
        f"{quoted(root_real)} and {REFRESH_ADVICE}, or leave it: a begin run after it has been unchanged "
        f"for {LEFTOVER_ACTIVE_SECONDS / 3600:g} h renames it back itself"
    )


def restore_own_aside(root_real, session, progress):
    """Rename this session's most recently used aside back to the absent root's
    name, never replacing anything at that name (where no native no-replace
    rename exists (renameat2 on Linux, renameatx_np on macOS), or the
    filesystem refuses it (ENOSYS, EINVAL, ENOTSUP or EOPNOTSUPP), it checks
    that name and then renames, so an empty directory made there between the
    two is replaced): the aside's path, or None when there is none to rename
    back (_aside_to_restore) or the rename fails (begin then makes a fresh root). A
    passing error refuses instead (_refuse_passing).
    Sets progress.restored as soon as it has renamed one, so begin's warning is
    printed on every exit from there on, one on the close here included, and
    progress.restored_id, so begin refuses another directory at the root's name.

    Called only once no aside of this session is active, so no live sweeper is
    working in it; one that has walked it but not yet moved it finds its name
    gone and skips it as vanished. A sweeper stopped mid-delete for over an hour
    (a suspended host) and resumed after this rename still removes, before its
    next aside check stops it, the one entry it had just checked or up to
    GUARD_EVERY_UNLINKS files of the directory it was emptying, or gives the one
    directory it was entering the owner permissions it lacks (see remove_pinned_tree).
    """
    asides = _own_asides(root_real, session)
    aside = _aside_to_restore(asides)
    if aside is None:
        return None
    aside_id = next((st.st_dev, st.st_ino) for path, st, _, _ in asides if path == aside)
    try:
        parent_fd = os.open(os.path.dirname(root_real), os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        _refuse_passing(exc)
        return None
    name, target = os.path.basename(aside), os.path.basename(root_real)
    try:
        if not _rename_noreplace_at(name, target, parent_fd):
            try:  # not _name_taken_at: an error is no sign that the name is taken
                os.stat(target, dir_fd=parent_fd, follow_symlinks=False)
                return None
            except FileNotFoundError:
                os.rename(name, target, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        progress.restored = (
            f"review-scratch: warning: begin renamed {quoted(aside)}, an earlier root of "
            f"this session that a sweep moved aside, back to {quoted(root_real)}"
        )
        progress.restored_id = aside_id
    except OSError as exc:
        _refuse_passing(exc)
        return None
    finally:
        os.close(parent_fd)
    return aside


def prune_absent_root(root_real, session, keep):
    """prune's report for an absent root, naming this session's aside when a sweep left one."""
    warnings = own_aside_warnings(root_real, session)
    sys.stderr.write(f"review-scratch: prune keep={keep} kept=- pruned=- skipped=-\n")
    for warning in warnings:
        sys.stderr.write(warning + "\n")
    return OK


def _rebase_path(text, old, new):
    """text with each mention of path old, bare or as quoted() writes it, naming new
    instead; only a whole path component matches, so a longer sibling name is kept."""
    for src, dst in ((old, new), (quoted(old)[1:-1], quoted(new)[1:-1])):
        text = re.sub(re.escape(src) + r"""(?=/|"|'|$)""", lambda _match, dst=dst: dst, text)
    return text


def _no_evidence_reason(detail, suffix=""):
    """The keep reason for a no-evidence verdict; detail names future-dated contents."""
    reason = NO_EVIDENCE_REASON + suffix
    return f"{reason}: {detail}" if detail else reason


def mismatch_tail(found):
    """The advice for a root kept because its marker names another session: that
    session when the marker holds a tag, else what the marker reads, cut short."""
    if SESSION_RE.fullmatch(found):
        return f"its marker names session {quoted(found)}; remove it by hand once that session is dead"
    shown = quoted(found[:MARKER_QUOTE_MAX])
    if len(found) > MARKER_QUOTE_MAX:
        shown += f" (cut to its first {MARKER_QUOTE_MAX} characters)"
    return (
        f"its marker reads {shown}, which is not a session tag; remove it by hand once "
        "no session is using it"
    )


def unjudged_warning(path, reason, again=False, tail=None):
    """The line for a root the sweep kept without reaching a liveness verdict;
    again marks a keep that is not recorded for a transient error, which a later
    sweep judges again; tail replaces the advice."""
    if again:
        return (
            f"{UNJUDGED_PREFIX}{quoted(path)}{UNJUDGED_MARK}{reason}; "
            f"not recorded, so {JUDGED_AGAIN_TAIL}"
        )
    if tail is not None:
        return f"{UNJUDGED_PREFIX}{quoted(path)}{UNJUDGED_MARK}{reason}; {tail}"
    return f"{UNJUDGED_PREFIX}{quoted(path)}{UNJUDGED_MARK}{reason}; {unjudged_advice(reason)}"


def record_advice(record):
    """The advice the keep that wrote record gives, rebuilt from its stored fields
    through the same builders, so a root kept on an error while it carries the
    record is advised as the record's own keep line advises it, except that it says
    what the record saw, not what is there now (an empty root "was empty when
    recorded"), and that a mismatch record's advice names no session: the marker,
    not read now, may name another one since. A record with no (or an invalid)
    "tail" gets the advice its reason alone gives (a mismatch record the
    untagged-marker advice)."""
    reason = record["reason"]
    if reason == BUDGET_REASON:
        return BUDGET_RECORD_ADVICE
    if reason == LIVE_REASON:
        return LIVE_RECORD_ADVICE
    tail = record.get("tail")
    if tail == "empty-young":
        return EMPTY_YOUNG_RECORD_ADVICE
    if tail == "empty-future":
        return EMPTY_FUTURE_RECORD_ADVICE
    if tail == "mismatch":
        return MISMATCH_RECORD_ADVICE
    if tail == "mismatch-untagged" or reason == MARKER_MISMATCH_REASON:
        # A mismatch record with no valid tail may be of a live session's marker: never
        # "once its session is dead".
        return UNTAGGED_MARKER_TAIL
    return unjudged_advice(reason)


def mismatch_keep(found):
    """The record field for a root kept because its marker reads found: whether that
    is a session tag, never the tag, which no later line may name (record_advice)."""
    return {"tail": "mismatch" if SESSION_RE.fullmatch(found) else "mismatch-untagged"}


def unjudged_advice(reason):
    """What removes a root kept without a verdict for reason, as its line ends."""
    if reason.startswith(ENTRY_LIMIT_REASON):
        # Only a round-start begin caps a walk's entries; the sweep command judges it.
        return ENTRY_LIMIT_TAIL
    if reason == NEW_ROOT_REASON:
        return f"another session's begin may still be making it, so {JUDGED_AGAIN_TAIL}"
    later = (
        ", or a later sweep removes it once those dates plus the orphan age pass"
        if FUTURE_DETAIL in reason and not reason.startswith(NO_MARKER_REASON) else ""
    )
    return f"remove it by hand once its session is dead{later}"


def sweep_stopped_warning(exc, result, dry_run=False):
    """The warning for a sweep that raised, giving the error's type name when it has
    no message, and the message JSON-quoted when a character in it is not printable
    (a newline would split the line); names the roots it had already removed (under
    --dry-run, the roots it would have removed)."""
    reason = _error_text(exc)
    reason = type(exc).__name__ if not reason else reason if reason.isprintable() else quoted(reason)
    if not result["swept"]:
        return f"review-scratch: warning: sweep stopped: {reason}"
    done = "would sweep" if dry_run else "already swept"
    return f"review-scratch: warning: sweep stopped: {reason}; {done}: {', '.join(quoted(path) for path in result['swept'])}"


def undeletable_warning(path, reason, root=None):
    """The line for a stale root or aside an earlier sweep failed to delete, kept from the cache.

    path is the root or aside as it is named now, which is what to remove; root is the
    session root an aside came from (named by the aside's tag; it may exist again).
    """
    was = (
        f" (the session root it came from: {quoted(root)})"
        if isinstance(root, str) and root != path else ""
    )
    return (
        f"{UNJUDGED_PREFIX}{quoted(path)}{was}{STALE_MARK}{quoted(reason)}; "
        f"an earlier sweep could not delete it, so remove {quoted(path)}{UNDELETABLE_TAIL}"
    )


def stale_kept_warning(path, reason):
    """The line for a stale root the sweep judged but could not remove this time."""
    return f"{UNJUDGED_PREFIX}{quoted(path)}{STALE_MARK}{reason}{STALE_RETRY_TAIL}"


def _is_left_aside_line(line):
    """True for a warning that ends '; left as "ASIDE" because "NAME" exists', with
    both names decoded as JSON strings and nothing after the tail."""
    decoder = json.JSONDecoder()
    start = line.find(LEFT_ASIDE_MARK)
    while start != -1:
        try:
            aside, end = decoder.raw_decode(line, start + len(LEFT_ASIDE_MARK))
            if isinstance(aside, str) and line.startswith(LEFT_ASIDE_JOIN, end):
                name, end = decoder.raw_decode(line, end + len(LEFT_ASIDE_JOIN))
                if isinstance(name, str) and line[end:] == LEFT_ASIDE_TAIL:
                    return True
        except ValueError:
            pass
        start = line.find(LEFT_ASIDE_MARK, start + 1)
    return False


def kept_line_kind(line):
    """The kind of a sweep line that names a kept root: "unjudged", "stale-transient"
    (a stale root whose delete stopped only on transient errors), "stale-later" (such a
    root that the next sweep may not delete), "stale-retry", "undeletable", "left-aside",
    or None for any other line.

    It decodes the quoted path after UNJUDGED_PREFIX and reads what follows it, so
    a path, reason or error that holds another kind's mark or tail counts once; a
    left-aside line is read from its quoted aside and name to the line's end. A line
    with neither mark after its path is no kind of kept root.
    """
    if not line.startswith(UNJUDGED_PREFIX):
        if line.startswith(WARNING_PREFIX) and _is_left_aside_line(line):
            return "left-aside"
        return None
    try:
        _path, end = json.JSONDecoder().raw_decode(line, len(UNJUDGED_PREFIX))
    except ValueError:
        return None
    if line.startswith(UNJUDGED_MARK, end):
        return "unjudged"
    if STALE_MARK not in line[end:]:  # undeletable_warning can name the root an aside came from before it
        return None
    if line.endswith(JUDGED_AGAIN_TAIL):
        return "stale-transient"
    if line.endswith((IDLE_AGAIN_TAIL, ASIDE_AGAIN_TAIL)):
        return "stale-later"
    if line.endswith(STALE_RETRY_TAIL):
        return "stale-retry"
    if line.endswith(UNDELETABLE_TAIL):
        return "undeletable"
    return None


def _beneath(path, pdisp):
    """path relative to the sweep parent (the root's name and the path inside
    it), or path itself when it is not under the parent."""
    rel = os.path.relpath(path, pdisp)
    return path if rel == os.pardir or rel.startswith(os.pardir + os.sep) else rel


def sweep_summary_line(pdisp, hours, dry_run, result):
    base = (
        f"review-scratch: sweep parent={quoted(pdisp)} orphan_hours={_hours_text(hours)} "
        f"dry_run={'yes' if dry_run else 'no'} "
    )
    if hours == 0:
        return base + "swept=- skipped=- failed=- (disabled)"
    # Names (any entry in a shared parent, or a path inside a root), reasons and
    # errors can hold any character, so each is JSON-quoted: a ';' or ',' outside
    # the quotes ends an item, and a newline cannot split the line.
    swept = ",".join(quoted(os.path.basename(path)) for path in result["swept"]) or "-"
    skipped = ";".join(
        f"{quoted(os.path.basename(item['path']))}({quoted(item['reason'])})"
        for item in result["skipped"]
    ) or "-"
    failed = ";".join(
        f"{quoted(_beneath(item['path'], pdisp))}: {quoted(item['error'])}"
        for item in result["failed"]
    ) or "-"
    return base + f"swept={swept} skipped={skipped} failed={failed}"


def sweep_failed_lines(result):
    """One full-path line per entry the sweep failed to delete."""
    return [
        f"review-scratch: warning: sweep failed {quoted(item['path'])}: {quoted(item['error'])}"
        for item in result["failed"]
    ]


def cmd_sweep(args):
    if not SWEEP_TAG_RE.fullmatch(args.session):
        raise UsageError(f"sweep --session must be exactly 8 lowercase hex characters: {args.session!r}")
    hours = resolve_orphan_hours(args.orphan_hours)
    if hours == 0:
        # A disabled sweep never touches the disk, but a malformed --parent is
        # still the caller's mistake. begin does not come through here.
        check_sweep_parent_arg(args.parent)
    warnings = []
    result = {"swept": [], "skipped": [], "failed": []}
    try:
        result = sweep_parent(args.parent, args.session, hours, args.dry_run, warnings, result)
    except Exception as exc:
        for warning in warnings:
            sys.stderr.write(warning + "\n")
        for line in sweep_failed_lines(result):
            sys.stderr.write(line + "\n")
        if result["swept"] or result["failed"]:
            sys.stderr.write(sweep_stopped_warning(exc, result, args.dry_run) + "\n")
        raise
    print(json.dumps({**result, "dry_run": bool(args.dry_run)}))
    sys.stderr.write(
        sweep_summary_line(os.path.normpath(args.parent), hours, args.dry_run, result) + "\n"
    )
    for line in [*warnings, *sweep_failed_lines(result)]:
        sys.stderr.write(line + "\n")
    return DELETE_FAILED if result["failed"] else OK


def cmd_end(args, progress=None):
    progress = _Progress() if progress is None else progress
    validate_label(args.label)  # usage errors (exit 1) before any safety refusal
    # The checked path is resolved once: every later operation uses it, so
    # retargeting a symlinked --root component cannot move the marker read, the
    # round check or the delete to another tree.
    root_real = validate_root(args.root, args.session)
    round_dir = os.path.join(root_real, args.label)
    warnings = progress.warnings
    failures = []
    deleting = False
    root_fd = _open_locked_root(root_real, "end")
    if root_fd is None:
        status = f"absent={quoted(round_dir)}"
        warnings.extend(own_aside_warnings(root_real, args.session))
    else:
        try:
            root_st = os.fstat(root_fd)  # before the delete: an error here removes nothing
            check_dir_safety_fd(root_fd, "root", root_real)
            check_session_at(root_fd, root_real, args.session)
            refresh_session_marker_at(root_fd, root_real, args.session, warnings)
            private = root_is_private(root_fd)
            round_state = path_state_at(root_fd, args.label, round_dir)
            if round_state is None:
                status = f"absent={quoted(round_dir)}"
                # A fresh root may have taken the name of one a sweep moved aside.
                warnings.extend(own_aside_warnings(root_real, args.session))
            else:
                if not stat.S_ISDIR(round_state.st_mode):
                    raise Refusal(
                        f"round is not a plain directory inside the root: {quoted(round_dir)}"
                    )
                check_dir_safety(round_dir, "round", private_root=private, dir_fd=root_fd)
                deleting = True
                # As in prune: a failed path that is gone by now is not a leftover.
                failures = leftovers_still_present(
                    safe_remove_at(root_fd, args.label, round_dir, warnings), root_fd, root_real
                )
                status = (
                    f"removed={quoted(round_dir)}" if not failures else f"left={quoted(round_dir)}"
                )
            place = _root_at_name(root_real, root_st)
            if place != "here":
                warnings.append(_moved_root_warning(root_real, place, "end command"))
        except Exception:
            progress.root_moved = root_moved_line(root_fd, root_real, args.session, "end")
            raise
        finally:
            if deleting:
                state = "left" if _name_taken_at(root_fd, args.label) else "removed"
                progress.ended = f"{state}={quoted(round_dir)}{format_failures(failures)}"
            os.close(root_fd)
    sys.stderr.write(f"review-scratch: end {args.label} {status}{format_failures(failures)}\n")
    for warning in warnings:
        sys.stderr.write(warning + "\n")
    return DELETE_FAILED if failures else OK


def cmd_prune(args, progress=None):
    progress = _Progress() if progress is None else progress
    validate_keep(args.keep)  # usage errors (exit 1) before any safety refusal
    root_real = validate_root(args.root, args.session)
    root_fd = _open_locked_root(root_real, "prune")
    if root_fd is None:
        return prune_absent_root(root_real, args.session, args.keep)
    warnings = progress.warnings
    pins = {}  # label: descriptor holding a round prune is about to remove; see remove_listed_rounds
    try:
        root_st = os.fstat(root_fd)
        if args.keep == 0:
            progress.left_root = (root_real, root_st)
        check_dir_safety_fd(root_fd, "root", root_real)
        check_session_at(root_fd, root_real, args.session)
        refresh_session_marker_at(root_fd, root_real, args.session, warnings)
        private = root_is_private(root_fd)
        try:
            stats = {}
            candidates, scan_warnings, skipped = scan_rounds(
                root_real, root_fd, stats, "prune", keeps_root=args.keep == 0
            )
        except OSError as exc:
            raise Refusal(f"cannot read root {quoted(root_real)}: {_error_text(exc)}")
        # A skipped entry gone since the listing keeps nothing. keep 0 in a private root
        # removes a stray non-directory whatever its name, so a round-like file never
        # strands the root.
        non_dirs = {name: _not_a_directory_warning(os.path.join(root_real, name)) for name in skipped}
        strays = {
            name for name in skipped
            if args.keep == 0 and private and _is_non_dir_at(root_fd, name)
            or non_dirs[name] in scan_warnings and not _name_taken_at(root_fd, name)
        }
        skipped = [name for name in skipped if name not in strays]
        stray_warnings = {non_dirs[name] for name in strays}
        scan_warnings = [item for item in scan_warnings if item not in stray_warnings]
        warnings.extend(scan_warnings)
        # Mirror begin's slot accounting: an unsafe round never consumes or
        # displaces a safe one.
        safe_candidates = []
        for item in candidates:
            reason = dir_unsafe_reason(item[0], private_root=private, dir_fd=root_fd)
            if reason is None:
                safe_candidates.append(item)
            else:
                report_unsafe(item[0], reason, warnings)
                skipped.append(item[1])
        # A round whose delete some command started never fills a kept slot: it is removed.
        kept = [item for item in safe_candidates if not _being_deleted(stats[item[1]])][: args.keep]
        doomed = [item for item in safe_candidates if item not in kept]
        pruned = progress.pruned
        failures = progress.failures
        unsafe_left = False
        removed_other = []
        foreign = []
        # Only the rounds it removes are held open, and only once the kept slots are known.
        checks = {}
        listed, late = remove_listed_rounds(
            root_fd, doomed, stats, pins, "prune", warnings, failures, pruned, keeps_root=args.keep == 0,
            checks=checks,
        )
        skipped.extend(late)
        main_pruned = len(pruned)  # the children pass appends each round its retry removes
        if args.keep == 0:
            unsafe_left = prune_root_children(
                root_fd, root_real, private, pruned, skipped, failures, warnings,
                listed=listed, removed=removed_other, foreign=foreign, pins=pins, checks=checks,
            )
        # A failed path that is gone by now (removed by the children pass's retry,
        # or by anyone else) is not a leftover.
        failures[:] = leftovers_still_present(failures, root_fd, root_real)
        kept = [item for item in kept if present_at(root_fd, root_real, item[0])]  # as begin's kept=
        # Those, and any listed round gone since, in listing order.
        pruned[main_pruned:] = [
            path for path, label, _ in doomed
            if label in listed and path not in pruned[:main_pruned]
            and not present_at(root_fd, root_real, path)
        ]
        _drop_finished_warnings(warnings, pruned, "prune")
        if args.keep == 0 and not unsafe_left and not failures and not _left_unmarkable(root_fd, root_real, foreign):
            # The children pass kept the marker for a failure that is gone by now.
            try:
                os.unlink(SESSION_MARKER, dir_fd=root_fd)
            except FileNotFoundError:
                pass
            except OSError as exc:
                failures.append(
                    (os.path.join(root_real, SESSION_MARKER), f"{type(exc).__name__}: {_error_text(exc)}")
                )
        if args.keep == 0 and not _name_taken_at(root_fd, SESSION_MARKER):
            # Removed just above, or by anyone else since this run wrote it.
            _drop_recreated_warning(warnings, root_real)
        if foreign:
            unsafe_left = True  # the root stays, with or without its marker
        gone = False
        emptied = args.keep == 0 and not unsafe_left and not failures
        if emptied:
            if sys.platform == "darwin":
                # An open directory cannot be removed there, so the lock ends here: a begin
                # that waited for it can write its marker first, and the root is then left,
                # or finds the root gone and opens it again or refuses. No round is lost.
                closing, root_fd = root_fd, None  # before the close: a failing one is not repeated below
                os.close(closing)
            root_failures, gone = rmdir_root(root_real, root_st, progress)
            failures.extend(root_failures)
    except Exception as exc:
        # An exit 5 under --keep 0 says it through left_root; no refusal comes once root_fd is None.
        if args.keep > 0 or isinstance(exc, Refusal):
            progress.root_moved = root_moved_line(root_fd, root_real, args.session, "prune")
        raise
    finally:
        release_pins(pins)
        if root_fd is not None:
            os.close(root_fd)
    # Before the last look at where the root is, so that look stays the last.
    aside_warnings = own_aside_warnings(root_real, args.session, root_st if emptied else None)
    root_report = ""
    if args.keep == 0:
        root_line = place = None
        if unsafe_left or failures:
            place, entries = look_at_left_root(root_real, root_st)
            gone = place == "gone"
            _name_left_entries(root_real, entries or [], listed, pruned, failures, foreign, warnings)
            if place == "here":
                root_line = left_root_warning(root_real, entries)
            elif place == "replaced":
                root_line = _moved_root_warning(root_real, place)
        if foreign:
            # Under a replaced root's path each would name a path in the new directory.
            replaced = place == "replaced"
            warnings.append(
                f"review-scratch: warning: prune kept {'the root it opened at' if replaced else 'root'} "
                f"{quoted(root_real)}: it holds entries that are not rounds or review-scratch files: "
                + ", ".join(quoted(os.path.basename(path) if replaced else path) for path in foreign)
            )
        if root_line is not None:
            warnings.append(root_line)
        progress.left_root = None  # said above, or nothing to say
        if gone and (unsafe_left or failures):
            root_report = " root=gone"
            warnings.append(_moved_root_warning(root_real, "gone"))
        elif unsafe_left or failures:
            root_report = " root=left"
        elif gone:
            root_report = " root=gone"
            warnings.append(
                f"review-scratch: warning: root {quoted(root_real)} was moved aside or removed during the"
                " prune; if a sweep moved it aside, that sweep can delete at any moment"
                " anything put there after prune last listed it"
            )
        else:
            root_report = " root=removed"
    else:
        place = _root_at_name(root_real, root_st)
        if place != "here":
            warnings.append(_moved_root_warning(root_real, place))
    warnings.extend(aside_warnings)
    kept_labels = ",".join(label for _, label, _ in kept) or "-"
    pruned_labels = label_list(pruned)
    skipped_labels = ",".join(skipped) or "-"
    sys.stderr.write(
        f"review-scratch: prune keep={args.keep} kept={kept_labels} "
        f"pruned={pruned_labels} skipped={skipped_labels}{root_report}"
        f"{format_failures(failures)}\n"
    )
    for path in removed_other:
        sys.stderr.write(f"review-scratch: prune removed {quoted(path)} (not a round)\n")
    for warning in warnings:
        sys.stderr.write(warning + "\n")
    return DELETE_FAILED if failures else OK


def _is_non_dir_at(parent_fd, name):
    """True for an entry that lstats as a non-directory; any error says no."""
    try:
        st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError:
        return False
    return not stat.S_ISDIR(st.st_mode)


SWEEP_CACHE_TMP_RE = re.compile(re.escape(SWEEP_CACHE) + r"\.[0-9]+\.tmp")  # SWEEP_CACHE.<pid>.tmp


def _is_marker_or_cache(name):
    """The session marker, the sweep cache, or a sweep's temporary cache file."""
    return name in (SESSION_MARKER, SWEEP_CACHE) or SWEEP_CACHE_TMP_RE.fullmatch(name) is not None


def _holds_listed(root_fd, name, listed_id):
    """False when name under root_fd now holds an entry other than the round listed
    as listed_id ((st_dev, st_ino), or _listed_identity, whose ctime also catches a
    change to its entries); an absent name or an error leaves it to the removal,
    whose first open checks the same (st_dev, st_ino)."""
    try:
        st = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
    except OSError:
        return True
    return _listed_identity(st)[: len(listed_id)] == listed_id


def _left_unmarkable(root_fd, root_real, foreign):
    """True when the root still holds, besides whatever is at the marker name, an entry
    prune_root_children would take as this tool's own (such as a round a failure
    under a swapped-in link left), or cannot be listed: the marker then stays, so
    a later sweep judges the root as this session's. Each entry not yet in
    foreign (one put in after the listing) is judged by name and lstat type as
    that pass judges it: a name this tool does not make, or a non-empty
    directory at a sweep cache name, is appended to foreign, so it keeps
    the root but not the marker and a later sweep keeps the root as no-marker;
    an empty directory at those names is removed, as that pass removes it; any
    other entry, an lstat error included, keeps the marker.
    """
    known = {os.path.basename(path) for path in foreign} | {SESSION_MARKER}
    try:
        with os.scandir(root_fd) as entries:
            names = sorted(entry.name for entry in entries if entry.name not in known)
    except OSError:
        return True
    own = False
    for name in names:
        path = os.path.join(root_real, name)
        if not (ROUND_RE.fullmatch(name) or _is_marker_or_cache(name)):
            foreign.append(path)
            continue
        try:
            st = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError:
            own = True  # that pass records the failure, which keeps the marker
            continue
        if not (stat.S_ISDIR(st.st_mode) and _is_marker_or_cache(name)):
            own = True
            continue
        try:
            os.rmdir(name, dir_fd=root_fd)
        except FileNotFoundError:
            pass
        except OSError as exc:
            if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                foreign.append(path)  # hand-made: the tool makes only files at these names
            else:
                own = True
    return own


def prune_root_children(root_fd, root_real, private, pruned, skipped, failures, warnings,
                        listed=None, removed=None, foreign=None, pins=None, checks=None):
    """At --keep 0, remove the remaining children this tool makes in a root; the
    marker goes last.

    Only round-named entries, the marker and the sweep cache (with its
    temporary file) are removed, and at the marker and cache names a directory
    only when it is empty. Any other entry, and a non-empty directory at those
    names, is left and appended to foreign; it keeps the root but not the
    marker, so a later sweep keeps the root as no-marker. Returns True when an
    unsafe child was left, so the root and its marker must stay. The marker is
    removed only when no unsafe child and no failure is left, so a failure
    part-way through leaves the root marked. listed maps each round the main pass
    tried to its _listed_identity as its failed removal left it; one it failed to
    remove is tried again only while its name still holds that directory,
    unchanged since, and not begun again by its check in checks (otherwise it is
    kept with the changed-round warning, or, when it is marked as being deleted, with
    the partly-deleted one and its failures), and its pin in pins (when still open) is
    released as remove_listed_rounds releases it. A round-named directory that is
    not such a round (a name made after the listing, a pruned name made again, or
    another directory at a failed round's name) is kept with a warning (an unsafe
    one with the unsafe warning), and keeps the root and its marker. A round-named
    non-directory is removed in a private root and appended to removed; elsewhere it
    is kept with the not-a-directory warning and keeps the root and its marker.
    """
    unsafe_left = bool(skipped)
    foreign = [] if foreign is None else foreign
    listed = {} if listed is None else listed
    pruned_names = {os.path.basename(path) for path in pruned}
    # A round whose removal found a directory changed before removal is kept; that
    # removal warned when it was marked.
    done = set(skipped) | _changed_children(failures, root_real)

    def keep_changed(path, name, marked):
        if marked:  # a removal had started: the failures stand
            warnings.append(_partly_deleted_warning(path, "prune"))
        else:
            warnings.append(_changed_round_warning(path, "prune", keeps_root=True))
            _drop_failures_under(failures, root_real, name)

    try:
        with os.scandir(root_fd) as entries:
            names = sorted(entry.name for entry in entries if entry.name not in done)
    except OSError as exc:
        failures.append((root_real, f"{type(exc).__name__}: {_error_text(exc)}"))
        return unsafe_left
    if SESSION_MARKER in names:
        names.remove(SESSION_MARKER)
        names.append(SESSION_MARKER)
    for name in names:
        path = os.path.join(root_real, name)
        if name == SESSION_MARKER and (
            unsafe_left or leftovers_still_present(failures, root_fd, root_real)
            or _left_unmarkable(root_fd, root_real, foreign)
        ):
            continue
        try:
            st = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError as exc:
            failures.append((path, f"{type(exc).__name__}: {_error_text(exc)}"))
            continue
        if not (ROUND_RE.fullmatch(name) or _is_marker_or_cache(name)):
            # Not a name this tool makes in a root: a hand-made entry keeps the root.
            foreign.append(path)
            continue
        if stat.S_ISDIR(st.st_mode) and _is_marker_or_cache(name):
            # The tool makes only files at these names: an empty directory goes, a
            # non-empty one is hand-made and kept.
            try:
                os.rmdir(name, dir_fd=root_fd)
            except FileNotFoundError:
                pass
            except OSError as exc:
                if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                    foreign.append(path)
                else:
                    failures.append((path, f"{type(exc).__name__}: {_error_text(exc)}"))
            continue
        if stat.S_ISDIR(st.st_mode):
            reason = dir_unsafe_reason(path, private_root=private, dir_fd=root_fd)
            if reason is not None:
                report_unsafe(path, reason, warnings)
                unsafe_left = True
                continue
            if (
                name in pruned_names or name not in listed
                or (st.st_dev, st.st_ino) != listed[name][:2]
            ):
                warnings.append(_late_round_warning(path))
                _drop_failures_under(failures, root_real, name)
                unsafe_left = True
                continue
            if _listed_identity(st)[: len(listed[name])] != listed[name]:
                keep_changed(path, name, _being_deleted(st))
                unsafe_left = True
                continue
            release = None if pins is None else _pin_releaser(pins, name)
            begun_again = None if checks is None else checks.get(name)

            def confirmed(release=release, begun_again=begun_again):
                if release is not None:
                    release()
                return begun_again

            retry_failures = safe_remove_at(
                root_fd, name, path, warnings, listed={name: listed[name]}, confirmed=confirmed
            )
            failures.extend(retry_failures)
            if _identity_changed(retry_failures):
                marked, begun = _changed_round_state(root_fd, name, begun_again)
                if marked or begun:
                    keep_changed(path, name, marked)
                    unsafe_left = True
                    continue
            if not retry_failures:
                # Gone now: an exit 5 after this names it as pruned, not as failed.
                _drop_failures_under(failures, root_real, name)
                pruned.append(path)
                if pins is not None:
                    _release_pin(pins, name)
            continue
        if ROUND_RE.fullmatch(name) and not private:
            # As a listed one: a non-directory with a round's name keeps a shared root.
            warnings.append(_not_a_directory_warning(path))
            unsafe_left = True
            continue
        try:
            os.unlink(name, dir_fd=root_fd)
        except FileNotFoundError:
            pass
        except OSError as exc:
            failures.append((path, f"{type(exc).__name__}: {_error_text(exc)}"))
        else:
            if name == SESSION_MARKER:
                _drop_recreated_warning(warnings, root_real)  # now, so no later error prints it
            if removed is not None and not _is_marker_or_cache(name):
                removed.append(path)
    return unsafe_left


def _partly_deleted_warning(path, command):
    """The warning for a round prune or begin (command) failed to remove, that was marked
    as being deleted and has changed since, so no later try of that command takes it."""
    return (
        f"review-scratch: warning: round {quoted(path)} is partly deleted and changed after {command} failed "
        "to remove it; the next prune or begin removes what is left of it, with anything put in it since"
    )


def _drop_finished_warnings(warnings, gone, command):
    """Drop the partly-deleted warning of each round in gone: another command removed the rest."""
    finished = {_partly_deleted_warning(path, command) for path in gone}
    warnings[:] = [item for item in warnings if item not in finished]


def _late_round_warning(path):
    """The warning for a round-named directory prune --keep 0 keeps because its
    listing never saw it."""
    return (
        f"review-scratch: warning: prune kept {quoted(path)}: a round made after prune "
        "listed the root, so the root is kept"
    )


def _name_left_entries(root_real, entries, listed, pruned, failures, foreign, warnings):
    """Name each of entries, what look_at_left_root found in a root prune --keep 0
    leaves, that nothing names yet: a hand-made one is appended to foreign (a
    directory at the marker or cache names too: the tool makes only files there),
    a round-named directory prune never listed gets the late-round warning, a file or
    link with a round's name the not-a-directory one. A
    listed round (listed, by label, as remove_listed_rounds returns it) that is
    still there is not late, unless its name was pruned and made again (also on the
    same inode) or holds another directory: one a try changed and could not remove
    is in failures or named already. One whose lstat failed is named only when its
    name alone shows it hand-made."""
    pruned_names = {os.path.basename(path) for path in pruned}
    known = set(foreign)
    for name, st in entries:
        path = os.path.join(root_real, name)
        is_dir = st is not None and stat.S_ISDIR(st.st_mode)
        if path in known or any(failed == path or failed.startswith(path + os.sep) for failed, _ in failures):
            continue
        if not ROUND_RE.fullmatch(name):
            if is_dir or not _is_marker_or_cache(name):
                foreign.append(path)
            continue
        named = tuple(f"review-scratch: warning: {verb} {quoted(path)}: " for verb in ("prune kept", "skipped"))
        if st is None or any(warning.startswith(named) for warning in warnings):
            continue
        if not is_dir:
            warnings.append(_not_a_directory_warning(path))
        elif (
            name in pruned_names or name not in listed
            or _listed_identity(st)[: len(listed[name])] != listed[name]
        ):
            warnings.append(_late_round_warning(path))


def _open_begin_root(root_real, session, progress):
    """Open the root for begin, making it or renaming this session's aside back to its
    name when it is absent, and return its descriptor."""
    root_state = path_state(root_real)
    if root_state is None:
        # A fresh root made here would take the name the sweeper renames the root back to.
        refusal = active_aside_refusal(root_real, session)
        if refusal is not None:
            raise Refusal(refusal)
        if progress.restored_id is not None:  # renamed back earlier in this run, and gone again
            raise Refusal(root_moved_refusal(root_real))
        # A dead sweeper's aside of this root goes back first; begin then prunes it like any root.
        if restore_own_aside(root_real, session, progress) is None:
            # A sweeper that took the aside meanwhile makes the rename fail: wait for it.
            refusal = active_aside_refusal(root_real, session)
            if refusal is not None:
                raise Refusal(refusal)
        else:
            root_state = path_state(root_real)
            if root_state is None:  # moved again: a new root would leave its rounds behind
                raise Refusal(root_moved_refusal(root_real))
    if root_state is not None:
        if not stat.S_ISDIR(root_state.st_mode):
            raise Refusal(f"root exists and is not a directory: {quoted(root_real)}")
        check_dir_safety(root_real, "root")
        if progress.restored_id not in (None, (root_state.st_dev, root_state.st_ino)):
            raise Refusal(root_moved_refusal(root_real))
    try:
        return ensure_private_root(
            root_real,
            seen=None if root_state is None else (root_state.st_dev, root_state.st_ino),
        )
    except RootVanished:
        raise Refusal(root_moved_refusal(root_real))
    except OSError as exc:
        # Still exit 1, as documented; a root the attempt found (not made) is one it could not open.
        verb = "open" if getattr(exc, "found_existing", False) else "create"
        raise UsageError(f"cannot {verb} root {quoted(root_real)}: {_error_text(exc)}")


def _sweep_command(args, parent, orphan_hours):
    """The sweep command begin's exit 3 names. args.session matched SWEEP_TAG_RE, so it goes in
    unquoted. It always names the age in force, so a shell with another (or no)
    PACT_REVIEW_ORPHAN_HOURS sweeps at the age begin used."""
    same_age = f" --orphan-hours {_hours_text(orphan_hours)}"
    script = os.path.abspath(__file__)
    if parent.isprintable() and script.isprintable():
        return (
            f"python3 {shlex.quote(script)} sweep "
            f"--session {args.session} --parent {shlex.quote(parent)}{same_age}"
        )
    # shlex.quote keeps a control character raw, which would split this line.
    return (
        f"the sweep command with --session {args.session} --parent "
        f"{quoted(parent)}{same_age} (no runnable command is printed, since "
        "the parent or the script path holds a non-printable character)"
    )


def cmd_begin(args, progress=None):
    progress = _Progress() if progress is None else progress
    threshold_gb = resolve_min_free_gb(args.min_free_gb)
    # Only the round-start begin (no --lane) sweeps, so the cost is paid once per round
    # and a lane begin never reads the orphan age.
    sweeps = args.lane is None
    if not sweeps and args.orphan_hours is not None:
        raise UsageError("--orphan-hours applies only to a round-start begin (without --lane)")
    orphan_hours = 0.0
    orphan_error = None
    if sweeps and args.orphan_hours is None:
        # A bad environment value costs only the sweep, never the round; a bad
        # flag is the caller's own mistake and stays a usage error.
        try:
            orphan_hours = resolve_orphan_hours(None)
        except UsageError as exc:
            orphan_error = exc
    elif sweeps:
        orphan_hours = resolve_orphan_hours(args.orphan_hours)
    # Usage errors (exit 1) before any safety refusal.
    validate_label(args.label)
    validate_lane(args.lane)
    validate_keep(args.keep)
    # The checked path is resolved once (see cmd_end): every later operation
    # uses it, so retargeting a symlinked --root component cannot
    # move the prune or the retained-tmp clears to another tree.
    root_real = validate_root(args.root, args.session)
    progress.begin_root = (root_real, args.session)
    parent = os.path.dirname(root_real)
    if sweeps and orphan_error is None and orphan_hours != 0 and SWEEP_TAG_RE.fullmatch(args.session):
        progress.sweep_command = _sweep_command(args, parent, orphan_hours)
        progress.sweep_hint = (
            "; the sweep of other sessions' review roots has not finished; to finish it run: "
            + progress.sweep_command
        )

    deadline = _monotonic() + ROOT_LOCK_SECONDS
    for _ in range(ROOT_LOCK_OPENS):
        root_fd = _open_begin_root(root_real, args.session, progress)
        try:
            locked = _lock_root(root_fd, root_real, "begin", deadline)
        except BaseException:
            os.close(root_fd)
            raise
        if locked:
            break
        os.close(root_fd)
    else:
        raise Refusal(root_moved_refusal(root_real))
    try:
        warnings = progress.warnings
        if progress.restored is not None:
            warnings.append(progress.restored)
        # Same relaxation as end/prune, judged on the root as locked, before it is
        # tightened: inside a private root only a child's owner counts. A root found
        # open to group or other is not private on this run, so children made while it
        # was open are judged by their own mode, not trusted. Tightened only under the
        # lock, or a prune at work there would trust them, and only just before the rounds it
        # skips are named: a begin refused earlier names none, and in a private root the
        # next command can delete them. One opened to group
        # or other writes during the wait is refused first: tightening it would hide that.
        try:
            check_dir_safety_fd(root_fd, "root", root_real)
            private = root_is_private(root_fd)
            # The owner's own permissions first: the checks below need them.
            os.fchmod(root_fd, stat.S_IMODE(os.fstat(root_fd).st_mode) | 0o700)
        except OSError as exc:
            raise UsageError(f"cannot open root {quoted(root_real)}: {_error_text(exc)}")
        stats = {}  # each listed round's lstat, for remove_listed_rounds
        # root_fd is the directory ensure_private_root checked, and the marker check and
        # the listing go through it, so a sweep moving the root aside and back cannot
        # swap the rounds pruned; ensure_root_at_path refuses below, before any prune,
        # when the path no longer names it.
        try:
            check_session(root_fd, root_real, args.session)
            try:
                candidates, scan_warnings, _ = scan_rounds(root_real, root_fd, stats, "begin")
            except OSError as exc:
                raise Refusal(f"cannot read root {quoted(root_real)}: {_error_text(exc)}")
        except Refusal:
            # A name now holding another directory is a moved root too, not the refusal.
            try:
                moved = _root_moved(root_fd, root_real)
            except OSError:
                moved = False  # the open root cannot be read: the refusal stands
            if moved:
                raise Refusal(root_moved_refusal(root_real))
            raise
        round_dir = os.path.join(root_real, args.label)
        # The target round is judged below, by itself.
        warnings.extend(item for item in scan_warnings if item != _changed_round_warning(round_dir, "begin"))
        tmp_dir = os.path.join(round_dir, "tmp")
        lane_dir = os.path.join(round_dir, args.lane) if args.lane is not None else None
        lane_tmp = os.path.join(lane_dir, "tmp") if lane_dir is not None else None

        # The round is judged in the root begin holds open: a sweep can move the root
        # aside and back before the check below that the path still names it.
        target_state = path_state_at(root_fd, args.label, round_dir)
        marker_st = None
        if target_state is not None:
            if not stat.S_ISDIR(target_state.st_mode):
                raise Refusal(f"target round is not a plain directory inside the root: {quoted(round_dir)}")
            check_dir_safety(round_dir, "round", private_root=private, dir_fd=root_fd)
        # A target some command started to delete is removed with the rounds pruned below
        # and made afresh, so nothing in it is judged.
        unfinished = target_state is not None and _being_deleted(target_state)
        if target_state is not None and not unfinished:
            # Refuse a bad lane marker BEFORE any pruning: a refused begin must
            # destroy nothing, and write_lane_marker runs only after the prune.
            if args.lane is not None:
                marker_name = LANE_MARKER_PREFIX + args.lane
                marker_path = os.path.join(round_dir, marker_name)
                marker_st = _state_beneath(
                    root_fd, os.path.join(args.label, marker_name), marker_path,
                    "cannot verify lane marker",
                )
                check_lane_marker(marker_path, marker_st)

        # Refuse any non-directory tmp or lane BEFORE any pruning or clearing: a
        # refused begin must destroy nothing, and a plain file named tmp under the
        # target round is as unusable as a symlink. Judged in the root begin holds
        # open, so a root moved aside and back across a check cannot skip it.
        for checked in (tmp_dir, lane_dir, lane_tmp):
            if checked is None or unfinished:
                continue
            checked_state = _state_beneath(root_fd, os.path.relpath(checked, root_real), checked)
            if checked_state is not None and not stat.S_ISDIR(checked_state.st_mode):
                raise Refusal(f"scratch path must be a directory: {quoted(checked)}")

        if target_state is not None and not unfinished:
            record_path = os.path.join(round_dir, BEGIN_RECORD)
            record_state = _state_beneath(
                root_fd, os.path.join(args.label, BEGIN_RECORD), record_path, "cannot verify begin record"
            )
            if record_state is not None and not stat.S_ISREG(record_state.st_mode):
                raise Refusal(f"begin record must be a regular file: {quoted(record_path)}")

        # A lane directory with no marker is registered only when it is a stopped
        # lane begin's residue, judged here so a refused begin destroys nothing.
        if lane_dir is not None and not unfinished and marker_st is None and _state_beneath(
            root_fd, os.path.relpath(lane_dir, root_real), lane_dir
        ) is not None:
            try:
                check_round_fd = open_dir_at(root_fd, args.label)
            except OSError as exc:
                # Opening the round is the round's own path, not the lane's.
                raise Refusal(f"cannot open round directory {quoted(round_dir)}: {_error_text(exc)}")
            try:
                check_unmarked_lane(check_round_fd, args.lane, lane_dir)
            finally:
                os.close(check_round_fd)

        try:
            check_dir_safety_fd(root_fd, "root", root_real)  # opened to other writers since the first
            os.fchmod(root_fd, 0o700)
        except OSError as exc:
            raise UsageError(f"cannot open root {quoted(root_real)}: {_error_text(exc)}")
        # Every later stop but a kill or an interrupt prints the warnings collected from here on.
        pruned = progress.pruned
        failures = progress.failures
        others = [item for item in candidates if item[0] != round_dir]
        # Unsafe candidates are skipped and reported; excluding them from the slot
        # accounting keeps a tampered round from displacing a safe one.
        safe_others = []
        for item in others:
            reason = dir_unsafe_reason(item[0], private_root=private, dir_fd=root_fd)
            if reason is None:
                safe_others.append(item)
            else:
                if not private and dir_unsafe_reason(item[0], private_root=True, dir_fd=root_fd) is None:
                    reason += (
                        "; this begin made the root private, so a later begin or prune treats the round as any other "
                        "and can delete it"
                    )
                report_unsafe(item[0], reason, warnings)
        survivor_count = max(args.keep - 1, 0)
        # As in prune: a round whose delete was started never fills a kept slot.
        survivors = [item for item in safe_others if not _being_deleted(stats[item[1]])][:survivor_count]
        doomed = [item for item in safe_others if item not in survivors]
        if unfinished:
            # Last, so it is held first: begin cannot go on with it there.
            doomed += [item for item in candidates if item[0] == round_dir]
        # Set from this call's own mkdirs below, never from a check made before the
        # sweep: a same-label begin can create the round while the sweep runs.
        created_round = created_tmp = created_lane = created_lane_tmp = made_marker = False
        no_record = False  # a round begin found, not made, had no begin record
        registered = None  # the warning that begin registered a lane it found, taken back with the marker
        round_fd = tmp_fd = lane_fd = lane_tmp_fd = lane_st = round_st = record_st = None
    except BaseException as exc:
        # The stop names a path in the root: say so when the root has left its name.
        if isinstance(exc, Exception) and not str(exc).startswith("root moved "):
            progress.root_moved = root_moved_line(root_fd, root_real, args.session)
        os.close(root_fd)
        raise
    pins = {}  # label: descriptor holding a round begin is about to remove; see remove_listed_rounds
    # Set when an error leaves the block below, or when it returns exit 3 after printing
    # its refusal, so a cleanup failure is a warning and never replaces that outcome.
    in_flight = False
    says_moved = False  # the refusal that leaves the block below says itself that the root moved
    # Every removal and every retained-tmp clear goes through this one descriptor
    # for the pinned root, held across the low-free-space extra prune and the
    # creation block, so a retarget of the --root path cannot redirect it and
    # no step re-opens the root.

    def settle_failures():
        """As in prune: a round another command's delete finished since this one failed is
        pruned, and what is gone is no leftover. Called before each report, and before
        begin can make its own round again at a failed path."""
        failed_paths = {path for path, _ in failures}
        failures[:] = leftovers_still_present(failures, root_fd, root_real)
        gone = [
            path for path, _, _ in [*doomed, *survivors] if not present_at(root_fd, root_real, path)
        ]
        pruned.extend(path for path in gone if path in failed_paths and path not in pruned)
        _drop_finished_warnings(warnings, gone, "begin")

    cleanup_errors = []

    def attempt(what, step, only_warns=True):
        """Run one cleanup step; each runs whatever the others do. only_warns: a failure
        never becomes begin's error, as a close's: what it made is whole by then."""
        try:
            step()
        except Exception as exc:
            cleanup_errors.append((what, exc, only_warns))

    try:
        check_dir_safety_fd(root_fd, "root", root_real)
        refresh_session_marker_at(root_fd, root_real, args.session, warnings)
        # Another session's sweep may have moved this root aside after the open.
        # The heartbeat above reaches the moved root through root_fd, so a sweep
        # whose re-check comes after it moves the root back; one whose re-check
        # came first deletes it. So the prune and clear below run only if the
        # root is still at its path, and the check is repeated before the
        # low-free-space extra prune and just before the round is created (after
        # the sweep, when this begin runs one). A sweep
        # that moves the root between that last check and the round's creation
        # moves it back when its re-check sees the heartbeat; when the heartbeat
        # failed, only when the round was created before that re-check.
        ensure_root_at_path(root_fd, root_real, before_round=True)
        root_st = os.fstat(root_fd)

        # Only the rounds it removes are held open, and only once the kept slots are known.
        remove_listed_rounds(root_fd, doomed, stats, pins, "begin", warnings, failures, pruned)
        release_pins(pins)  # begin never retries a removal
        settle_failures()
        if unfinished and _name_taken_at(root_fd, args.label):
            raise Refusal(
                f"round {quoted(round_dir)} is partly deleted and could not be removed, so it is not "
                f"used again: re-run begin once no other command is deleting it, or remove it by hand"
                f"; pruned={label_list(pruned)}{format_failures(failures)}"
            )
        for path, _, _ in survivors:
            # One first-open record per round for both clears, holding the round's
            # identity from the start, so the lane clear checks the round even when
            # the tmp clear never opened it (no tmp).
            seen = {}
            try:
                rst = os.stat(os.path.basename(path), dir_fd=root_fd, follow_symlinks=False)
            except OSError:
                rst = None
            if rst is not None and stat.S_ISDIR(rst.st_mode):
                seen[os.curdir] = (rst.st_dev, rst.st_ino)
            before = len(failures)
            try:
                clear_tmp(
                    path, failures, warnings, root_fd, os.path.basename(path), seen
                )
                if not {(path, IDENTITY_CHANGED), (path, MOUNT_POINT)}.intersection(failures[before:]):
                    clear_lane_tmps(
                        path, failures, warnings, root_fd, os.path.basename(path), seen
                    )
            except OSError as exc:
                failures.append((path, f"{type(exc).__name__}: {_error_text(exc)}"))

        extra_prunable = list(survivors)
        # Other sessions' dead roots go before the free-space measure. A sweep
        # failure is reported but never enters failures: begin's exit is its own.
        sweep_result = {"swept": [], "skipped": [], "failed": []}
        sweep_warnings = []
        progress.sweep_lines = sweep_warnings  # the sweep's warnings as it appends them
        sweep_skip = None  # why a round-start begin's sweep did not run
        if sweeps and orphan_error is not None:
            sweep_skip = str(orphan_error)
            sweep_warnings.append(f"review-scratch: warning: sweep skipped: {sweep_skip}")
        elif sweeps and orphan_hours != 0 and not SWEEP_TAG_RE.fullmatch(args.session):
            sweep_skip = "--session is not 8 lowercase hex characters"
            # What a round-start sweep leaves (the budget's roots, overrun records, entry-limit
            # keeps) is finished by the sweep command, which takes only an 8-hex --session.
            sweep_warnings.append(
                f"review-scratch: warning: sweep skipped: --session {quoted(args.session)} is not "
                "8 lowercase hex characters, which the sweep command requires, so no sweep "
                "command could finish what this sweep leaves"
            )
        sweep_left = []  # roots the time budget left for the next sweep
        sweep_stop_line = None  # printed after the failed entries, as the sweep command does
        sweep_stopped = False  # the sweep raised before it finished
        sweep_refused = False  # the parent's owner or mode was refused: no command can finish it
        sweep_overruns = []  # of those, roots skipped on an earlier begin's overrun record
        if sweep_skip is None and sweeps:
            try:
                sweep_result = sweep_parent(
                    parent, args.session, orphan_hours, False, sweep_warnings, sweep_result,
                    deadline=_monotonic() + SWEEP_BUDGET_SECONDS, left=sweep_left,
                )
            except Exception as exc:  # any failure of the sweep costs only the sweep; begin goes on
                sweep_stop_line = sweep_stopped_warning(exc, sweep_result)
                # Any other error on the parent (EMFILE, EIO) is not one its mode or owner fixes.
                sweep_refused = isinstance(exc, SweepParentRefusal) and (
                    exc.__cause__ is None or isinstance(exc.__cause__, PermissionError)
                )
                sweep_stopped = not sweep_refused
            sweep_overruns = [
                item["path"] for item in sweep_result["skipped"] if item["reason"] == OVERRUN_SKIP
            ]
            ran_out = [path for path in sweep_left if path not in sweep_overruns]
            if ran_out:
                sweep_warnings.append(
                    f"review-scratch: warning: sweep stopped at its {SWEEP_BUDGET_SECONDS:g} s "
                    f"time budget; left for the next sweep: {', '.join(quoted(path) for path in ran_out)}"
                )
            if sweep_overruns:
                sweep_warnings.append(
                    "review-scratch: warning: sweep skipped roots whose walk overran an earlier "
                    "begin's time budget; left for the sweep command: "
                    + ", ".join(quoted(path) for path in sweep_overruns)
                )
        # On a created round the summary line is written only when the sweep
        # removed or failed something: begin's own report reserves failed= for
        # its own leftovers. Every exit-3 refusal carries it, so a refused begin
        # says why sibling roots were kept.
        sweep_summary = (
            sweep_summary_line(parent, orphan_hours, False, sweep_result)
            if sweeps and sweep_skip is None else ""
        )
        sweep_detail = list(sweep_warnings)
        sweep_detail.extend(sweep_failed_lines(sweep_result))
        if sweep_stop_line is not None:
            sweep_detail.append(sweep_stop_line)
        sweep_lines = list(sweep_detail)
        if sweep_result["swept"] or sweep_result["failed"]:
            sweep_lines.insert(0, sweep_summary)
        progress.sweep_lines = sweep_lines
        # A skipped sweep has no summary: it would report an age it never used.
        # Cached keeps a round-start sweep skips silently still need a person, so a
        # refused begin lists and counts them like fresh ones.
        quiet_lines = [item["quiet"] for item in sweep_result["skipped"] if "quiet" in item]
        exit3_sweep_lines = (
            ([] if sweep_skip else [sweep_summary]) + sweep_detail + quiet_lines if sweeps else []
        )
        # What the free-space refusal below and main's for a full disk say of the sweep.
        if not sweeps:
            sweep_hint = ""
        elif sweep_skip is not None:
            sweep_hint = f"; the sweep did not run ({sweep_skip})"
        elif orphan_hours == 0:
            source = (
                "--orphan-hours 0" if args.orphan_hours is not None
                else "PACT_REVIEW_ORPHAN_HOURS=0"
            )
            sweep_hint = f"; the sweep is disabled ({source})"
        else:
            sweep_hint = (
                f"; other sessions' review roots under {quoted(parent)} are swept after "
                f"{_hours_text(orphan_hours)} h idle"
            )
            ran_out_count = len(sweep_left) - len(sweep_overruns)
            parts = []
            if ran_out_count:
                parts.append(
                    f"stopped at its {SWEEP_BUDGET_SECONDS:g} s time budget with "
                    f"{ran_out_count} root(s) left"
                )
            if sweep_overruns:
                parts.append(
                    f"skipped {len(sweep_overruns)} root(s) whose walk overran an "
                    "earlier begin's budget"
                )
            kinds = [kept_line_kind(line) for line in sweep_warnings + quiet_lines]
            stale_kept = kinds.count("stale-retry")
            if stale_kept:
                parts.append(f"kept {stale_kept} stale root(s) it could not move aside")
            stale_transient = kinds.count("stale-transient")
            if stale_transient:
                parts.append(
                    f"could not delete {stale_transient} stale root(s) for a passing reason"
                )
            # Not among parts: the sweep command only keeps these again.
            stale_later = kinds.count("stale-later")
            undeletable = kinds.count("undeletable")
            left_aside = kinds.count("left-aside")
            if sweep_stopped:
                parts.append("stopped on an error before it finished")
            if sweep_refused:
                sweep_hint += (
                    f"; the sweep stopped on an error: its parent {quoted(parent)} was "
                    "refused, so no sweep can run there until that directory is "
                    "readable, owned by root or you, and sticky or not group/other-writable"
                )
            if parts:
                sweep_hint += (
                    f"; the sweep {' and '.join(parts)}; to finish it run: "
                    f"{progress.sweep_command}"
                )
            if stale_later:
                sweep_hint += (
                    f"; the sweep could not finish deleting {stale_later} stale root(s) (listed "
                    "below); each line below says when a later sweep judges it again"
                )
            if undeletable:
                sweep_hint += (
                    f"; the sweep kept {undeletable} stale root(s) that could not be "
                    "deleted (listed below); remove them by hand once their sessions are dead"
                )
            if left_aside:
                # A sweep within the hour skips them as a running sweeper's.
                sweep_hint += (
                    f"; the sweep left {left_aside} root(s) aside because their names "
                    f"were taken (listed below); a sweep run "
                    f"{LEFTOVER_ACTIVE_SECONDS / 3600:g} h or more later judges them "
                    "again, or remove them by hand once their sessions are dead"
                )
            kept = [
                line for line, kind in zip(sweep_warnings + quiet_lines, kinds) if kind == "unjudged"
            ]
            passing = sum(line.endswith(JUDGED_AGAIN_TAIL) for line in kept)
            lasting = len(kept) - passing
            if lasting:
                sweep_hint += (
                    f"; the sweep kept {lasting} root(s) without judging them for a "
                    "lasting reason (listed below); each line below says what removes it"
                )
                # Only an entry-limit keep can change on a re-check now; the
                # others wait for a person, their future dates or an error to clear.
                if not parts and any(line.endswith(ENTRY_LIMIT_TAIL) for line in kept):
                    sweep_hint += (
                        f"; to re-check them run: {progress.sweep_command}"
                    )
            if passing:
                sweep_hint += (
                    f"; the sweep kept {passing} root(s) without judging them for a "
                    "passing reason (listed below); a later sweep judges them again"
                )
        progress.sweep_hint = sweep_hint
        settle_failures()
        try:
            free = measure_free(root_real)
        except OSError as exc:
            write_exit3(
                f"review-scratch: refused: cannot measure free space at {quoted(root_real)} "
                f"(exit 3: free space unmeasurable, fail closed): {_error_text(exc)}"
                f"; pruned={label_list(pruned)}",
                progress.collected() + exit3_sweep_lines,
                failures,
                root_real,
                root_st,
            )
            in_flight = True
            return BELOW_THRESHOLD
        if free < threshold_gb * GIB:
            if extra_prunable:
                # The prune below goes through root_fd: a root a sweep moved aside since
                # the check above must not lose its retained rounds while that sweep may
                # still rename it back, so refuse as just before the round is created.
                try:
                    ensure_root_at_path(root_fd, root_real, before_round=True)
                except Refusal as exc:
                    raise Refusal(
                        f"{exc}; pruned={label_list(pruned)}{format_failures(failures)}"
                        + "".join("\n" + line for line in exit3_sweep_lines)
                    ) from exc
            changed = _changed_children(failures, root_real)
            # A round whose tmp clear found a directory changed before removal is kept,
            # and so is one changed since the listing (begin's own clears leave its ctime unless
            # a clear repaired an unreadable round).
            remove_listed_rounds(
                root_fd, [item for item in extra_prunable if item[1] not in changed],
                stats, pins, "begin", warnings, failures, pruned,
            )
            release_pins(pins)
            settle_failures()  # it can remove a round whose tmp clear already recorded a failure
            try:
                free = measure_free(root_real)
            except OSError as exc:
                write_exit3(
                    f"review-scratch: refused: cannot measure free space at {quoted(root_real)} "
                    f"(exit 3: free space unmeasurable, fail closed): {_error_text(exc)}"
                    f"; pruned={label_list(pruned)}",
                    progress.collected() + exit3_sweep_lines,
                    failures,
                    root_real,
                    root_st,
                )
                in_flight = True
                return BELOW_THRESHOLD
            if free < threshold_gb * GIB:
                sweep_hint, collected = progress.space_advice()
                write_exit3(
                    f"review-scratch: refused: {free / GIB:.1f} GiB free at {quoted(root_real)}, threshold "
                    f"{threshold_gb:g} GiB after pruning {len(pruned)} round(s) "
                    f"(pruned={label_list(pruned)}); override with "
                    f"--min-free-gb or PACT_REVIEW_MIN_FREE_GB{sweep_hint}",
                    collected + exit3_sweep_lines,
                    failures,
                    root_real,
                    root_st,
                )
                in_flight = True
                return BELOW_THRESHOLD
        # Create the round and its children through the still-held root
        # descriptor: mkdir and the EACCES repair are dir_fd-relative, so a
        # swapped path component cannot redirect a chmod or an open into
        # another tree.
        try:
            ensure_root_at_path(root_fd, root_real, before_round=True)
        except Refusal as exc:
            # The prune and the sweep already ran: their report rides on the refusal.
            raise Refusal(
                f"{exc}; pruned={label_list(pruned)}{format_failures(failures)}"
                + "".join("\n" + line for line in exit3_sweep_lines)
            ) from exc
        try:
            round_fd, created_round = ensure_private_child(root_fd, args.label, round_dir)
            if created_round:
                progress.made.append(round_dir)
            elif _being_deleted(os.fstat(round_fd)):
                raise Refusal("another command started to delete this round")
            round_st = os.fstat(round_fd)
            tmp_fd, created_tmp = ensure_child_in_round(round_fd, "tmp", tmp_dir)
            if created_tmp:
                progress.made.append(tmp_dir)
            if lane_dir is not None:
                lane_fd, created_lane = ensure_child_in_round(round_fd, args.lane, lane_dir)
                lane_st = os.fstat(lane_fd)
                if created_lane:
                    progress.made.append(lane_dir)
                elif marker_st is None and not lane_marker_present_at(round_fd, args.lane):
                    # Made since the check above, and not registered by another begin:
                    # judged again before the marker.
                    check_unmarked_lane(round_fd, args.lane, lane_dir)
                lane_tmp_fd, created_lane_tmp = ensure_child_in_round(lane_fd, "tmp", lane_tmp)
                if created_lane_tmp:
                    progress.made.append(lane_tmp)
            # A sweep that moved the root aside since the check above would delete what
            # was just made with it; the rollback below removes it and begin refuses.
            ensure_root_at_path(root_fd, root_real, creating=True)
            if lane_dir is not None and write_lane_marker(round_dir, args.lane, parent_fd=round_fd):
                confirm_registered_lane(round_fd, args.lane, lane_dir, created_lane, lane_st)
                made_marker = True
                if not created_lane:
                    registered = (
                        f"review-scratch: warning: lane {quoted(lane_dir)} had no marker and was "
                        f"empty or held only an empty tmp, as a lane begin stopped before writing "
                        f"its marker leaves; begin registered it"
                    )
                    warnings.append(registered)
            # Judged in the round begin holds, so one removed and made again since the
            # checks above is seen too.
            no_record = not created_round and _state_beneath(
                round_fd, BEGIN_RECORD, os.path.join(round_dir, BEGIN_RECORD), "cannot verify begin record"
            ) is None
            # Last, so a begin that stops before it never makes its round the newest. Until
            # it is there a prune that overlaps this begin (no lock, or an older version) can
            # remove the round, so what begin hands out is judged after it.
            record_st = write_begin_record(root_real, root_fd, round_fd, args.label)
            handed = [(root_fd, args.label, round_fd), (round_fd, "tmp", tmp_fd)]
            if lane_dir is not None:
                handed += [(round_fd, args.lane, lane_fd), (lane_fd, "tmp", lane_tmp_fd)]
            removed = _being_deleted(os.fstat(round_fd)) or not all(
                _still_at(parent_fd, name, os.fstat(fd)) for parent_fd, name, fd in handed
            )
            # First, since a sweep that took the root may have started on the round too.
            ensure_root_at_path(root_fd, root_real, creating=True)
            if removed:
                raise Refusal("another command removed this round, or started to, while begin was creating it; re-run begin")
        except (OSError, Refusal, UsageError) as exc:
            # Close every child descriptor BEFORE the rollback: on Darwin,
            # rmdir of a directory with an open fd fails EBUSY, which would
            # leave the created tree behind and report failed=. root_fd stays
            # open because the rollback removes through it. The finally must
            # not double-close these, so they are cleared.
            had_round_fd = round_fd is not None
            files_left = []  # this begin's marker and record it could not remove, and why

            def unlink_own(name):
                try:
                    os.unlink(name, dir_fd=round_fd)
                except FileNotFoundError:
                    pass
                except OSError as unlink_error:
                    error = f"{type(unlink_error).__name__}: {_error_text(unlink_error)}"
                    files_left.append((os.path.join(round_dir, name), error))

            if made_marker and args.lane is not None:
                unlink_own(LANE_MARKER_PREFIX + args.lane)
                if not files_left and registered is not None:
                    warnings.remove(registered)
            if created_round and _still_at(round_fd, BEGIN_RECORD, record_st):
                unlink_own(BEGIN_RECORD)
            had_lane_fd = lane_fd is not None
            closing = ((lane_tmp_fd, lane_tmp), (lane_fd, lane_dir), (tmp_fd, tmp_dir), (round_fd, round_dir))
            lane_tmp_fd = lane_fd = tmp_fd = round_fd = None  # before the closes: a failing one is not repeated
            for fd, path in closing:
                if fd is not None:
                    attempt(f"close {quoted(path)}", lambda fd=fd: os.close(fd))

            # Remove only what this invocation created, deepest first, and only by
            # rmdir: a directory another run has put anything in is left in place
            # and reported, never deleted. Never the root or marker. Every removal
            # goes through a parent descriptor reopened from the pinned root, and
            # each parent is closed before its own rmdir (Darwin EBUSY).
            cleanup_failures = []

            def reopen(parent_fd, name, display):
                try:
                    return open_dir_at(parent_fd, name)
                except FileNotFoundError:
                    return None
                except OSError as reopen_error:
                    cleanup_failures.append(
                        (display, f"{type(reopen_error).__name__}: {_error_text(reopen_error)}")
                    )
                    return None

            # A round made again at the name since is another begin's. One this begin made
            # but could not read is taken by name: rmdir removes it only while it is empty.
            mine = round_st is None or _still_at(root_fd, args.label, round_st)
            if mine:
                cleanup_failures.extend(files_left)
            if had_round_fd and mine and (created_tmp or created_lane or created_lane_tmp):
                round_fd = reopen(root_fd, args.label, round_dir)
            if had_lane_fd and created_lane_tmp and round_fd is not None:
                lane_fd = reopen(round_fd, args.lane, lane_dir)
            if created_lane_tmp and lane_fd is not None:
                cleanup_failures.extend(rmdir_at(lane_fd, "tmp", lane_tmp))
            if lane_fd is not None:
                closing_fd, lane_fd = lane_fd, None
                attempt(f"close {quoted(lane_dir)}", lambda fd=closing_fd: os.close(fd))
            lane_end = ""  # what became of the lane this begin made; nothing when it is not known
            if created_lane and round_fd is not None:
                was_there = _still_at(round_fd, args.lane, lane_st)
                lane_failures = rmdir_at(round_fd, args.lane, lane_dir)
                cleanup_failures.extend(lane_failures)
                if was_there and not lane_failures:
                    lane_end = "; begin removed the lane it made"
                elif _still_at(round_fd, args.lane, lane_st):
                    lane_end = "; begin left the lane it made in place"
            if created_tmp and round_fd is not None:
                cleanup_failures.extend(rmdir_at(round_fd, "tmp", tmp_dir))
            if round_fd is not None:
                closing_fd, round_fd = round_fd, None
                attempt(f"close {quoted(round_dir)}", lambda fd=closing_fd: os.close(fd))
            if created_round and mine:
                cleanup_failures.extend(rmdir_at(root_fd, args.label, round_dir))
            # A path that is gone is not a leftover, so the failed= report must
            # not name it.
            cleanup_failures = [
                item for item in cleanup_failures
                if present_at(root_fd, root_real, item[0])
            ]
            failing = getattr(exc, "filename", None) or round_dir
            # The sweep already ran: its report rides on the refusal, one line each.
            # One about a path in the round names only that path, so the lead never reads it as the round's.
            head = (
                str(exc) if isinstance(exc, LaneRefusal)
                else f"cannot create scratch directory {quoted(failing)}: {_error_text(exc)}"
            )
            if isinstance(exc, LaneRefusal):
                head += lane_end
            settle_failures()
            message = (
                f"{head}"
                f"; pruned={label_list(pruned)}"
                f"{format_failures(failures)}"
                f"{format_failures(cleanup_failures)}"
                + "".join("\n" + line for line in exit3_sweep_lines)
            )
            says_moved = str(exc).startswith("root moved ")
            if isinstance(exc, Refusal):
                raise Refusal(message) from exc
            raise UsageError(message) from exc
        # kept= counts the listed safe rounds still in the root, whichever prune chose
        # them and however their removal went (kept as changed, or failed and also in
        # failed=), plus this round, judged through the root begin holds; a round
        # skipped by the accounting (unsafe, or changed during the listing) is not counted.
        kept_rounds = [path for path, _, _ in safe_others if present_at(root_fd, root_real, path)]
        settle_failures()
        kept_rounds.append(round_dir)
    except BaseException as exc:
        in_flight = True
        says_moved = says_moved or str(exc).startswith("root moved ")
        raise
    finally:
        def judge_made_and_moved():
            # What this begin made and could not remove, judged through the root it holds
            # while it still holds it: a root moved aside meanwhile still holds them, though
            # their paths read gone.
            progress.made = [path for path in progress.made if present_at(root_fd, root_real, path, directory=True)]
            progress.root_moved = None if says_moved else root_moved_line(root_fd, root_real, args.session)
            settle_failures()

        attempt("judge what it made and whether its root moved", judge_made_and_moved, only_warns=False)
        for fd, path in ((lane_tmp_fd, lane_tmp), (lane_fd, lane_dir), (tmp_fd, tmp_dir), (round_fd, round_dir)):
            if fd is not None:
                attempt(f"close {quoted(path)}", lambda fd=fd: os.close(fd))
        attempt("release the rounds it held", lambda: release_pins(pins), only_warns=False)
        attempt(f"close {quoted(root_real)}", lambda: os.close(root_fd))
        if cleanup_errors:
            # An error already leaving, or an exit 3 already printed, keeps its exit and
            # message: each cleanup failure is a warning line. Otherwise the first failure
            # but a close's is the error, the rest warnings.
            first = None if in_flight else next((exc for _, exc, only_warns in cleanup_errors if not only_warns), None)
            for what, exc, _ in cleanup_errors:
                if exc is first:
                    continue
                error = quoted(f"{type(exc).__name__}: {_error_text(exc)}")
                sys.stderr.write(f"review-scratch: warning: begin could not {what}: {error}\n")
            if first is not None:
                raise first

    tmpdir_len = len(os.fsencode(tmp_dir))
    lane_tmp_len = len(os.fsencode(lane_tmp)) if lane_tmp is not None else None
    payload = {
        "root": root_real,
        "round_dir": round_dir,
        "scratch_dir": round_dir,
        "lane": lane_dir,
        "lane_tmp": lane_tmp,
        "tmp": tmp_dir,
        "tmpdir_len": tmpdir_len,
        "pruned": pruned,
        "swept": sweep_result["swept"],
    }
    if lane_dir is not None:
        payload["lane_tmp_len"] = lane_tmp_len
    print(json.dumps(payload))
    lane_report = args.lane if args.lane is not None else "none"
    sys.stderr.write(
        f"review-scratch: begin {args.label} session={args.session} "
        f"lane={lane_report} root={quoted(root_real)} "
        f"kept={len(kept_rounds)} pruned={len(pruned)} free={free / GIB:.1f}GiB "
        f"tmpdir_len={tmpdir_len}{format_failures(failures)}\n"
    )
    for line in sweep_lines:
        sys.stderr.write(line + "\n")
    warn_len = max(tmpdir_len, lane_tmp_len) if lane_tmp_len is not None else tmpdir_len
    if warn_len > TMPDIR_WARN_BYTES:
        sys.stderr.write(
            f"review-scratch: warning: TMPDIR path is {warn_len} bytes; the AF_UNIX "
            f"sun_path budget is 104 bytes on macOS and 108 on Linux, and the "
            f"external evaluation harness's sandbox bridge uses a stricter "
            f"51-char budget.\n"
        )
    for warning in progress.collected():
        # The --lane warning below says it of the round this begin made again.
        if args.lane is None or warning != _marked_round_warning(round_dir, "begin"):
            sys.stderr.write(warning + "\n")
    if args.lane is not None and created_round:
        # In the prescribed order the round-start begin creates the round first, so a
        # lane begin that had to create it found it removed (or never made).
        found = (
            "was marked as being deleted, so begin removed what was left of it and"
            if unfinished else "was missing and"
        )
        sys.stderr.write(
            f"review-scratch: warning: round {args.label} {found} this --lane "
            f"begin recreated it empty: {quoted(round_dir)}; send the rebuild message to the "
            f"round's reviewers already dispatched\n"
        )
    elif args.lane is not None and no_record:
        sys.stderr.write(
            f"review-scratch: warning: round {args.label} was there without a {BEGIN_RECORD} file: "
            f"{quoted(round_dir)}; send the rebuild message to the round's reviewers already dispatched\n"
        )
    return DELETE_FAILED if failures else OK


class _Progress:
    """What begin, prune or end has done so far, kept current by the command, for what
    main writes when the command stops: its warnings on a refusal or usage error
    (exits 2 and 1), and on an unexpected error (exit 5) those warnings for end and
    the whole report for begin and prune."""

    def __init__(self):
        self.warnings = []
        self.sweep_lines = []
        self.pruned = []
        self.failures = []
        self.made = []  # directories this begin created, in order; begin drops any gone from its root
        self.root_moved: str | None = None  # the warning that the command's root no longer has its name
        self.ended: str | None = None  # what became of the round end had started to delete
        self.restored: str | None = None  # begin's warning that it renamed an aside back to the root
        self.restored_id: tuple[int, int] | None = None  # that root's device and inode
        # (path, fstat) of the root of a prune --keep 0 that has not said yet what it leaves
        self.left_root: tuple[str, os.stat_result] | None = None
        self.begin_root: tuple[str, str] | None = None  # begin's root and session, once checked
        self.sweep_hint = ""  # what a begin refused for space says of its sweep, with any command to run
        self.sweep_command = ""  # that command

    def collected(self, asides=None):
        """Every warning so far, once each, for a command that stops, or a begin that is
        done: begin's renamed-back one joins warnings only once begin has opened the root.
        asides: the warnings on this session's asides, when the caller has looked for them."""
        asides = self._other_asides() if asides is None else asides
        restored = [self.restored] if self.restored is not None and self.restored not in self.warnings else []
        moved = [self.root_moved] if self.root_moved else []
        return _advice_once([*restored, *self.warnings, *asides, *moved])

    def _other_asides(self):
        """The warnings on this session's other asides as begin ends: its sweep leaves them.
        Empty when nothing is at the root's name, since the next begin then looks for them, unless
        begin's sweep has lines, which can ask for a sweep that deletes one; an error here
        never hides the stop's own."""
        if self.begin_root is None:
            return []
        root_real, session = self.begin_root
        try:
            warnings = own_aside_warnings(root_real, session)
            return warnings if self.sweep_lines or _name_taken_at(None, root_real) else []
        except Exception as exc:
            return [_look_failed_warning(exc)]

    def space_advice(self):
        """What a begin refused for space says of its sweep, and every warning so far. The sweep
        command can delete an aside of this session, so it is left out when the one look
        that names them here finds any, or fails."""
        asides = []
        if self.begin_root is not None:
            try:
                asides = own_aside_warnings(*self.begin_root)
            except Exception as exc:
                asides = [_look_failed_warning(exc)]
        hint = self.sweep_hint
        if asides and self.sweep_command:
            for lead in ("; to finish it run: ", "; to re-check them run: "):
                hint = hint.replace(lead + self.sweep_command, "")
        return hint, self.collected(asides)

    def write_collected(self):
        """Print the collected warnings before the line that says why the command stopped."""
        for warning in self.collected():
            sys.stderr.write(warning + "\n")

    def stopped_lines(self, command):
        """The warnings so far and one line naming what was pruned, left (each path once,
        with its first error) and made."""
        failed = {}
        for path, error in self.failures:
            failed.setdefault(path, error)
        line = (
            f"review-scratch: warning: {command} stopped before it finished: "
            f"pruned={label_list(self.pruned)}{format_failures(failed.items())}"
        )
        if self.made:
            line += "; made=" + ", ".join(quoted(path) for path in self.made)
        left = []
        if self.left_root is not None:
            root_real = self.left_root[0]
            try:
                place, entries = look_at_left_root(*self.left_root)
            except Exception:  # an error here never hides the stop's own
                place, entries = _root_at_name(*self.left_root), None
            left = [left_root_warning(root_real, entries) if place == "here" else _moved_root_warning(root_real, place)]
        return [*self.collected(), *self.sweep_lines, *left, line]


def main(argv=None):
    args = build_parser().parse_args(argv)
    progress = _Progress()
    try:
        if args.command == "begin":
            return cmd_begin(args, progress)
        if args.command == "end":
            return cmd_end(args, progress)
        if args.command == "sweep":
            return cmd_sweep(args)
        return cmd_prune(args, progress)
    except (Refusal, UsageError) as exc:
        if args.command == "begin" and _no_space(exc) and not str(exc).startswith("root moved "):
            head, *lines = str(exc).split("\n")  # the lines are begin's sweep report
            hint, collected = progress.space_advice()
            head = f"review-scratch: refused: {head} (exit 3: disk or quota full){hint}"
            sys.stderr.write("\n".join([*collected, head, *lines]) + "\n")
            return BELOW_THRESHOLD
        progress.write_collected()
        if isinstance(exc, Refusal):
            sys.stderr.write(f"review-scratch: refused: {exc}\n")
            return REFUSED
        sys.stderr.write(f"review-scratch: error: {exc}\n")
        return USAGE
    except Exception as exc:
        if args.command in ("begin", "prune"):
            for line in progress.stopped_lines(args.command):
                sys.stderr.write(line + "\n")
        else:
            progress.write_collected()  # end's; the sweep command has printed its own
            if progress.ended is not None:
                sys.stderr.write(f"review-scratch: warning: end stopped before it finished: {progress.ended}\n")
        error = quoted(f"{type(exc).__name__}: {_error_text(exc)}")
        sys.stderr.write(f"review-scratch: error: {args.command} stopped on an unexpected error: {error}\n")
        return INTERNAL_ERROR


if __name__ == "__main__":
    sys.exit(main())
