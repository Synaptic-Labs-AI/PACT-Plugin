"""Which turn a hook call belongs to, and whether this session has a watcher running.

Location: pact-plugin/hooks/shared/turn_scope.py
Used by: hooks/wait_filler_gate.py, which loads this file by path on its deny
branch only (importing the `shared` package costs more than that hook's budget).
Imports only the standard library, and nothing from `shared`, so the by-path
load hides no edge from the hook import oracle (tests/test_hook_infra_classifier.py).

- transcript_tail(frame): the end of the frame's transcript, read the same way
  acceptance_stall_gate._transcript_tail reads it.
- turn_opener(tail): the uuid of the newest transcript line that opens a turn.
- live_session_watcher(state_root, session_id): whether a pact_wait watcher
  launched by that session holds its lock right now, with its watch deadline
  still ahead; it opens only that session's lock names.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import time

TAIL_BYTES = 4 * 1024 * 1024
RECORD_MAX_BYTES = 256


def transcript_tail(frame) -> bytes | None:
    """The last TAIL_BYTES of the transcript, or None when the frame names no
    absolute transcript path or the file cannot be read as a regular file."""
    path = frame.get("transcript_path") if isinstance(frame, dict) else None
    if not isinstance(path, str) or not os.path.isabs(path):
        return None
    try:
        # Opened without blocking, and read only when it is a regular file:
        # a FIFO in its place would hold the call open.
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(descriptor, "rb") as transcript:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return None
            transcript.seek(0, os.SEEK_END)
            transcript.seek(max(0, transcript.tell() - TAIL_BYTES))
            return transcript.read(TAIL_BYTES)
    except OSError:
        return None


def _entries_carrying(tail: bytes, needle: bytes):
    """The JSON objects on lines of tail that carry needle, newest first; a
    line that cannot be parsed is skipped."""
    end = len(tail)
    while True:
        found = tail.rfind(needle, 0, end)
        if found < 0:
            return
        start = tail.rfind(b"\n", 0, found) + 1
        stop = tail.find(b"\n", found)
        line = tail[start: None if stop < 0 else stop]
        end = start
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict):
            yield entry


def _opens_turn(entry: dict) -> bool:
    """A human prompt, a teammate message and a task notification open a turn;
    tool results, hook context and compaction summaries do not."""
    if entry.get("type") != "user":
        return False
    uuid = entry.get("uuid")
    if not isinstance(uuid, str) or not uuid:
        return False
    if (
        entry.get("isMeta") is True
        or entry.get("isSidechain") is True
        or entry.get("isCompactSummary") is True
        or "toolUseResult" in entry
    ):
        return False
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return bool(content)
    if isinstance(content, list):
        # A line carrying any tool_result belongs to the running turn.
        return bool(content) and not any(
            isinstance(block, dict) and block.get("type") == "tool_result"
            for block in content
        )
    return False


def turn_opener(tail: bytes | None) -> str | None:
    """The uuid of the newest line of tail that opens a turn, or None when tail
    is None or holds no such line."""
    if tail is None:
        return None
    for entry in _entries_carrying(tail, b'"user"'):
        if _opens_turn(entry):
            return entry["uuid"]
    return None


class LockProbeError(Exception):
    """The flock probe failed for a reason other than a held lock. Not an
    OSError, so live_session_watcher does not skip it as an unreadable entry."""


def _held_by_session(path: str, session_id: str) -> bool:
    """True when the lock file at path records session_id as its holder's
    session and a watch deadline still ahead, and a process holds it
    exclusively. The deadline test keeps the session-end reaper's brief hold
    on a stale lock from reading as a watcher."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        try:
            text = os.read(fd, RECORD_MAX_BYTES).decode("utf-8")
            record = json.JSONDecoder().raw_decode(text)[0]
        except (ValueError, RecursionError):
            return False
        if not isinstance(record, dict) or record.get("session") != session_id:
            return False
        until = record.get("until")
        if (
            not isinstance(until, (int, float))
            or isinstance(until, bool)
            or not until > time.time()
        ):
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            # EWOULDBLOCK/EAGAIN: a watcher holds it exclusively for the life
            # of its watch.
            return True
        except OSError as error:
            # Any other failure says nothing about a holder; raised past the
            # per-entry skip, so the gate gives its plain deny.
            raise LockProbeError(str(error)) from error
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def live_session_watcher(state_root: str, session_id: str) -> bool:
    """True iff a watcher lock under state_root names session_id as its
    holder's session, carries a watch deadline still ahead, and is held
    exclusively. Only this session's lock names (wait-<session_id>-<64 hex>.lock,
    as pact_wait writes them) are opened, so other sessions' locks, however
    many, cost a name comparison and hide nothing. Non-recursive; an entry
    that cannot be read is skipped, and a directory that cannot be listed
    gives False. A lock probe that fails other than by contention raises
    LockProbeError."""
    if not session_id:
        return False
    # Anchored on the fixed hex tail: a session id may itself contain "-".
    own_lock = re.compile(
        "wait-" + re.escape(session_id) + r"-[0-9a-f]{64}\.lock"
    )
    try:
        entries = os.scandir(state_root)
    except OSError:
        return False
    with entries:
        try:
            for entry in entries:
                if not own_lock.fullmatch(entry.name):
                    continue
                try:
                    if _held_by_session(entry.path, session_id):
                        return True
                except (OSError, ValueError, RecursionError):
                    continue
        except OSError:
            return False
    return False
