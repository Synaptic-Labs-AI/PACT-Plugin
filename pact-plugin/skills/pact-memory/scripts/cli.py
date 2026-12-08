"""
PACT Memory CLI Entry Point

Location: pact-plugin/skills/pact-memory/scripts/cli.py

Command-line front end of the PACTMemory API. Translates CLI arguments to
PACTMemory calls and serializes results as JSON envelopes. It also owns the
command-line policy: the exit codes, the caller-path boundary, and the
`project-id rekey` gates that decide which bucket moves may run.

Used by:
- SKILL.md: Documents CLI invocation for agents via ${CLAUDE_SKILL_DIR}
- Tests: test_memory_cli.py for unit and subprocess integration tests

Usage:
    python3 cli.py <command> [args] [--options]

Commands:
    save <json>          Save a memory object (or --stdin for piped input)
    search <query>       Semantic search across memories
    list [--limit N]     List recent memories (default: 20)
    get <id|prefix>      Retrieve a memory by full ID or unique prefix (>= 7 chars)
    update <id|prefix> <json>
                         Update an existing memory by full ID or unique prefix
                         (or --stdin for piped input). Ambiguous prefix is refused.
    delete <id|prefix>   Delete a memory by full ID or unique prefix.
                         Ambiguous prefix is refused.
    status               Show memory system status
    setup                Initialize/verify memory system
    project-file         Print this session's project memory file path, or
                         `unavailable: <reason>` (exit 3). Writes nothing.
    sync                 Rebuild CLAUDE.md's Working Memory from this
                         project's newest memories.
    project-id show      Report the detected project id, how it was decided,
                         and every populated bucket; this checkout's own
                         bucket carries its rekey command.
    project-id rekey --from=BUCKET [--to=ID] [--dry-run | --apply]
                         Move every row of one bucket to an id. A dry run
                         unless --apply is given; --candidates lists buckets.
                         --only-placed-here moves only the rows this checkout
                         placed; --from-another-repository and
                         --into-another-repository confirm a move that
                         crosses repositories.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import NoReturn

# Path resolution: add the skill root (parent of scripts/) to sys.path
# so that `from scripts import PACTMemory` works regardless of cwd.
_SKILL_ROOT = str(Path(__file__).resolve().parent.parent)
if _SKILL_ROOT not in sys.path:
    sys.path.insert(0, _SKILL_ROOT)

from scripts.config import (
    MemoryDirOverrideError,
    memory_dir_override,
    resolve_db_path,
    store_scope,
)
from scripts.database import (
    CALLER_FACING_CREATE_FIELDS,
    CALLER_FACING_UPDATE_FIELDS,
    AmbiguousPrefixError,
    PrefixTooShortError,
    escape_for_envelope,
    folded_github_id,
    origin_url_in_config,
)
from scripts.memory_api import (
    PayloadIdRefusedError,
    LegacyBucketWriteRefusedError,
    PACTMemory,
    ProjectIdentityUnresolvedError,
    ProjectScopeDisagreementError,
    PLACED_MEMORIES,
    SHARED_BUCKET_REASONS,
    _UNPROVEN_WARNED,
    _invalidate_legacy_scope_cache,
    _read_only_connection,
    _stable_read_only,
    _store_present,
    _store_stamp,
    _LOCKED_READS_ONLY,
    _unproven_cause,
    detection_pass,
    hidden_legacy_buckets,
    legacy_notices_quiet,
    project_id_show,
    rekey_preview,
    main_repo_root,
    present_store_fault,
    project_candidate_rows,
    read_project_bucket_census,
    render_rekey_command,
)
from scripts.project_identity import (
    LOOPBACK_ORIGIN_DETAIL,
    REMOTE_HELPER_DETAIL,
    UNUSABLE_ORIGIN_DETAIL,
    is_canonical,
    ssh_alias_detail,
)
from scripts.setup_memory import ensure_initialized, get_setup_status

# The stream the ERROR ENVELOPE is written to. None means "use sys.stderr",
# which is the state outside a guarded window.
#
# While `_own_stderr_for_envelope` holds fd 2, this is a private handle on the
# ORIGINAL stderr. So the envelope continues to leave the process on fd 2. The
# guard bounds WHO MAY WRITE to the channel. It does not move the payload to
# another channel, because the stdout and stderr split is a shipped contract:
# stdout carries the success envelope and stderr carries the error envelope,
# and merging them would trade a corrupt error envelope for a corrupt success
# envelope on the more common path.
_ENVELOPE_STREAM = None


def _envelope_stream():
    """Return the stream the error envelope must be written to."""
    return sys.stderr if _ENVELOPE_STREAM is None else _ENVELOPE_STREAM


def _best_effort_report(action, *args, **kwargs) -> bool:
    """Run one diagnostic write. Report whether it landed. Raise nothing.

    THE POLICY IN ONE PLACE: a diagnostic write is BEST EFFORT and it must not
    change the outcome of an operation that succeeded. A caller who sends
    stderr into a program that stops reading has decided it does not want the
    rest of the output, and turning that decision into a failure of the
    command is incorrect.

    THE TWO CLASSES ARE MEASURED AND THEY ARE NOT ONE CLASS. A write to a
    reader-less pipe raises BrokenPipeError, which is an OSError. A flush on a
    CLOSED Python file object raises ValueError, which is not. Catching
    OSError alone leaves the second class live.

    THIS BOUNDS REPORTING ONLY. It must not wrap an operation, and it must not
    wrap descriptor state. A caller that hides an operation behind this turns
    a failure into a silent success, which is the opposite of the defect it
    exists to close.
    """
    try:
        action(*args, **kwargs)
        return True
    except (OSError, ValueError):
        return False


def _neutralise_unwritable_std_streams() -> None:
    """Point a standard stream that cannot be written at the null device.

    WHY THE GUARDED WRITES ARE NOT ENOUGH, AND THIS IS THE WHOLE REASON THIS
    FUNCTION EXISTS. `_best_effort_report` bounds the write it wraps. It cannot
    bound the flush the INTERPRETER performs on the way out. A piped stdout is
    block buffered, so a small envelope lands in the buffer and the guarded
    `print` raises NOTHING. The bytes stay pending, the interpreter flushes them
    during finalization, that flush meets the reader-less pipe, and CPython
    reports `Exception ignored while flushing sys.stdout` and then exits 120.
    The 120 replaces the status the operation earned.

    THE CONDITION IS A STREAM THAT REFUSES A FLUSH, NOT A SIZE. Whether a write
    raises at the call or survives in a buffer until shutdown depends on the
    stdio buffer size and on the pipe capacity of the system. Those move with
    the platform and with the interpreter, so a byte threshold recorded here
    would decay with no event to show it. Ask the stream instead: attempt the
    flush, and act only when it refuses.

    THE REDIRECT IS WHAT MAKES THE LATER FLUSH SUCCEED. Pending bytes stay in
    the buffer after a failed flush, and the interpreter retries them. After the
    descriptor points at the null device that retry succeeds, so finalization
    reports nothing and the exit status stays the one the command chose.

    ⚠️ CALL THIS ONLY FROM THE `__main__` BLOCK. It rebinds a process-global
    descriptor, so an in-process caller of `main()`, which the unit tests of this
    CLI are, would have the descriptor of the TEST RUNNER pointed at the null
    device and lose the rest of its own output. The `__main__` block is the only
    caller that ends the process, which is the condition that makes the rebind
    safe. An AST arm pins that placement.
    """
    for stream, fd in ((sys.stdout, 1), (sys.stderr, 2)):
        if _best_effort_report(stream.flush):
            continue
        null_fd = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(null_fd, fd)
        finally:
            os.close(null_fd)


def _replay_capture(capture) -> None:
    """Copy the captured bytes to the restored stderr. Verbatim, and by design.

    To clean the bytes would mean to parse a progress format, which is the
    coupling the guard exists to avoid.
    """
    os.lseek(capture.fileno(), 0, os.SEEK_SET)
    while True:
        chunk = os.read(capture.fileno(), 65536)
        if not chunk:
            break
        os.write(2, chunk)


@contextmanager
def _own_stderr_for_envelope():
    """Own file descriptor 2 for the length of a command handler.

    THE DEFECT THIS CLOSES. Both envelopes are machine-readable, and a caller
    parses stderr to read the error one. A DEPENDENCY MAY ALSO WRITE THERE: the
    embedding backend emits a download progress bar, and the standard-library
    logging last-resort handler emits WARNING and above when no handler is
    configured. Either one puts bytes in front of the envelope, and the parse
    then fails on output that looks correct to a human reader.

    WHY THE FILE DESCRIPTOR AND NOT `sys.stderr`. Rebinding `sys.stderr` bounds
    a writer that goes through Python. It does NOT bound a writer that reaches
    file descriptor 2 directly, which a compiled dependency can do. That
    narrower guard passes the tests written for the emitter of the day and
    leaves the general fault open.

    WHY NOT A PROGRESS-BAR SWITCH IN THE DEPENDENCY. That names the emitter of
    the day. It goes stale without a sound when the backend changes, and it
    does not reach the logging handler at all. This guard names no library and
    no output shape.

    ⚠️ DISPOSAL DIFFERS BY EXIT PATH, AND EACH LOSS IS DELIBERATE.
      ON FAILURE the captured bytes are DISCARDED. There is nowhere to put
      them: stderr must hold the envelope alone, and stdout is the success
      channel. The loss is a dependency diagnostic, and it is bounded, because
      the envelope carries the error and the exit code carries the outcome.
      ON SUCCESS the captured bytes are REPLAYED to stderr. Nothing parses
      stderr on success, so the guard protects nothing there, and a silent
      command that takes 30 seconds for a first-run model download looks hung.
      WHAT REPLAY DOES NOT RESTORE IS THE TIMING. The bytes arrive after the
      wait they explain, so a progress bar reads as a block of finished frames
      rather than as live progress. That is a chosen trade and not an
      oversight. The bytes are replayed VERBATIM, because cleaning them would
      mean parsing a progress format, which is the coupling this guard exists
      to avoid.

    ⚠️ FILE DESCRIPTOR 2 IS PROCESS-GLOBAL, so for the length of this window
    ANYTHING in the process that writes to stderr is captured, and not the
    handler alone. The hazard is LATENT rather than live: this package starts
    no thread today. Add a worker thread that logs, and its output joins the
    capture. Do not read this guard as a per-caller channel.

    FAILS OPEN. If the descriptor cannot be duplicated, or the capture file
    cannot be created (an unusable temporary folder), this yields without
    guarding, so the command behaves as it did before rather than failing for
    a reason the caller cannot act on.

    ⚠️ WHAT FAILING OPEN COSTS, STATED SO THAT NOBODY CLOSES IT. On that path
    every emitter in the process reaches stderr directly, so free text CAN
    precede the envelope and a caller parsing the stream can fail. That is the
    ONLY live path on which it can: inside the guard the descriptor is held,
    and no module in the import closure writes to stderr before `main()`
    reaches this window.

    DO NOT TURN THIS INTO A REFUSAL. A caller whose process cannot dup a
    descriptor still needs the envelope and the exit code, which are what
    carry the error. Refusing the command instead would convert a degraded
    report into a failed operation, and it would do so for a condition the
    caller cannot diagnose or repair from the message. A corrupt parse is
    recoverable; a command that refuses to run is not.
    """
    global _ENVELOPE_STREAM

    try:
        saved_fd = os.dup(2)
    except OSError:
        yield None
        return

    try:
        capture = tempfile.TemporaryFile()
    except OSError:
        os.close(saved_fd)
        yield None
        return
    previous_envelope = _ENVELOPE_STREAM
    envelope_stream = os.fdopen(saved_fd, "w", buffering=1, closefd=False)
    replay = False

    sys.stderr.flush()
    os.dup2(capture.fileno(), 2)
    _ENVELOPE_STREAM = envelope_stream

    try:
        yield capture
        replay = True
    except SystemExit as exc:
        # `_success` exits 0 and `_error` exits non-zero, so the exit code IS
        # the outcome. A bare `sys.exit()` carries None and counts as success.
        replay = exc.code in (0, None)
        raise
    finally:
        # ⚠️ A FAILURE IN THE REPORTING PATH MUST NOT CHANGE THE OUTCOME OF AN
        # OPERATION THAT SUCCEEDED. Writing a diagnostic is BEST EFFORT. The
        # exit status is a CONTRACT about the operation, and the two are not
        # the same promise.
        #
        # THE DEFECT THIS CLOSES, and it needs an ordinary command line rather
        # than a constructed one. `cmd 2>&1 | head` leaves stderr a pipe with
        # no reader once head stops. The replay below then raised, `_error`
        # failed writing its own envelope to that same broken stream, and the
        # process exited non-zero AFTER the handler had printed a success
        # envelope on stdout. Stdout said success and the exit code said
        # failure, for a command that did what it was asked.
        #
        # THE TWO FAILURE CLASSES ARE DIFFERENT AND BOTH ARE REACHABLE, so the
        # clause names each. MEASURED, not assumed: a write to a reader-less
        # pipe raises BrokenPipeError, which IS an OSError. A flush on a Python
        # file object that is CLOSED raises ValueError, which is NOT an
        # OSError. An OSError-only clause covers the first and lets the second
        # through.
        _best_effort_report(sys.stderr.flush)
        _best_effort_report(envelope_stream.flush)

        # STATE, NOT REPORTING, SO IT STAYS OUTSIDE THE BOUND. A descriptor
        # left pointing at the capture silences the whole process, which is a
        # worse outcome than a raise a caller can see.
        _ENVELOPE_STREAM = previous_envelope
        os.dup2(saved_fd, 2)

        # ⚠️ CLOSE THE PRIVATE HANDLE BEFORE ITS DESCRIPTOR GOES AWAY, AND CLOSE
        # IT BEST EFFORT. When the envelope write above met a reader-less
        # stream, the bytes are STILL PENDING inside this handle: a failed flush
        # does not discard them. The next line closes the descriptor beneath it.
        # Left open, the handle keeps that residue over a descriptor that has
        # gone, and its finalizer attempts one more flush and raises EBADF.
        #
        # WHY THAT MATTERS RATHER THAN BEING TIDINESS. In a SPAWNED process the
        # interpreter turns that into `Exception ignored` text and exit 120,
        # which discards the exit code the command chose. IN-PROCESS, which the
        # unit tests of this CLI are, it surfaces as an unraisable exception
        # inside the test runner. `_neutralise_unwritable_std_streams` cannot
        # reach either case: it runs from `__main__` only, and it acts on the
        # two standard streams rather than on this private handle.
        #
        # BEST EFFORT, because the close itself flushes and so can raise the
        # same BrokenPipeError. A bare close would replace the outcome of the
        # operation with a failure of the report, which is the defect this whole
        # block exists to prevent.
        _best_effort_report(envelope_stream.close)
        os.close(saved_fd)

        if replay:
            _best_effort_report(_replay_capture, capture)
        capture.close()


def _success(result, **extra) -> NoReturn:
    """Print a success JSON envelope to stdout and exit 0.

    PAYLOADS ARE DATA, MESSAGES ARE DISPLAY. A success payload is a machine
    contract, so no structured field in it is escaped: an identity a caller
    must pass back (`id`, `memory_id`, `project_id`, `session_id`) is the
    STORED value, byte for byte, or the round trip breaks. Display escaping
    belongs to human-readable strings only, and those are produced by the
    error and diagnostic paths (see `_error`), never here.

    THE EXIT STATUS DOES NOT DEPEND ON THE WRITE LANDING. A caller that pipes
    this command into a program that stops reading, such as `head`, leaves
    stdout a pipe with no reader. The operation is finished by then, so a
    failed write is a lost REPORT and not a failed COMMAND.

    ⚠️ THE WRAP HERE DELIVERS ONLY HALF OF THAT, AND AN EARLIER WORDING CLAIMED
    THE WHOLE OF IT. `_best_effort_report` bounds the write it wraps, which is
    the case where the write RAISES. A piped stdout is block buffered, so a
    small envelope lands in the buffer and this call raises NOTHING. The
    interpreter flushes those bytes during finalization, that flush meets the
    reader-less pipe, and the process exits 120 with `Exception ignored while
    flushing sys.stdout` on the terminal of the caller. Measured, on the shipped
    handler.
    `_neutralise_unwritable_std_streams`, called from the `__main__` block, is
    what closes the second case. Read the two together: this wrap keeps the
    exception out of the handler, and that step keeps the exit status intact.

    `extra` adds top-level keys beside `result` (`_hidden_bucket_scope`).
    """
    _best_effort_report(
        print, json.dumps({"ok": True, "result": result, **extra}, indent=2, default=str)
    )
    sys.exit(0)


def _error(error_type, message, exit_code=1, **extra) -> NoReturn:
    """Print an error JSON envelope to stderr and exit with given code.

    Any extra kwargs are merged into the envelope (e.g. allowed_fields).

    MESSAGES ARE DISPLAY, PAYLOADS ARE DATA. `message` is human-readable
    text, so the call site renders every caller- or store-controlled value
    in it inert with `escape_for_envelope` before it gets here; structured
    fields carried in `**extra` are data and stay raw unless they are
    themselves diagnostic display (the AMBIGUOUS_PREFIX list is the
    documented exception, carrying a display `id` beside a replay `raw_id`).

    WRITES THROUGH `_envelope_stream()`, NOT THROUGH `sys.stderr` DIRECTLY.
    Inside a guarded handler that resolves to a private handle on the original
    stderr, so the envelope leaves the process on file descriptor 2 while a
    dependency writing to that descriptor is captured instead.

    THE EXIT CODE SURVIVES A FAILED WRITE, AND IT IS THE POINT OF THE GUARD
    HERE. If the stream carrying this envelope is unwritable, the caller loses
    the TEXT and keeps the NON-ZERO EXIT CODE. That is the correct trade: the
    exit code is the smaller and more reliable channel, and it continues to
    carry the outcome. Left unguarded, a broken stream replaced this call with
    an exception, and the process died with a status that described the
    reporting failure rather than the operation.
    """
    envelope = {"ok": False, "error": error_type, "message": message}
    envelope.update(extra)
    _best_effort_report(print, json.dumps(envelope), file=_envelope_stream())
    sys.exit(exit_code)


def _refuse_live_db_under_pytest(db_path) -> None:
    """Refuse the live store when a TEST PROCESS spawned us.

    THE DEFECT THIS CLOSES. `--db-path` is how a test scopes its writes, and
    omitting it selects whatever the default resolves to -- the developer's
    real `memory.db` unless something has redirected it. A test that forgets it
    does not fail -- it succeeds, against whichever store that is. Requiring
    the parameter upstream makes the choice visible but not safe: the value may
    still be None, and an empty string is falsy, so it takes the same branch.
    This is the mechanical half.

    WHY AN ENVIRONMENT VARIABLE AND NOT `"pytest" in sys.modules`. This process
    is a FRESH INTERPRETER: the parent runs pytest, we do not. So a child-side
    guard cannot detect pytest by introspection and must key on something
    INHERITED. `PYTEST_CURRENT_TEST` is the only standard signal that crosses
    the boundary. The choice is FORCED, not preferred; an in-process check is
    not an available alternative.

    THE CONDITION THAT MAKES THAT TRUE, stated so it can be checked rather than
    trusted: `pytest` stays out of this interpreter's `sys.modules` SO LONG AS
    NO MODULE AUTO-IMPORTED AT STARTUP TRANSITIVELY REACHES IT. That is a
    property of the environment's IMPORT GRAPH -- `sitecustomize`, `usercustomize`,
    a `.pth` file, anything on `PYTHONPATH` that runs at startup -- and this
    function cannot verify it. Measurements confirm it holds today; they cannot
    establish it holds always, and an earlier wording here claimed the stronger
    thing.

    ⚠️ THE FAIL DIRECTION IS ALLOW, AND THE INSTRUMENT IS BLIND TO IT. A startup
    module whose import closure reaches pytest would take the early return in
    EVERY spawned child, disabling this guard everywhere at once. A spawn census
    would look byte-identical, because a census counts spawns and cannot see
    refusals that did not happen. Nothing here detects its own exemption.

    AND THE SAME BLINDNESS IS REACHABLE TODAY, WITHOUT WAITING FOR THAT CHANGE.
    A caller that clears the environment strips `PYTEST_CURRENT_TEST`, so this
    guard reads a clean process and admits the write. `env -i` does it, and so
    does a selective unset. THE HAZARD IS NOT IN THE FUTURE TENSE. The
    paragraph above describes only the startup-module route, which reads as
    though the danger has not arrived yet.

    THE PART THAT INVERTS THE USUAL THREAT INTUITION, and it is why this
    survived review: clearing the environment is what a CAREFUL caller does to
    isolate a probe. It is a habit, not an attack. So the more careful the
    caller, the more likely this guard goes blind, and a reviewer who imagines
    an adversary passes it.

    NO IN-PROCESS PROPERTY CLOSES THIS, and that is a BOUND rather than a
    to-do. The separating fact is CALLER IDENTITY, and for a fresh interpreter
    that lives only in the environment, so a stronger predicate is not
    available here. The parent-side sibling in `archive_pin._run_memory_cli`
    CAN add `"pytest" in sys.modules`, because that one runs in the pytest
    interpreter. This one cannot, which is the same forced choice recorded
    above, stated as a residual rather than as a justification.

    WHY IT IS GATED, AND WHY THE GATE IS NOT OPTIONAL. `archive_pin --index N`
    is the curator's documented production invocation and it passes NO
    `--db-path` -- production SHOULD use the real store. An ungated refusal
    would break that command outright, and it is the command
    `/PACT:prune-memory` keys its refuse-or-proceed decision on. That is a
    cardinal over-block on the one path whose purpose is not destroying
    content. Outside pytest this function returns immediately.

    DEPENDENCY WITH AN `ALLOW` FAIL DIRECTION -- the reason its tripwire test
    is not optional. This guard works only because the spawning parent hands us
    a FULL copy of its environment. Hardening that to a minimal allowlist is a
    plausible and otherwise desirable change, and it would DISABLE this guard
    silently while every test still passed. Nothing here can detect that; the
    detector is the test asserting the child actually receives the variable.

    SCOPE: SPAWNED CHILDREN ONLY, and the `sys.modules` check is what enforces
    it. `main()` is also called IN-PROCESS by the CLI's own unit tests, which
    patch `PACTMemory` and open no store at all -- and one of them exists
    precisely to assert that an omitted `--db-path` yields `db_path=None`.
    Firing there would refuse a contract the CLI is supposed to have. Because
    an in-process caller DOES have pytest imported, that case is separable,
    and the same fact that forces the env signal for children also identifies
    them: `"pytest" not in sys.modules` means "I am a fresh interpreter".

    This is the guard's specified reach, not a concession to those tests: the
    design bounds it to subprocess spawns and records that the in-process
    class is out of its range, covered upstream by `build_verdict`'s required
    parameter and by the caller-side falsy-but-present rejection. RESIDUAL,
    stated rather than implied: an in-process `main()` call with a real
    `PACTMemory` and no `--db-path` would still reach the live store.
    Nothing here catches that, and nothing currently does it.

    BOUNDED GAP, stated rather than implied: pytest POPS `PYTEST_CURRENT_TEST`
    between items, so it is absent during collection and around
    session-scoped-fixture setup. A spawn from either of those is NOT covered.
    """
    if db_path is not None:
        return
    if "pytest" in sys.modules:
        return          # in-process caller -- out of this guard's scope
    current_test = os.environ.get("PYTEST_CURRENT_TEST")
    if not current_test:
        return
    # THE MESSAGE STATES THE OBSERVATION, NOT AN INFERENCE FROM IT. The guard
    # sees an environment variable; it does NOT see a pytest run. Those come
    # apart -- an exported or inherited PYTEST_CURRENT_TEST reaches a plain
    # shell with no test anywhere -- and an earlier wording asserted the
    # inference ("this process was spawned from a pytest run"), which is
    # simply false in exactly the case a curator hits.
    #
    # IT NAMES THE VARIABLE, so the reader can check and clear it. A refusal
    # that will not say what it keyed on cannot be self-diagnosed.
    #
    # ⚠️ THE REMEDY IS AUDIENCE-SPECIFIC AND THE TWO ANSWERS ARE OPPOSITE.
    # For a test, --db-path is right. For a CURATOR archiving a pin, it is
    # actively destructive: the archive would land in a throwaway database,
    # the verdict would report success, and the pin would become eligible for
    # deletion with its only copy in a file about to be discarded. An earlier
    # wording gave the test answer to both. A correct guard with the wrong
    # remedy can destroy exactly what the guard protected, so the curator's
    # branch says do NOT pass --db-path.
    _error(
        "UNSCOPED_TEST_DB",
        "refusing to open the default memory database: PYTEST_CURRENT_TEST "
        "is set in this process's environment, no --db-path was given, and "
        "`pytest` is absent from this interpreter, which is what scopes this "
        "guard to spawned children. Those three facts are the whole of what "
        "it observed. It does "
        "NOT resolve the default location, so it cannot say WHICH database a "
        "write would reach: with PACT_TEST_MEMORY_DIR set the default is already "
        "redirected, and without it the default is the real store. If this "
        "IS a test, pass "
        "--db-path pointing at a temporary database. If you are ARCHIVING A "
        "PIN and meant to use the real store, do NOT pass --db-path -- that "
        "would archive into a throwaway database and make the pin eligible "
        "for deletion; instead unset PYTEST_CURRENT_TEST and run again. "
        f"PYTEST_CURRENT_TEST={current_test}",
        exit_code=2,
    )


def _scrub(msg: str) -> str:
    """
    Replace the user's home directory with '~' in an error message.

    Handles both the raw `~` expansion and the realpath form (which may
    differ on macOS where `/Users/foo` resolves through `/System/Volumes/Data`
    or similar). Guards against an empty/unset HOME — if expanduser returns
    the literal '~', no substitution is applied.

    Applied to caller-visible error envelopes so absolute paths don't leak
    into stderr for callers piping JSON envelopes into logs.
    """
    if not msg:
        return msg
    home = os.path.expanduser("~")
    # Empty HOME → expanduser returns the literal '~'. Don't substitute '~'
    # for '~' (no-op) and don't realpath an empty path.
    if home and home != "~":
        real_home = os.path.realpath(home)
        # Order matters: replace the longer/realpath form first so partial
        # overlaps don't leave a trailing suffix.
        if real_home != home:
            msg = msg.replace(real_home, "~")
        msg = msg.replace(home, "~")
    return msg


def _scope_refusal(exc: BaseException) -> None:
    """Exit with a scope refusal's envelope, its token by its kind: an
    identity that does not resolve is `PROJECT_IDENTITY_UNRESOLVED` on every
    command, and only a real `CLAUDE_PROJECT_DIR`/session-record
    disagreement is `SCOPE_DISAGREEMENT`. Both exit 1."""
    _error(
        "PROJECT_IDENTITY_UNRESOLVED"
        if isinstance(exc, ProjectIdentityUnresolvedError)
        else "SCOPE_DISAGREEMENT",
        _scope_disagreement_message(exc),
    )


def _scope_disagreement_message(exc: BaseException) -> str:
    """A scope-refusal message as RENDERED: its values made inert.

    Used by BOTH refusal arms — an env/record disagreement and an unresolved
    identity — so every rendered CLI message follows one escaping discipline
    and a marker-shaped sequence in the output was produced by the escaper.
    The exception carries the values RAW for programmatic callers (see
    `format_project_dir_disagreement`); this is where they become display
    markers, matching how `DB_PATH_NOT_FOUND` renders its path.
    """
    return escape_for_envelope(_scrub(str(exc)))


def _json_object_payload(args) -> dict:
    """The JSON object a `save` or `update` was given, from the argument or
    from stdin. Every refusal here is bad input and exits 2: no payload
    (MISSING_INPUT), text that is not JSON (INVALID_JSON), and JSON that is
    not an object (INVALID_INPUT). Opens no store."""
    if args.stdin or args.json_data == "-":
        # '-' is a stdin sentinel (Unix convention). Bare '-' is never
        # valid JSON, so accepting it as "read stdin" carries no data
        # meaning and saves a wasted INVALID_JSON round-trip.
        raw = sys.stdin.read()
        if not raw.strip():
            channel = "--stdin" if args.stdin else "'-'"
            _error(
                "MISSING_INPUT",
                f"{channel} received empty input; provide JSON via "
                "--stdin or as an argument",
                exit_code=2,
            )
    elif args.json_data and args.json_data.strip():
        raw = args.json_data
    else:
        # An empty or whitespace-only argument is no payload, as on stdin.
        _error("MISSING_INPUT", "Provide JSON as argument or use --stdin", exit_code=2)

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        _error("INVALID_JSON", f"Failed to parse JSON: {exc}", exit_code=2)

    if not isinstance(payload, dict):
        _error(
            "INVALID_INPUT",
            "JSON input must be an object, not a list or scalar",
            exit_code=2,
        )
    return payload


def cmd_save(args, db_path=None):
    """Handle the 'save' subcommand."""
    memory_dict = _json_object_payload(args)

    memory = PACTMemory(db_path=db_path)
    try:
        # Pass the kwarg ONLY when suppressing, so the default call site
        # stays literally `memory.save(memory_dict)`. That is a stronger form
        # of "existing callers are unaffected" than relying on the parameter
        # default: the call is byte-identical, not merely equivalent. The
        # suite's existing exact-call assertions pin this, and they were
        # right to -- they caught the weaker version.
        save_kwargs = {}
        if getattr(args, "no_sync", False):
            save_kwargs["sync_to_claude"] = False
        # Same conditional-kwarg discipline as --no-sync above, for the same
        # reason: an unflagged save must still call `memory.save(memory_dict)`
        # byte-identically, not merely equivalently.
        claude_md_root = getattr(args, "claude_md_root", None)
        if claude_md_root:
            save_kwargs["claude_md_root"] = Path(claude_md_root)
        memory_id = memory.save(memory_dict, **save_kwargs)
    except LegacyBucketWriteRefusedError as exc:
        # A REFUSAL, EXIT 1, NOT BAD INPUT: whether this session may write the
        # bucket depends on the store's evidence, and the same payload is
        # accepted from a session that owns it. No field list and no
        # field-validation note.
        _error(
            "LEGACY_BUCKET_WRITE_REFUSED", _scope_disagreement_message(exc), exit_code=1
        )
    except ProjectScopeDisagreementError as exc:
        # An unresolved identity (the subclass) and an env/session-record
        # disagreement each get their own token (`_scope_refusal`).
        _scope_refusal(exc)
    except PayloadIdRefusedError as exc:
        # Before the field-validation arm: no field list and no field note.
        _error("INVALID_INPUT", escape_for_envelope(_scrub(str(exc))), exit_code=2)
    except ValueError as exc:
        _error(
            "ValueError",
            # Rendered inert: a ValueError on this path can embed a
            # caller-supplied identifier or field name.
            escape_for_envelope(_scrub(str(exc)))
            # The id/created_at note explains a field-list refusal only.
            + (" (Note: 'id' and 'created_at' are accepted on save and stripped "
               "before validation.)" if hasattr(exc, "allowed_fields") else ""),
            exit_code=2,
            # Prefer the list the error itself carries, so this array and
            # the message's sentence are one computation. The constant is a
            # fallback for ValueErrors raised elsewhere on this path, which
            # carry no field list and whose envelope shape is unchanged.
            allowed_fields=getattr(exc, "allowed_fields", sorted(CALLER_FACING_CREATE_FIELDS)),
        )
    # Carry the embedding outcome to the command-line caller. Without this the
    # CLI reports a bare memory_id, so a save that stored no vector is
    # indistinguishable from one that did -- which is the defect this field
    # exists to close, for the only consumer most callers have.
    #
    # `degraded:<mode>` is a SUCCESS state, not an error: the record saved, and
    # only semantic search is unavailable. It is added to the success envelope
    # alone; the error envelope's key set is pinned by a test and a degraded
    # save is not an error.
    #
    # `sync_status` JOINS IT HERE, AND THE TWO FIELDS DO NOT READ ALIKE.
    # `embedding_status` is PARTIAL: it reports a problem and is absent when the
    # embedding succeeded. `sync_status` is set on every branch that REACHES the
    # sync gate, `wrote` and `refused` included -- so Do NOT read an absent
    # `sync_status` as a successful sync. That inference is the defect the field
    # exists to remove: across this process boundary a refused sync and a
    # suppressed one both used to reach the parent as nothing at all, which is
    # indistinguishable from a sync that worked.
    #
    # IT IS NOT TOTAL, AND THIS COMMENT USED TO SAY IT WAS. The old wording read
    # "absent only when no save ran", which is false: `save()` clears the field
    # at entry and THEN calls `_ensure_ready()`, which installs dependencies and
    # runs embedding migration and can raise. A save that dies there leaves the
    # field absent with a save having run. The env/record refusal above it does
    # set `refused` before raising, so that path is covered -- but covering one
    # early exit is not totality, and naming the field total invited exactly the
    # "absent means nothing happened" inference the rest of this comment forbids.
    # Only the CLAIM is corrected here; making the field total would be a
    # behaviour change and is not in scope.
    result = {"memory_id": memory_id}
    embedding_status = memory.last_embedding_status
    if embedding_status is not None:
        result["embedding_status"] = embedding_status
    sync_status = memory.last_sync_status
    if sync_status is not None:
        result["sync_status"] = sync_status
    # `project_scope` IS PRESENT ON EVERY SUCCESS ENVELOPE, and that is the
    # whole of what this surface can say about it. `save()` assigns it only
    # after the store write is read back and verified, and this block is
    # reached only when `save()` RETURNED -- a save that refused or failed left
    # through the error envelope above and never arrives here. So on THIS
    # surface the key is always emitted, and its presence means the record was
    # filed. The `is not None` guard below is defensive, not a branch a
    # successful save can take.
    #
    # THE ABSENCE CASE IS REAL BUT IT IS NOT VISIBLE FROM HERE. In the Python
    # API absence means only "this process did not confirm a filing" -- no save
    # ran, or a save ran and exited before its write was verified -- and it
    # does NOT mean nothing was written, because the exit can land after
    # `create_memory` returned. A CLI caller never meets that: a save that
    # refused or failed leaves through the error envelope above, carrying no
    # `project_scope` key at all. Do not carry the API's weaker absence into a
    # reading of this envelope, and do not carry this envelope's simplicity
    # back into the API. `last_project_scope`'s own docstring is the contract
    # for that frame.
    #
    # What it NEVER means, in any frame, is "the scope was fine". It reports
    # and does not judge, so it has no false-positive rate by construction.
    #
    # Its `location_divergence` key IS NOT A MISFILE FLAG: it compares the
    # process's working directory against what the record was filed under, so
    # False means only that those two agree. A record ABOUT another project,
    # written from the correct directory, shows False and is still misfiled.
    project_scope = memory.last_project_scope
    if project_scope is not None:
        # RAW, like every structured field: the disclosure is data a caller
        # may compare, and the update path reads the same values from the
        # instance. Display escaping belongs to messages only.
        result["project_scope"] = project_scope
    _success(result)


def cmd_search(args, db_path=None):
    """Handle the 'search' subcommand."""
    memory = PACTMemory(db_path=db_path)
    current_file = getattr(args, "current_file", None)
    # NO `sync_status` HERE, AND THE REASON IS AN OBSERVATION RATHER THAN A
    # PROPERTY. As of 2026-08-04 this call passes `sync_to_claude=False`
    # unconditionally, so no sync can happen on the search path. The sync
    # `search` would otherwise perform is `sync_retrieved_to_claude_md`, the
    # SIBLING writer. That function is annotated `-> SyncResult` and all six of
    # its returns are `SyncResult`, so the reason IS produced, and
    # `PACTMemory.search` now keeps it on `last_sync_status` instead of
    # discarding it. THIS ENVELOPE STILL HAS NO `sync_status` FIELD because the
    # call below cannot sync at all: with `sync_to_claude=False` the writer is
    # never reached, so the field would report a write that was suppressed by
    # the caller for every invocation. If that argument ever becomes
    # caller-controlled, this envelope needs the field too. Do not read its
    # absence as "search never syncs".
    # Conditional kwarg, for the reason `cmd_save` states two functions up: an
    # unflagged call must stay BYTE-IDENTICAL, not merely equivalent, because
    # the suite pins these calls exactly. Passing `claude_md_root=None`
    # unconditionally is equivalent in behaviour and different in argv, and the
    # exact-call assertions were right to catch it.
    search_kwargs = {}
    search_root = getattr(args, "claude_md_root", None)
    if search_root:
        search_kwargs["claude_md_root"] = Path(search_root)
    results = memory.search(
        args.query, current_file=current_file, limit=args.limit,
        sync_to_claude=False, **search_kwargs
    )
    _success([r.to_dict() for r in results], **_hidden_bucket_scope(memory))


def _hidden_bucket_scope(memory) -> dict:
    """`{"legacy_scope": <record>}` when this read left an old folder-name
    bucket out (`hidden_legacy_buckets`, the rule the stale Working Memory
    section uses) or read one on session evidence alone
    (`included_unverified`), and `{"earlier_ids": [{id, rekey}]}` when it left out a
    bucket of this repository under an earlier canonical id, and
    `{"identity_declined": {decline_reason, folder_bucket, memory_count}}`
    when no project id resolved, so the read covered nothing
    (`PACTMemory.identity_decline_report`), and
    `{"pin_hidden_origin": {id, memory_count}}` when a pin left out the
    bucket this checkout's origin names and no session places it here
    (`PACTMemory.unplaced_origin_bucket`), and
    `{"setting_hidden_folder": {id, memory_count}}` when the user-scope
    `project_id` setting gives this folder a folder-name id other than its
    own name and the folder's own bucket holds memories
    (`PACTMemory.setting_hidden_folder_bucket`); else {}. The stderr notice says
    the same; this puts it on stdout too, beside `result`, so a caller
    reading only stdout sees why rows are missing.

    These are store reads made after the verb's own work, and a store fault
    in them fails the command (exit 3) rather than reporting a result with
    the records left out. `list` and `search` have written nothing by then;
    `sync` has, and says so in its failure message (`cmd_sync`)."""
    state = memory._legacy_scope_state
    # A BUCKET READ ON SESSION EVIDENCE ALONE hides nothing and is named all
    # the same: a row no session wrote may be another checkout's, and the
    # caller reading `result` must be able to tell which rows to review.
    extra = (
        {"legacy_scope": state}
        if hidden_legacy_buckets(state) or (state or {}).get("included_unverified")
        else {}
    )
    # A CANONICAL BUCKET UNDER AN EARLIER ID of this repository is not read
    # either; the stderr notice names it with its rekey command.
    earlier = getattr(memory, "_earlier_canonical", None) or {}
    if earlier:
        extra["earlier_ids"] = [
            {"id": bucket, "rekey": command} for bucket, command in sorted(earlier.items())
        ]
    # AN EMPTY RESULT BECAUSE NO ID RESOLVED is not an empty project.
    declined = memory.identity_decline_report()
    if isinstance(declined, dict):
        extra["identity_declined"] = declined
    # ROWS UNDER THE ID THE ORIGIN NAMES, WHICH A PIN LEAVES OUT and nothing
    # places here: named with their count and, unlike an earlier id, no command.
    unplaced = memory.unplaced_origin_bucket()
    if isinstance(unplaced, dict):
        extra["pin_hidden_origin"] = unplaced
    # THE FOLDER'S OWN BUCKET, WHICH A FOLDER-NAME USER SETTING LEAVES OUT:
    # named with its count and no command.
    setting_hidden = memory.setting_hidden_folder_bucket()
    if isinstance(setting_hidden, dict):
        extra["setting_hidden_folder"] = setting_hidden
    # A BUCKET WHOSE ID DIFFERS FROM THIS CHECKOUT'S ONLY BY LETTER CASE, on a
    # host not known to ignore case: named with its count and no command.
    variants = memory.case_variant_buckets()
    if variants:
        extra["case_variant_ids"] = variants
    return extra


def cmd_list(args, db_path=None):
    """Handle the 'list' subcommand."""
    memory = PACTMemory(db_path=db_path)
    results = memory.list(limit=args.limit)
    _success([r.to_dict() for r in results], **_hidden_bucket_scope(memory))


def cmd_get(args, db_path=None):
    """Handle the 'get' subcommand.

    Accepts a full 32-char memory ID or a unique prefix. Ambiguous prefix
    surfaces as an AMBIGUOUS_PREFIX envelope including a capped match list,
    truncation flag, and total match count.
    """
    memory = PACTMemory(db_path=db_path)
    try:
        result = memory.get(args.memory_id)
    except ProjectScopeDisagreementError as exc:
        # A NAMED, EXPECTED REFUSAL, NOT AN INTERNAL FAULT. A prefix is
        # refused when the project identity cannot be resolved (a full id
        # still resolves), and `ProjectIdentityUnresolvedError` is this
        # class's subclass. The envelope and exit code match update/delete;
        # without this clause it would reach main()'s generic handler as
        # SYSTEM_ERROR exit 3, which sends a caller looking for a bug in the
        # store instead of at its own project declaration.
        _scope_refusal(exc)
    except PrefixTooShortError as exc:
        _error(
            "PREFIX_TOO_SHORT",
            str(exc),
            minimum=exc.minimum,
        )
    except AmbiguousPrefixError as exc:
        # Scrub user HOME from each match's `context` snippet so a memory
        # whose context recorded an absolute path doesn't leak it via the
        # disambiguation envelope. Per-site scrub keeps the redaction
        # obvious; do not centralize into `_error`. THEN RENDER IT INERT:
        # `_scrub` only redacts HOME and does not escape, so a control or
        # bidi character would otherwise reach the terminal of a reader
        # that parses the envelope and prints it. `matches[].id` is already
        # the display form and `matches[].raw_id` is the replay-only raw
        # value; see AmbiguousPrefixError for that contract.
        scrubbed_matches = [
            {**m, "context": escape_for_envelope(_scrub(m["context"]))}
            for m in exc.matches
        ]
        _error(
            "AMBIGUOUS_PREFIX",
            str(exc),
            # Echoed caller input, escaped for the same reason as the message:
            # a parsed envelope is printed by its reader. `exc.prefix` stays
            # raw on the exception for programmatic callers; this field and
            # the message are the rendering boundary.
            prefix=escape_for_envelope(exc.prefix),
            matches=scrubbed_matches,
            matches_capped=exc.matches_capped,
            total_matches=exc.total_matches,
        )
    if result is None:
        # The id is CALLER INPUT and this is the one place it is echoed back.
        # Escape it before it reaches a rendered envelope: a control or bidi
        # character would otherwise reach the reader's terminal verbatim.
        _error("NOT_FOUND", f"Memory '{escape_for_envelope(args.memory_id)}' not found")
    _success(result.to_dict())


def cmd_status(args, db_path=None):
    """Handle the 'status' subcommand."""
    memory = PACTMemory(db_path=db_path)
    status = memory.get_status()
    _success(status)


def cmd_setup(args, db_path=None):
    """Handle the 'setup' subcommand."""
    ok = ensure_initialized(db_path=db_path)
    if ok:
        status = get_setup_status()
        _success({
            "status": "ready",
            "message": "Memory system initialized successfully",
            "details": status,
        })
    else:
        # NAME THE CAUSE. `ensure_initialized` answers only False, so the
        # step that failed is run once more for its error: whatever sqlite
        # raised (not a database, a directory, read-only, locked, damaged
        # pages) is reported as every other verb reports a store fault.
        from scripts.database import initialize_database
        from scripts.database import sqlite3 as db_sqlite3

        try:
            initialize_database(db_path)
            # THE REPEAT CAN SUCCEED where the first run met a passing
            # condition (a lock another process held): the store is then
            # initialised, and that is what setup reports.
            if ensure_initialized(db_path=db_path):
                _success({
                    "status": "ready",
                    "message": "Memory system initialized successfully",
                    "details": get_setup_status(),
                })
        except (db_sqlite3.DatabaseError, PermissionError) as exc:
            # A PERMISSION FAULT GOES THE SAME WAY: a store folder this process
            # may not search is named with what to check, as every verb names it.
            _exit_store_fault(
                exc, Path(db_path) if db_path else resolve_db_path(), "SETUP_FAILED"
            )
        except Exception as exc:  # noqa: BLE001 — reported, never raised past setup
            _error(
                "SETUP_FAILED",
                "Memory system initialization failed: "
                + escape_for_envelope(_scrub(str(exc))),
                exit_code=3,
            )
        _error("SETUP_FAILED", "Memory system initialization failed", exit_code=3)


def cmd_update(args, db_path=None):
    """Handle the 'update' subcommand.

    Accepts a full 32-char memory ID or a unique prefix. Ambiguous prefix
    refuses the update and surfaces an AMBIGUOUS_PREFIX envelope.
    """
    updates = _json_object_payload(args)

    memory = PACTMemory(db_path=db_path)
    try:
        resolved_id = memory.update(args.memory_id, updates, replace=args.replace)
    except ProjectScopeDisagreementError as exc:
        # Same deliberate refusal shape as cmd_save: both values + remedy.
        _scope_refusal(exc)
    except LegacyBucketWriteRefusedError as exc:
        # Before the field-validation ValueError arm below, for the same
        # envelope and exit code as cmd_save's.
        _error(
            "LEGACY_BUCKET_WRITE_REFUSED", _scope_disagreement_message(exc), exit_code=1
        )
    except PayloadIdRefusedError as exc:
        # Before the field-validation arm: no field list and no field note.
        _error("INVALID_INPUT", escape_for_envelope(_scrub(str(exc))), exit_code=2)
    except PrefixTooShortError as exc:
        # Order: PrefixTooShortError IS a ValueError; catch it before the
        # field-validation ValueError handler below.
        _error("PREFIX_TOO_SHORT", str(exc), minimum=exc.minimum)
    except AmbiguousPrefixError as exc:
        # Scrub user HOME from each match's `context` snippet so a memory
        # whose context recorded an absolute path doesn't leak it via the
        # disambiguation envelope. Per-site scrub keeps the redaction
        # obvious; do not centralize into `_error`. THEN RENDER IT INERT:
        # `_scrub` only redacts HOME and does not escape, so a control or
        # bidi character would otherwise reach the terminal of a reader
        # that parses the envelope and prints it. `matches[].id` is already
        # the display form and `matches[].raw_id` is the replay-only raw
        # value; see AmbiguousPrefixError for that contract.
        scrubbed_matches = [
            {**m, "context": escape_for_envelope(_scrub(m["context"]))}
            for m in exc.matches
        ]
        _error(
            "AMBIGUOUS_PREFIX",
            str(exc),
            # Echoed caller input, escaped for the same reason as the message:
            # a parsed envelope is printed by its reader. `exc.prefix` stays
            # raw on the exception for programmatic callers; this field and
            # the message are the rendering boundary.
            prefix=escape_for_envelope(exc.prefix),
            matches=scrubbed_matches,
            matches_capped=exc.matches_capped,
            total_matches=exc.total_matches,
        )
    except ValueError as exc:
        _error(
            "ValueError",
            # Rendered inert: a ValueError on this path can embed a
            # caller-supplied identifier or field name.
            escape_for_envelope(_scrub(str(exc)))
            # The id/created_at note explains a field-list refusal only.
            + (" (Note: 'id' and 'created_at' are stripped before update "
               "validation.)" if hasattr(exc, "allowed_fields") else ""),
            exit_code=2,
            # Prefer the list the error itself carries, so this array and
            # the message's sentence are one computation. The constant is a
            # fallback for ValueErrors raised elsewhere on this path, which
            # carry no field list and whose envelope shape is unchanged.
            allowed_fields=getattr(exc, "allowed_fields", sorted(CALLER_FACING_UPDATE_FIELDS)),
        )
    if resolved_id is None:
        # The id is CALLER INPUT and this is the one place it is echoed back.
        # Escape it before it reaches a rendered envelope: a control or bidi
        # character would otherwise reach the reader's terminal verbatim.
        _error("NOT_FOUND", f"Memory '{escape_for_envelope(args.memory_id)}' not found")
    # Mirror of the save envelope. An update that failed to re-embed is the
    # costlier case: a save that stored no vector leaves a record merely
    # invisible to semantic search, while an update leaves a vector describing
    # text the record no longer contains. Reporting on save alone would close
    # the milder path and leave the worse one silent.
    #
    # NO `sync_status` HERE EITHER, and again as an observation: as of
    # 2026-08-04 `update()` performs no CLAUDE.md sync at all, so the field
    # would either be absent or -- on a reused instance -- carry a PREVIOUS
    # save's outcome and misreport it as this update's. If `update` ever gains
    # a sync, add the field here rather than letting it inherit one.
    result = {
        "memory_id": resolved_id,
        # THE QUARANTINE COUNT BELONGS IN THE ENVELOPE, not only in a stderr
        # warning: it is the machine-readable half of "N links could not be
        # re-tracked and stayed on their old project". Zero is the normal
        # answer, so the field is always present.
        "last_cascade_skipped": memory.last_cascade_skipped,
    }
    embedding_status = memory.last_embedding_status
    if embedding_status is not None:
        result["embedding_status"] = embedding_status
    _success(result)


def cmd_sync(args, db_path=None):
    """Handle the 'sync' subcommand.

    Rebuilds CLAUDE.md's Working Memory section from this project's newest
    records. The envelope is total: `sync_status` names the outcome in every
    case, and `projected` is 0 with `memory_ids` [] on every outcome but
    `wrote`. `empty` means project identity is unresolved or the project has
    no records; the file was not touched. `kept` means the project has no
    records and the section holds an entry the sync may not clear; the file
    was not touched either. `project_id` is the id the records
    were selected under, so an `empty` can be checked against the project the
    caller expected. A bucket the read left out is named beside `result`
    (`_hidden_bucket_scope`), as `list` and `search` name it, so a sync that
    projects 0 rows says why on stdout.
    """
    memory = PACTMemory(db_path=db_path)
    sync_kwargs = {}
    claude_md_root = getattr(args, "claude_md_root", None)
    if claude_md_root:
        sync_kwargs["claude_md_root"] = Path(claude_md_root)
    try:
        memory_ids = memory.sync(**sync_kwargs)
    except ProjectScopeDisagreementError as exc:
        # Same deliberate refusal shape as cmd_save: both values + remedy.
        _scope_refusal(exc)
    # THE REPORT'S OWN READS RUN AFTER THE SYNC HAS FINISHED, and a store
    # fault in them is still a failure (exit 3): a fault must not read as a
    # clean result. The message says what the sync had already done (written
    # the section, kept it, or left it), so the caller takes the file for
    # neither untouched nor rewritten when it is the other.
    from scripts.database import sqlite3 as db_sqlite3

    try:
        read_scope = list(memory._read_project_scopes())
        hidden = _hidden_bucket_scope(memory)
    except (db_sqlite3.DatabaseError, PermissionError) as exc:
        _exit_store_fault(
            exc,
            Path(db_path) if db_path else resolve_db_path(),
            "SYSTEM_ERROR",
            done=(
                f"The sync itself had finished before this fault: the Working Memory section "
                f"was written with {len(memory_ids)} "
                f"{'entry' if len(memory_ids) == 1 else 'entries'}; only this report of it failed."
                if memory.last_sync_status == "wrote"
                else "The sync itself had finished before this fault: the Working Memory "
                "section holds an entry the sync may not clear and was kept as it was; "
                "only this report of it failed."
                if memory.last_sync_status == "kept"
                else "The sync itself had finished before this fault and left the Working "
                "Memory section as it was; only this report of it failed."
            ),
        )
    _success({
        "sync_status": memory.last_sync_status,
        "projected": len(memory_ids),
        # Structured field: the stored ids, raw like every other payload.
        "memory_ids": memory_ids,
        # THE SAME PAYLOAD VALUE `get_status` REPORTS, AND RAW. The constructor
        # ADOPTS a detected id as found so a read never fails on a value only
        # a write binds; `_project_id_for_envelope()` folds an unusable one
        # to None, because no row can carry it, and returns everything else
        # as stored. It does NOT escape: a structured payload is data, and a
        # caller must see the value the row holds. Calling `memory.project_id`
        # here would skip the fold, so an unusable detected value could reach
        # the envelope.
        "project_id": memory._project_id_for_envelope(),
        # THE SCOPE THIS SESSION READS UNDER, on every outcome: the canonical
        # (or other) id, then an admitted legacy bucket; `[]` with no
        # identity. A consumer counting this project's records must count
        # across all of it, not only `project_id`.
        "read_scope": read_scope,
    }, **hidden)


def cmd_project_file(args, db_path=None) -> NoReturn:
    """Handle the 'project-file' subcommand: print ONE line and exit.

    The line is this session's project memory file as the SessionStart hook
    names it: the same `session_document()` call, so the same anchor, root
    and resolver. A known root prints the document's absolute path whether or
    not the file exists yet (exit 0). An unknown root prints
    `unavailable: <cause>` (exit 3). A path or cause holding a backtick, a
    control or format character or a line break prints
    `unavailable: not a safe path` (exit 3), the hook line's rule, so the
    output is always one line. Reads no store and writes nothing.
    """
    from shared.claude_md_manager import session_document
    from shared.project_scope import unknown_root_reason
    from shared.session_resume import _safe_for_line

    session, doc = session_document()
    if doc is None:
        text = unknown_root_reason(session.cause, session.anchor)
    else:
        text = str(doc.path)
        if _safe_for_line(text):
            print(text)
            sys.exit(0)
    if not _safe_for_line(text):
        text = "not a safe path"
    print(f"unavailable: {text}")
    sys.exit(3)


def _project_candidates(memory, db_path) -> list:
    """Every NON-EMPTY project bucket, with its relation and its remedy.

    A census, not a filtered list: only the operator can decide which legacy
    bucket belongs to this repository, and hiding the ambiguous ones is what
    leaves thousands of memories unreachable with no notice. A command is
    rendered only for the rows `project_candidate_rows` can defend. The store
    is read READ-ONLY (`read_project_bucket_census`), so an absent or
    schema-less store answers an empty list and is NEVER created or given a
    schema by this report; a present store that cannot be opened, or is not
    a readable SQLite database, raises, and the CLI reports exit 3 with the
    remedy named.
    `memory` must already have computed its read scope, which is what names
    the legacy candidate.
    """
    store = Path(db_path) if db_path else resolve_db_path()
    return project_candidate_rows(
        read_project_bucket_census(str(store)),
        current_id=memory._project_scope(),
        legacy_state=memory._legacy_scope_state,
        earlier=getattr(memory, "_earlier_canonical", None),
        declined_legacy=getattr(memory, "_declined_legacy", None),
    )


def _exit_store_fault(exc, store, error, done: str = "") -> NoReturn:
    """Report a store that cannot serve the command: exit 3. `done` is a
    sentence added to the message, for a command that finished its work
    before the fault (what it had already written).

    Every verb keeps one exit code for an OPERATIONAL fault (a locked store,
    an integrity error, an I/O fault), so a corrupt store answers alike
    whichever verb reaches it. Exit 2 stays the bad-input code. The message
    names the store's remedy when it has one and is rendered inert, because
    it echoes a path on a surface a caller prints.
    """
    # A PATH THIS PROCESS MAY NOT LOOK AT (a folder it cannot search) makes
    # every question about it raise; that is the fault to report, with the
    # remedy `_store_present` gives it, never an error of this reporter.
    from scripts.database import sqlite3 as db_sqlite3

    try:
        is_folder = Path(store).is_dir()
    except OSError:
        is_folder = False
    if is_folder:
        # A CALLER MISTAKE, NOT A FAILING DISK: sqlite reports a directory as
        # an I/O or open error, which sends the reader to the hardware.
        message = (
            f"the store path {str(store)!r} is a directory, not a store file "
            f"({exc}). Name the store file itself, not the folder that holds "
            "it; nothing was written."
        )
    else:
        try:
            message = present_store_fault(exc, str(store)) or str(exc)
        except db_sqlite3.OperationalError as unreachable:
            message = str(unreachable)
    if done:
        message = f"{message} {done}"
    _error(error, escape_for_envelope(_scrub(message)), exit_code=3)


def cmd_project_id(args, db_path=None) -> NoReturn:
    """Handle the 'project-id' subcommand family.

    `show` reports the detected identity, how it was decided (`source` and
    `id_shape`), the resolved read scope, and the bucket census. It reads an
    existing store only — a report must not bring a store into existence.
    """
    from scripts.database import sqlite3 as db_sqlite3

    action = getattr(args, "project_id_action", None)
    if action == "show":
        with project_id_show():
            try:
                memory = PACTMemory(db_path=db_path)
                read_scope = memory._read_project_scopes()
                # `repo_root` IS THE IDENTITY ROOT: the root the winning rung resolved
                # and the one the plausibility gate compared legacy rows against. A
                # primary field named `repo_root` that named the PROCESS's repository
                # would be the misdirection this field exists to remove; no earlier
                # release had the field, so nothing depends on another meaning.
                # `process_repo_root` is the root of the process's repository, which
                # from a linked worktree is the main checkout, not the worktree; in a
                # declared-repo session the two fields differ.
                identity_root = memory._project_identity_root
                process_root = main_repo_root()
                _success({
                    "project_id": memory._project_id_for_envelope(),
                    "id_shape": memory._project_id_shape,
                    "source": memory._project_id_source,
                    "override_ignored": memory._override_ignored,
                    # A remote-helper origin's folder-name id says what it shares
                    # and how to isolate it, as the warning does.
                    "identity_detail": (
                        REMOTE_HELPER_DETAIL
                        if memory._project_id_source == "remote helper"
                        else UNUSABLE_ORIGIN_DETAIL
                        if memory._project_id_source == "unusable origin"
                        else LOOPBACK_ORIGIN_DETAIL
                        if memory._project_id_source == "loopback origin"
                        else ssh_alias_detail(_origin_url_of(memory))
                        if memory._project_id_source == "origin remote"
                        else None
                    ),
                    # STRUCTURED DECLINE REASON, not just the warning. A repository
                    # chose the name a basename id would have used, so the refusal
                    # names the cause and the override file that is its remedy; a
                    # caller parsing this envelope never has to read stderr.
                    "decline_reason": memory._decline_reason,
                    "repo_root": str(identity_root) if identity_root is not None else None,
                    "process_repo_root": (
                        str(process_root) if process_root is not None else None
                    ),
                    "read_scope": list(read_scope),
                    "legacy_scope": memory._legacy_scope_state,
                    # The sessions whose rows of an `included_unverified` bucket
                    # `sync` projects; [] for any other bucket state.
                    "sessions_recorded_here": _unverified_sessions_here(memory),
                    "candidates": _project_candidates(memory, db_path),
                })
            except db_sqlite3.DatabaseError as exc:
                _exit_store_fault(
                    exc, Path(db_path) if db_path else resolve_db_path(),
                    "SYSTEM_ERROR",
                )
    if action == "rekey":
        _project_id_rekey(args, db_path)
    _missing_project_id_action()


def _origin_url_of(memory: "PACTMemory") -> str | None:
    """The first origin url of the identity root's repository config, or None
    (for `project-id show`'s ssh-alias note; never printed)."""
    root = memory._project_identity_root
    if root is None:
        return None
    common = memory._legacy_gate_roots(root)[1]
    if common is None:
        return None
    return origin_url_in_config(Path(common) / "config")


def _empty_from_bucket(from_id: str) -> str:
    """The one sentence for a `--from` that holds nothing, on a refusal, on
    stderr and in the success envelope's `warnings`."""
    return (
        f"no rows are filed under --from={from_id!r}; nothing to move (a typo, "
        "or already moved)."
    )


def _vectors_left_behind(pending: int, unread: bool, marker_fault: str = "") -> str:
    """The sentence for an applied move whose search vectors stayed under the
    old id. `unread` (the result's `vectors_unread`) means the vector table
    could not be opened, so `pending` counts the moved memories, an upper
    bound; otherwise it is the exact count of vectors whose move failed.
    `marker_fault`, when not empty, is why this session's catch-up marker
    could not be removed: the catch-up that moves the vectors then runs in
    the next session, and the sentence says so."""
    one = pending == 1
    subject = (
        f"{pending} moved {'memory' if one else 'memories'} kept "
        f"{'its' if one else 'their'} search vector under the old project id"
    )
    unfound = f"Semantic search will not find {'it' if one else 'them'} until"
    if marker_fault:
        mover = "the first memory command of the next session"
        stuck = (
            " No memory command in this session moves "
            f"{'it' if one else 'them'}: this session's catch-up marker could "
            f"not be removed ({marker_fault})."
        )
    else:
        mover, stuck = "", ""
    if unread:
        return (
            f"Up to {subject} because the vector table could not be opened in "
            f"this process. {unfound} {mover or 'the next memory command'} that "
            "can open the vector table, which moves the stored vectors without "
            f"re-embedding.{stuck}"
        )
    return (
        f"{subject} because {'its' if one else 'their'} move failed. {unfound} "
        f"{mover or 'a later memory command'} moves the stored "
        f"{'vector' if one else 'vectors'}, which needs no re-embedding.{stuck}"
    )


_REKEY_ZERO_COUNTERS = (
    "memories", "files_in_place", "files_conflicted", "links_repointed",
    "links_conflicted", "relations_repointed", "vectors_moved",
    "vectors_pending", "files_copied", "null_project_memories", "null_project_files",
)


class _RekeyCopyFailed(Exception):
    """The dry run's temporary copy could not be made or written (an unusable
    or full temporary folder). Its one argument is that folder, or None when
    Python found no usable one. Not a `sqlite3.DatabaseError`, so
    `_stable_read_only` does not repeat the read with locking, which would
    leave `-wal`/`-shm` beside a store the dry run never needed to lock."""


class _RekeyStoreMissing(Exception):
    """The dry run's copy failed and the store could no longer be found (moved
    or deleted while it ran). Its one argument is the store path. Not a
    `sqlite3.DatabaseError`, so it is not repeated."""


class _RekeyStoreFailed(Exception):
    """The dry run's copy failed because the STORE no longer reads whole
    (`_store_reads_whole`). Its one argument is the store path. Not a
    `sqlite3.DatabaseError`, so `_stable_read_only` does not repeat the read
    with locking beside a store that is failing."""


# SQLite's messages for a file it cannot write, grow or open (SQLITE_IOERR,
# SQLITE_FULL, SQLITE_CANTOPEN): faults of the copy's folder, never of a store
# that moved during the read. Matched on the message because pysqlite3's
# errors carry no `sqlite_errorcode`.
_COPY_FAULT_MESSAGES = (
    "disk I/O error", "database or disk is full", "unable to open database file",
)


def _rekey_on_copy(
    store, from_id: str, to_id: str, dry_run: bool, own_target: bool, memory_ids=None
) -> dict:
    """`rekey_project`'s counters, computed on a COPY of `store` in a private
    temporary folder, removed afterwards.

    A rolled-back SAVEPOINT on the store itself still commits an empty
    transaction, which rewrites the store's header and, on a WAL store,
    creates `-wal` and `-shm` for the length of the run. The copy is read
    through the read-only open (`_read_only_connection`), which on a settled
    store takes no lock and creates no sidecar, so the store file is not
    touched. Its caller wraps it in `_stable_read_only`, which repeats the
    read with locking when the store moved under it. The copy is a file,
    not an in-memory database, so a large store (vectors included) does not
    have to fit in memory.
    """
    from scripts.database import rekey_project
    from scripts.database import sqlite3 as db_sqlite3

    source = _read_only_connection(str(store))
    # The folder the copy went to, for the failure message. Before the
    # folder exists it is the one Python already chose (`tempfile.tempdir`),
    # or None when it found none: `gettempdir()` would raise again.
    folder = None
    try:
        # A private folder (mode 0700), so the copy and any journal beside it
        # go with it and no other user can read the store's rows.
        with tempfile.TemporaryDirectory(prefix="pact-rekey-dry-run-") as scratch:
            folder = str(Path(scratch).parent)
            copy = db_sqlite3.connect(str(Path(scratch) / "copy.db"))
            try:
                source.backup(copy)
                copy.row_factory = db_sqlite3.Row
                copy.execute("PRAGMA foreign_keys=ON")
                return rekey_project(
                    copy, from_id, to_id, dry_run=dry_run,
                    own_folder_name_target=own_target, memory_ids=memory_ids,
                )
            finally:
                copy.close()
    except OSError as exc:
        raise _RekeyCopyFailed(folder or tempfile.tempdir) from exc
    except db_sqlite3.DatabaseError as exc:
        # A failing disk under the STORE raises the same messages, so the
        # copy is blamed only when the store still reads whole.
        if str(exc).startswith(_COPY_FAULT_MESSAGES):
            whole = _store_reads_whole(store)
            if whole is True:
                raise _RekeyCopyFailed(folder or tempfile.tempdir) from exc
            if whole is False:
                raise _RekeyStoreFailed(str(store)) from exc
            if whole == _STORE_MISSING:
                raise _RekeyStoreMissing(str(store)) from exc
            # The store changed during the check: re-raise, and
            # `_stable_read_only` repeats the read with locking.
        raise
    finally:
        source.close()


_STORE_MISSING = "missing"


def _store_reads_whole(store):
    """Whether every page of `store` reads back through a fresh read-only
    open (`PRAGMA quick_check` answers `ok`): True or False. None when that
    open was immutable and the store changed while it was checked (its
    `_store_stamp` differs or a journal appeared): an immutable read beside a
    writer can read a torn page and answer "malformed", so such a check
    decides nothing; the read then repeats with locking, where the open is
    not immutable and its answer stands. `_STORE_MISSING` when the store
    cannot be stat'ed before or after the check (moved or deleted): that
    says nothing about its disk. None as well when the check itself could not
    run (the store is locked or busy, or cannot be opened): that is a fault
    of access, not of the pages, so it decides nothing either."""
    from scripts.database import sqlite3 as db_sqlite3

    before = _store_stamp(str(store))
    if before is None:
        return _STORE_MISSING
    immutable = not _LOCKED_READS_ONLY.get() and not before[3]
    try:
        probe = _read_only_connection(str(store))
        try:
            whole = probe.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            probe.close()
    except db_sqlite3.DatabaseError as exc:
        text = str(exc).lower()
        undecided = (
            "locked" in text or "busy" in text
            or "unable to open database file" in text
        )
        whole = None if undecided else False
    after = _store_stamp(str(store))
    if after is None:
        return _STORE_MISSING
    if immutable and after != before:
        return None
    return whole


def _no_files_table(exc: Exception) -> bool:
    """Whether a store's OperationalError is its missing `files` table, the
    one error a row count reads as zero rows; a disk I/O or lock error is
    not, and is raised."""
    return str(exc).startswith("no such table")


def _unverified_sessions_here(memory) -> list:
    """The sorted ids of the sessions recorded at this checkout that wrote the
    `included_unverified` legacy bucket (`PACTMemory._sessions_recorded_here`,
    as `sync` reads them), or [] when the bucket is in any other state."""
    state = memory._legacy_scope_state or {}
    if not state.get("included_unverified") or not state.get("candidate"):
        return []
    return sorted(_sessions_here_or_fail(memory, state["candidate"], "SYSTEM_ERROR"))


def _sessions_here_or_fail(memory, bucket: str, error: str) -> set:
    """`PACTMemory._sessions_recorded_here(bucket)`, or exit 3 under `error`
    when it answers None: the records could not be read, which is not "no
    sessions", so the command fails with that reason and reports no list."""
    here = memory._sessions_recorded_here(bucket)
    if here is None:
        _error(
            error,
            escape_for_envelope(
                f"the sessions recorded at this checkout that wrote the bucket {bucket!r} "
                "could not be read (the warning above names the cause), so which of its "
                "memories are this checkout's is not determined. Nothing was written."
            ),
            exit_code=3,
        )
    return here


def _bucket_file_rows(store: Path, bucket: str, table: str = "files") -> int:
    """How many rows of `table` (`files`, or `memories`) are filed under
    `bucket`, read without writing (`_stable_read_only`). 0 for a store with
    no such table yet; any other store error is raised."""
    from scripts.database import sqlite3 as db_sqlite3

    def count() -> int:
        conn = _read_only_connection(str(store))
        try:
            return conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE project_id = ?", (bucket,)
            ).fetchone()[0]
        except db_sqlite3.OperationalError as exc:
            if not _no_files_table(exc):
                raise
            return 0
        finally:
            conn.close()

    return _stable_read_only(str(store), count)


def _placed_split(memory, store: Path, bucket: str) -> dict:
    """`database.placed_memory_split` of `bucket` for this checkout's roots
    and the sessions the census counts as recorded here
    (`PACTMemory._sessions_recorded_here`, as `sync` reads them), read
    without writing; every memory is left (`left_files_elsewhere` or
    `left_no_files`) when the checkout has no identity root or the store is
    absent."""
    from scripts.database import placed_memory_split

    root = memory._project_identity_root
    roots, common = memory._legacy_gate_roots(root) if root is not None else ([], None)
    if not _store_present(store):
        return {"placed": [], "placed_by_session": 0, "left_no_files": 0, "left_files_elsewhere": 0}
    # A LEGACY BUCKET WHOSE CENSUS THE READ SKIPPED (its file rows decide it
    # foreign) is placed by file rows alone, as `project-id show` places it.
    state = memory._legacy_scope_state or {}
    skipped = state.get("candidate") == bucket and state.get("sessions") is None
    here = frozenset() if skipped else frozenset(_sessions_here_or_fail(memory, bucket, "REKEY_FAILED"))

    def split() -> dict:
        conn = _read_only_connection(str(store))
        try:
            return placed_memory_split(conn, bucket, roots, common, here)
        finally:
            conn.close()

    return _stable_read_only(str(store), split)


def _bucket_rows_under(store: Path, bucket: str, roots: list, common=None) -> int:
    """How many of `bucket`'s file rows lie in this checkout by the legacy
    gate's own row rule (`database.bucket_rows_here`), read without writing.
    0 for a store with no files table yet; any other store error is raised."""
    from scripts.database import bucket_rows_here
    from scripts.database import sqlite3 as db_sqlite3

    def count() -> int:
        conn = _read_only_connection(str(store))
        try:
            return bucket_rows_here(conn, bucket, roots, common)
        except db_sqlite3.OperationalError as exc:
            if not _no_files_table(exc):
                raise
            return 0
        finally:
            conn.close()

    return _stable_read_only(str(store), count)


def _bucket_rows(store: Path, bucket: str) -> int:
    """How many memories `bucket` holds, read without writing; 0 for an
    absent store or bucket (`read_project_bucket_census`)."""
    census = read_project_bucket_census(str(store))
    return census[bucket] if bucket in census else 0


def _own_folder_name_target(memory, from_id: str, to_id: str) -> bool:
    """Whether `to_id` is this session's OWN folder-name id and `from_id` its
    legacy candidate, the one folder-name target a rekey may take.

    A gated folder-name id whose pre-change name differs (a
    `--separate-git-dir` checkout without a portable origin) has no canonical
    id to move its old bucket into, so its own id is the target, provided it
    is a usable id (`_project_id_for_write` raises otherwise). Any other
    folder-name target is the misfile this command exists to prevent.
    """
    if (
        to_id != memory.project_id
        or is_canonical(to_id)
        or from_id != memory._legacy_project_basename
        or not memory._folder_name_gated()
    ):
        return False
    try:
        return memory._project_id_for_write() == to_id
    except (ProjectScopeDisagreementError, ValueError):
        return False


def _verdict_counts(memory, state: dict) -> dict:
    """The legacy verdict's counts as `_unproven_cause` takes them: the
    session and file-row counts of the read's record (`state`), plus the
    verdict's `no_repository` count (git names no repository for the
    session's folder), which the record does not carry."""
    verdict = getattr(memory, "_legacy_verdict", None)
    return {
        **(state.get("sessions") or {}),
        **(state.get("detail") or {}),
        "no_repository": (getattr(verdict, "counts", None) or {}).get("no_repository", 0),
    }


def _excluded_cause(state: dict, bucket: str) -> str:
    """Why the read excluded the legacy bucket, in the read warning's own
    words (`_unproven_cause`): another checkout's file rows, or sessions
    recorded only at another folder, whichever the verdict found."""
    return _unproven_cause(
        state.get("unproven_reason") or "foreign_rows",
        {**(state.get("sessions") or {}), **(state.get("detail") or {})},
        bucket,
    )


def _refuse_unresolved_rekey(memory, what: str) -> None:
    """Exit with `PROJECT_IDENTITY_UNRESOLVED` (exit 1) for a rekey that needs
    this checkout's id when none resolves. `what` names what cannot be done;
    its `{pin}` becomes the pin remedy, offered only where one can work: an
    override file the resolver named for this decline. Nothing was moved."""
    override_path = (memory._decline_reason or {}).get("override_path")
    pin = (
        f" or write an explicit canonical id to {str(override_path)!r}"
        if override_path
        else ""
    )
    _error(
        "PROJECT_IDENTITY_UNRESOLVED",
        escape_for_envelope(
            "no canonical project id resolves here, so " + what.format(pin=pin)
            + " Nothing was moved."
        ),
    )


def _check_rekey_arguments(args) -> None:
    """Refuse a `project-id rekey` whose arguments are wrong in themselves
    (exit 2), before any store is opened. Returns when they are usable, with
    a github.com `--to` folded in place. The checks that need the store
    (whether `--to` is this checkout's id, what `--from` holds) come later."""
    if getattr(args, "candidates", False):
        # PRESENCE, NOT TRUTH: `--from=` with an empty value is still an option.
        if (
            args.from_id is not None or args.to_id is not None
            or args.apply or args.dry_run
            or args.only_placed_here or args.into_another_repository
            or args.from_another_repository
        ):
            _error(
                "INVALID_INPUT",
                "--candidates lists the buckets and takes no other option; "
                "run it alone, then rekey one bucket with --from and --to.",
                exit_code=2,
            )
        return

    if args.dry_run and args.apply:
        _error(
            "INVALID_INPUT",
            "--dry-run and --apply are mutually exclusive; --dry-run is the "
            "default posture.",
            exit_code=2,
        )

    if not args.from_id:
        _error(
            "INVALID_INPUT",
            "rekey requires --from=BUCKET naming the bucket to move, or "
            "--candidates to list the buckets.",
            exit_code=2,
        )

    if args.to_id is not None and not args.to_id.strip():
        # `--to=` given empty (an unset shell variable) is not an omitted
        # `--to`: it never becomes the defaulted target.
        _error(
            "INVALID_INPUT",
            "--to is empty, so it names no bucket. Nothing was moved.",
            exit_code=2,
        )
    if args.only_placed_here and not args.to_id:
        _error(
            "INVALID_INPUT",
            "--only-placed-here needs --to naming this checkout's own id. "
            "Nothing was moved.",
            exit_code=2,
        )
    if args.to_id:
        # A github.com target is folded as a save or update payload's
        # project_id is, so a case or www spelling names the bucket this
        # repository's sessions read, and one no pin may hold is refused.
        try:
            args.to_id = folded_github_id(args.to_id, "--to")
        except ValueError as exc:
            _error("INVALID_INPUT", escape_for_envelope(f"{exc} Nothing was moved."), exit_code=2)


def _check_arguments(args) -> None:
    """Run the checks a command makes on its own arguments, without a store:
    each refuses with exit 2. `main` runs them before it refuses an absent
    `--db-path`, so a wrong argument is named whether or not the store is
    there. A command with no such check passes."""
    if args.command in ("save", "update"):
        _json_object_payload(args)
    elif args.command == "project-id":
        action = getattr(args, "project_id_action", None)
        if action == "rekey":
            _check_rekey_arguments(args)
        elif action != "show":
            _missing_project_id_action()


def _missing_project_id_action() -> NoReturn:
    _error(
        "MISSING_INPUT",
        "project-id requires an action: show or rekey",
        exit_code=2,
    )


def _project_id_rekey(args, db_path) -> NoReturn:
    """Move one ENTIRE project bucket to a canonical id, or report the plan.

    `--dry-run` is the default posture and is the same code path rolled back,
    so the reported counters are what an apply would produce. `--from ==
    --to` is a no-op success.

    A DEFAULTED `--to` is the detected canonical id, and it is accepted only
    for THIS checkout's own legacy candidate when it is verified (a file row
    places it here): a defaulted target applied to any other bucket, or to
    one read on session evidence alone, moves rows the session cannot show
    are its own. Every other move names its target.

    Exit codes: 0 for a clean plan or an applied move, 1 for a refusal (no
    canonical identity, a defaulted target the gate does not support, or a
    `--db-path` store that is not present), 2
    for BAD INPUT only, and 3 for an OPERATIONAL failure (a locked store, an
    integrity error, an I/O fault), with nothing moved.
    """
    from scripts.database import db_connection, rekey_project
    from scripts.database import sqlite3 as db_sqlite3

    _check_rekey_arguments(args)
    if getattr(args, "candidates", False):
        try:
            memory = PACTMemory(db_path=db_path)
            memory._read_project_scopes()
            _success({"candidates": _project_candidates(memory, db_path)})
        except db_sqlite3.DatabaseError as exc:
            _exit_store_fault(
                exc, Path(db_path) if db_path else resolve_db_path(),
                "SYSTEM_ERROR",
            )

    from_id = args.from_id
    store = Path(db_path) if db_path else resolve_db_path()
    memory = PACTMemory(db_path=db_path)
    if (
        args.to_id
        and args.to_id != from_id
        and not is_canonical(args.to_id)
        and not _own_folder_name_target(memory, from_id, args.to_id)
    ):
        # A SUPPLIED non-canonical target is caller input, refused on the
        # bad-input channel. Moving rows into a basename bucket is the
        # misfile this whole change exists to prevent. A target equal to
        # --from moves nothing, so it gets the no-op answer instead. The one
        # folder-name target allowed is this session's own
        # (`_own_folder_name_target`).
        _error(
            "INVALID_INPUT",
            escape_for_envelope(
                "--to is not a canonical id. The target must "
                "be host/owner/repo (see `project-id show`). Nothing was moved."
            ),
            exit_code=2,
        )

    target_defaulted = not args.to_id
    to_id = args.to_id or memory.project_id
    legacy_verdict = None
    # Every envelope that answers `--from` equal to `--to` carries
    # `noop: True`, whichever route answers it.
    noop = from_id == to_id
    # AN APPLIED MOVE IS A WRITE, refused on a CLAUDE_PROJECT_DIR/session-record
    # disagreement as `save` is: "this checkout's own id" would otherwise be
    # the environment's alone. A no-op writes nothing.
    if args.apply and not noop:
        from scripts.pact_session import (
            env_record_project_dir_disagreement,
            format_project_dir_disagreement,
        )

        disagreement = env_record_project_dir_disagreement()
        if disagreement is not None:
            _error(
                "SCOPE_DISAGREEMENT",
                escape_for_envelope(_scrub(format_project_dir_disagreement(*disagreement))),
            )
    try:
        # AN APPLIED MOVE READS THE SCOPE QUIETLY: the legacy notices advise
        # the very move this run performs, so printing them beside its result
        # contradicts it. A dry run keeps them only when --from is this
        # checkout's own legacy bucket (any case variant of its folder name);
        # for another bucket they are about a bucket the run does not touch.
        legacy_name = memory._legacy_project_basename
        own_from = bool(legacy_name) and from_id.casefold() == legacy_name.casefold()
        warned_before = set(_UNPROVEN_WARNED)
        quiet = args.apply or not own_from
        with legacy_notices_quiet() if quiet else rekey_preview(from_id, to_id):
            memory._read_project_scopes()
        # Whether THIS read disclosed --from's unattributed memories itself.
        read_disclosed = any(
            len(key) == 3 and key[1] == from_id
            and key[2] in ("unattributed", "verified_unattributed", "unproven_unattributed", "gated")
            for key in set(_UNPROVEN_WARNED) - warned_before
        )
    except db_sqlite3.DatabaseError as exc:
        _exit_store_fault(exc, store, "REKEY_FAILED")
    state = memory._legacy_scope_state or {}
    own_legacy = from_id == memory._legacy_project_basename
    if state.get("candidate") is not None and from_id == state["candidate"]:
        legacy_verdict = (
            "excluded" if state.get("excluded")
            else "verified" if state.get("verified")
            else "unproven" if state.get("unproven")
            else "unverified"
        )
    # THE EXPLICIT-TARGET GATE below refuses to move the legacy bucket into
    # this checkout's id without --from-another-repository in these cases, so
    # a defaulted-target refusal names the flag in exactly these.
    shared_legacy = (
        legacy_verdict == "unproven" and state.get("unproven_reason") in SHARED_BUCKET_REASONS
    )
    gated_legacy = legacy_verdict is not None and getattr(
        getattr(memory, "_legacy_verdict", None), "moves_gated", False
    )
    legacy_needs_flag = shared_legacy or legacy_verdict == "excluded" or gated_legacy
    if target_defaulted:
        if not to_id or not is_canonical(to_id):
            # No canonical identity resolves, so there is no defensible target:
            # a detected BASENAME is exactly the bucket the move must leave.
            _refuse_unresolved_rekey(
                memory,
                "the rekey target is unknown. Pass --to=host/owner/repo{pin}. A "
                "folder-name target is never defaulted: moving rows into a "
                "basename bucket is the misfile this command exists to "
                "prevent. The one folder-name target accepted is this "
                "session's own id, for its own legacy bucket, given "
                "explicitly with --to.",
            )
    # A DEFAULTED TARGET EQUAL TO --from MOVES NOTHING. It is the no-op the
    # docstring promises, not a defaulted move of a canonical bucket, so the
    # refusals below, which guard what a defaulted move would claim, do not
    # apply. The unresolved-identity refusal above still runs first.
    @contextmanager
    def reading_the_store():
        # A store fault in one of this command's own reads of the store is
        # this command's failure, named as every other store fault of a rekey
        # is. Each reader below calls its read by name inside this, so the
        # call stays one a reader of the code can follow.
        try:
            yield
        except db_sqlite3.DatabaseError as exc:
            _exit_store_fault(exc, store, "REKEY_FAILED")

    def file_rows(table: str = "files") -> int:
        with reading_the_store():
            return _bucket_file_rows(store, from_id, table)

    def placed_split_of_the_bucket() -> dict:
        with reading_the_store():
            return _placed_split(memory, store, from_id)

    def rows_of_the_bucket() -> int:
        with reading_the_store():
            return _bucket_rows(store, from_id)

    def rows_of_the_bucket_under(roots: list, common) -> int:
        with reading_the_store():
            return _bucket_rows_under(store, from_id, roots, common)

    if target_defaulted and not noop:
        if is_canonical(from_id):
            _error(
                "REKEY_REFUSED",
                escape_for_envelope(
                    f"--from={from_id!r} is a canonical bucket; a canonical "
                    "bucket moves only with an explicit --to. Nothing was moved."
                ),
            )
        # THIS CHECKOUT'S OWN pre-upgrade name with no rows left under it
        # (already moved) is a no-op, not a foreign bucket: re-running an
        # applied rekey must stay a clean success.
        # A BUCKET WITH NO MEMORY ROWS HAS NO LEGACY CANDIDATE (candidates
        # are counted from memories), so its own-name re-run is a no-op only
        # when nothing at all is filed under it. File rows left there were
        # never judged, so a defaulted --to may not move them.
        if (
            legacy_verdict is None
            and own_legacy
            and _store_present(store)
            and file_rows()
        ):
            _error(
                "REKEY_REFUSED",
                escape_for_envelope(
                    f"--from={from_id!r} holds file rows but no memories, so "
                    "nothing verified it as this checkout's; pass --to "
                    "explicitly after confirming the rows belong here. "
                    "Nothing was moved."
                ),
            )
        if legacy_verdict is None and not own_legacy and not (
            _store_present(store)
            and (
                file_rows("memories")
                or file_rows()
            )
        ):
            # THE BUCKET IS EMPTY, which is the first thing wrong with it: a
            # mistyped --from is told so, not sent to pass --to for rows that
            # do not exist.
            _error(
                "REKEY_REFUSED",
                escape_for_envelope(_empty_from_bucket(from_id) + " Nothing was moved."),
            )
        if legacy_verdict is None and not own_legacy:
            _error(
                "REKEY_REFUSED",
                escape_for_envelope(
                    f"--from={from_id!r} is not this checkout's legacy "
                    "candidate; pass --to explicitly after confirming the rows "
                    "belong here. Nothing was moved."
                ),
            )
        bucket_verdict = getattr(memory, "_legacy_verdict", None)
        if (
            legacy_verdict is not None
            and bucket_verdict is not None
            and not bucket_verdict.rekey_default
            # A VERIFIED BUCKET WHOSE MOVES ARE GATED is placed here; what it
            # lacks is approval, which the refusal below names.
            and not (bucket_verdict.moves_gated and bucket_verdict.state == "verified")
        ):
            # THE VERDICT REFUSES A DEFAULTED TARGET (`rekey_default`), as it
            # refuses the read. The cause and the counts are the verdict's own
            # (`_unproven_cause`), so this text and the read warning cannot
            # disagree.
            sessions = state.get("sessions")
            cause = (
                _unproven_cause(
                    state["unproven_reason"],
                    _verdict_counts(memory, state),
                    from_id,
                )
                if state.get("unproven_reason")
                else None
            )
            # A FOLDER GIT NAMES NO REPOSITORY FOR has no `description` file to
            # date a session by, and the census says so in its own words.
            no_repository = _verdict_counts(memory, state)["no_repository"]
            census = (
                f" Of its memories, {sessions['here']} came from sessions "
                f"recorded here, {sessions['subfolder']} from sessions "
                f"launched in a subfolder of this {'folder' if no_repository else 'repository'}, "
                f"{sessions['description_newer']} from sessions "
                + (
                    "recorded in this folder that cannot be dated (git names "
                    "no repository for it), "
                    if no_repository
                    else "that started before its `description` file last changed, "
                )
                + f"{sessions['undated']} from sessions recorded here with no "
                "confirmed start, "
                f"{sessions['elsewhere']} from sessions recorded at another "
                "existing folder, "
                + (
                    f"{sessions['past_ledger_tail']} from sessions found in no "
                    "record while a prune ledger is longer than the part read or "
                    "has lost lines (they may have been recorded at another "
                    "folder), "
                    if sessions["past_ledger_tail"]
                    else ""
                )
                + f"and {sessions['unattributed']} from no recorded session."
                if sessions is not None
                else ""
            )
            next_step = (
                " Pass --to explicitly with --from-another-repository after "
                "confirming the rows belong here. Nothing was moved."
                if legacy_needs_flag
                else " Pass --to explicitly after confirming the rows belong "
                "here. Nothing was moved."
            )
            if cause is None:
                # READ HERE, BUT NOT PLACED WHOLE: admitted on session evidence
                # alone (`included_unverified`; only a `verified` bucket takes
                # a defaulted target). A move carries every row, so the user
                # names the target.
                _error(
                    "REKEY_REFUSED",
                    escape_for_envelope(
                        f"--from={from_id!r} is read here on session evidence "
                        "alone: no file row places it here, so a defaulted --to "
                        f"cannot claim the whole bucket.{census}{next_step}"
                    ),
                )
            reading = (
                "is unproven" if legacy_verdict == "unproven" else "was excluded"
            )
            _error(
                "REKEY_REFUSED",
                escape_for_envelope(
                    f"--from={from_id!r} {reading}: {cause}, so it is not "
                    f"read here and a defaulted --to cannot claim it.{census}{next_step}"
                ),
            )

    own_id = memory.project_id
    placed_split = None
    if args.only_placed_here:
        if own_id is None:
            # NO ID RESOLVES, so there is no "own id" to compare --to with.
            _refuse_unresolved_rekey(
                memory,
                "--only-placed-here moves memories into this checkout's own id, "
                "which is unknown. Fix the identity (`project-id show` names the "
                "remedy){pin}.",
            )
        if to_id != own_id:
            _error(
                "REKEY_REFUSED",
                escape_for_envelope(
                    f"--only-placed-here moves memories into this checkout's own "
                    f"id only, and --to is not it ({own_id!r}). Nothing "
                    "was moved."
                ),
                exit_code=1,
            )
        placed_split = placed_split_of_the_bucket()
    foreign_source = None
    maybe_foreign = False
    canonical_foreign = False
    undetected_earlier = ""
    try:
        # An older spelling of this checkout's own id (`github.com/Acme/Widget`,
        # `github.com:443/...`) folds to it, so it is this checkout's bucket.
        # The fold decides ownership only: the move reads the stored spelling.
        from_as_id = folded_github_id(from_id, "--from")
    except ValueError:
        from_as_id = from_id
    if (
        to_id == own_id
        and not noop
        and not args.from_another_repository
        and from_as_id != own_id
    ):
        candidate = state.get("candidate")
        if shared_legacy:
            foreign_source = (
                "holds rows placed in another checkout too ("
                + _unproven_cause(
                    state["unproven_reason"],
                    _verdict_counts(memory, state),
                    from_id,
                )
                + "), and a rekey moves the whole bucket, that checkout's rows "
                "with it"
            )
        elif legacy_verdict == "excluded":
            foreign_source = (
                "was excluded for this checkout (" + _excluded_cause(state, from_id) + ")"
            )
        elif gated_legacy:
            # NOTHING PROVES THESE ROWS FOREIGN, nothing proves them this
            # checkout's: the move waits for the user's approval.
            maybe_foreign = True
            foreign_source = (
                "may hold rows written at another folder ("
                f"{(state.get('sessions') or {}).get('past_ledger_tail', 0)} of "
                "its memories came from sessions found in no session record "
                "while a prune ledger is longer than the part read or has lost "
                "lines; this gate applies to every project with sessions "
                "recorded in this Claude config folder and stays once a prune "
                "ledger has lost lines), and a rekey moves "
                "the whole bucket, those rows with it"
            )
        elif from_id in (state.get("case_variant") or []) and (
            dict(zip(state.get("case_variant") or [], state.get("case_variant_rekey") or []))
            .get(from_id, "") is None
        ):
            # A GATED CASE VARIANT (`project-id show` offers it no command):
            # the same cut-ledger gate as a legacy bucket's.
            maybe_foreign = True
            foreign_source = (
                "differs only by case from this checkout's folder name and may "
                "hold rows written at another folder (some of its memories came "
                "from sessions found in no session record while a prune ledger "
                "is longer than the part read or has lost lines; this gate "
                "applies to every project with sessions recorded in this Claude "
                "config folder and stays once a prune ledger has lost lines), "
                "and a rekey moves the whole "
                "bucket, those rows with it"
            )
        elif (
            candidate is not None
            and state.get("excluded")
            and from_id.casefold() == candidate.casefold()
        ):
            foreign_source = (
                f"differs only by case from the legacy bucket {candidate!r}, "
                "which was excluded for this checkout ("
                + _excluded_cause(state, candidate) + ")"
            )
        elif from_id in (state.get("ambiguous") or []):
            foreign_source = (
                "is one of several buckets that match this checkout's folder "
                "name only by case, so no read here can tell which, if any, "
                "is this checkout's"
            )
        elif from_id == state.get("suppressed_candidate"):
            foreign_source = (
                "is this submodule's pre-upgrade bucket, whose name its "
                "superproject chooses, so it is not read here"
            )
        elif not is_canonical(from_id) and rows_of_the_bucket() and project_candidate_rows(
            {from_id: 1},
            current_id=memory._project_scope(),
            legacy_state=state,
            earlier=getattr(memory, "_earlier_canonical", None),
            declined_legacy=getattr(memory, "_declined_legacy", None),
        )[0]["relation"] == "other":
            # `project-id show`'s own decision (`project_candidate_rows`): a
            # folder-name bucket that is not this checkout's legacy bucket, a
            # case variant of it or an earlier id of this repository.
            foreign_source = (
                "is not this checkout's legacy bucket, a case variant of it or "
                "an earlier id of this repository: nothing places it here "
                "(`project-id show` lists it as `other`, with no move)"
            )
            undetected_earlier = (
                " It is also how to move this repository's own bucket under a "
                "folder name it no longer has, such as a renamed folder's."
            )
        elif is_canonical(from_id) and from_id in (
            getattr(memory, "_earlier_canonical", None) or {}
        ) and memory._earlier_canonical[from_id] is None:
            # A POSSIBLE EARLIER ID OFFERED WITH NO COMMAND: only sessions place
            # it, or some of its file rows lie in a submodule. Nothing shows
            # every row is this repository's, so it moves only with the flag.
            canonical_foreign = True
            maybe_foreign = True
            # THE READ'S OWN CAUSES (`_earlier_no_command_cause`) name what
            # kind of bucket it is and why it has no command.
            causes = (getattr(memory, "_earlier_no_command_cause", None) or {}).get(from_id, ())
            reasons = [
                text for cause, text in (
                    ("sessions_alone", "only sessions recorded here place it"),
                    ("submodule", "some of its file rows lie in a submodule of this checkout"),
                    (
                        "ledger_cut",
                        "some of its memories came from sessions found in no "
                        "session record while a prune ledger is longer than the "
                        "part read or has lost lines, so they may have been "
                        "written at another folder; this gate applies to every "
                        "project with sessions recorded in this Claude config "
                        "folder and stays once a prune ledger has lost lines",
                    ),
                ) if cause in causes
            ] or [
                "only sessions recorded here place it, or some of its file "
                "rows lie in a submodule of this checkout"
            ]
            foreign_source = (
                (
                    "is the id this checkout's own origin names, which the pin "
                    "overrides"
                    if "pinned_origin" in causes
                    else "may be an earlier id of this repository"
                )
                + ", but nothing shows all its rows are this repository's ("
                + "; and ".join(reasons)
                + "), and `project-id show` offers it no move"
            )
        elif is_canonical(from_id) and from_id not in (
            getattr(memory, "_earlier_canonical", None) or {}
        ):
            canonical_foreign = True
            roots, common = (
                memory._legacy_gate_roots(memory._project_identity_root)
                if memory._project_identity_root is not None and _store_present(store)
                else ([], None)
            )
            rows_here = rows_of_the_bucket_under(roots, common) if roots else 0
            foreign_source = (
                "is a canonical id that is neither this checkout's nor a "
                "detected earlier id of it "
                + (
                    "(its 1 file row here comes only from memories saved before "
                    "this clone and does not show the rows are this repository's)"
                    if rows_here == 1
                    else f"(its {rows_here} file rows here come only from memories "
                    "saved before this clone and do not show the rows are this "
                    "repository's)"
                    if rows_here
                    else "(no file row here places it)"
                )
            )
            undetected_earlier = (
                " It is also how to move an earlier id of this repository that "
                "could not be detected, such as the bucket of a renamed "
                + (
                    "repository cloned again, whose rows here predate this clone."
                    if rows_here
                    else "repository that has no file row here."
                )
            )
    if foreign_source is not None and args.only_placed_here and not canonical_foreign:
        # A LEGACY FOLDER-NAME BUCKET'S PLACED MEMORIES ARE THIS CHECKOUT'S by
        # the gate's own rule, so the partial move needs no flag. Another
        # repository's canonical bucket still does: its id names that owner.
        foreign_source = None
    if foreign_source is not None:
        # A MOVE INTO THIS CHECKOUT'S ID OF A BUCKET THE READ RULES SAY IS NOT
        # ITS OWN merges another repository's rows into this one and cannot be
        # undone, so the dry run refuses too rather than report a clean plan.
        # OFFERED ONLY WHEN IT MOVES SOMETHING, as the shared-bucket warning
        # offers it: a bucket with no memory placed here has the whole move
        # above as its only route.
        if not args.only_placed_here and not placed_split_of_the_bucket()["placed"]:
            partial = (
                " --only-placed-here would move nothing: no memory of the "
                "bucket is placed in this checkout (every file row in it, or "
                "written by a session recorded here with no file row elsewhere)."
            )
        elif canonical_foreign:
            partial = (
                f" To move only {PLACED_MEMORIES}, pass --only-placed-here together with "
                "--from-another-repository, only with that approval."
            )
        else:
            # THE PRINTED COMMAND IS A DRY RUN, as every printed rekey command
            # is, even when this run carried --apply.
            partial = (
                f" To move only {PLACED_MEMORIES}, preview it with "
                + render_rekey_command(from_id, to_id, db_path=db_path, only_placed=True)
                + " and add --apply only with the user's approval."
            )
        if args.only_placed_here:
            partial = (
                " With --only-placed-here, add --from-another-repository, only "
                "with that approval: only the memories placed here then move."
            )
        _error(
            "REKEY_REFUSED",
            escape_for_envelope(
                f"--from={from_id!r} {foreign_source}, so moving it into this "
                f"checkout's id ({own_id!r}) {'may' if maybe_foreign else 'would'} "
                "merge another repository's rows here, and a rekey cannot be "
                "undone. Pass "
                "--from-another-repository only with the user's explicit "
                "approval that these rows belong to this repository."
                f"{undetected_earlier}{partial} Nothing was moved."
            ),
        )
    if (
        args.apply
        and not noop
        and is_canonical(to_id)
        and own_id is None
    ):
        # NO ID RESOLVES: whether --to is this checkout's id cannot be judged.
        _refuse_unresolved_rekey(
            memory,
            "--apply cannot tell whether --to is this checkout's id. Fix the "
            "identity (`project-id show` names the remedy){pin}.",
        )
    if (
        args.apply
        and not noop
        and is_canonical(to_id)
        and to_id != own_id
        and not args.into_another_repository
    ):
        # AN APPLIED MOVE INTO ANOTHER REPOSITORY'S ID IS REFUSED: it files
        # this bucket's rows under that repository and cannot be undone. A
        # rename is a move into this checkout's own id (run it where the
        # origin or pin already names the new id); a dry run still plans.
        _error(
            "REKEY_REFUSED",
            escape_for_envelope(
                f"--to is not this checkout's id ({own_id!r}), so "
                "--apply would file these rows under another repository, and "
                "a rekey cannot be undone. To rename this repository's bucket, "
                "run from a checkout whose origin or pin names the new id. "
                "Pass --into-another-repository only with the user's explicit "
                "approval. Nothing was moved."
            ),
            exit_code=1,
        )

    if not _store_present(store):
        # NOTHING TO MOVE AND NOTHING TO CREATE: a plan against a store that
        # does not exist must not bring one into existence. ANSWERED ONLY
        # AFTER THE TARGET GATES ABOVE, so an absent store refuses every
        # input a present store refuses instead of reporting success.
        _best_effort_report(
            print,
            escape_for_envelope(f"warning: {_empty_from_bucket(from_id)}"),
            file=_envelope_stream(),
        )
        _success({
            "from": from_id,
            "to": to_id,
            "dry_run": not args.apply or noop,
            "store_absent": True,
            "from_bucket_empty": True,
            "warnings": [escape_for_envelope(_empty_from_bucket(from_id))],
            "schema_absent": True,
            **({"noop": True} if noop else {}),
            "target_defaulted": target_defaulted,
            "legacy_verdict": None,
            **{key: 0 for key in _REKEY_ZERO_COUNTERS},
            "vectors_unread": False,
        })

    # ON A PRESENT STORE `--from` EQUAL TO `--to` IS ANSWERED BY THE LIBRARY
    # TOO, so the no-op envelope carries every counter a plan carries.
    # A DRY RUN AND A NO-OP NEVER OPEN THE STORE FOR WRITING: they run on a
    # temporary file copy read through the read-only open (`_rekey_on_copy`).
    # Only an apply writes, and only an apply may convert a DELETE-mode store
    # to WAL.
    # A non-canonical target reaching here is an explicit --to that passed
    # `_own_folder_name_target` above; a defaulted one is refused.
    own_target = not is_canonical(to_id)
    subset = placed_split["placed"] if placed_split is not None else None
    try:
        if args.apply and not noop:
            with db_connection() as conn:
                counters = rekey_project(
                    conn, from_id, to_id, dry_run=False,
                    own_folder_name_target=own_target, memory_ids=subset,
                )
        else:
            counters = _stable_read_only(
                str(store),
                # A NO-OP --apply writes nothing, so it reports a dry run.
                lambda: _rekey_on_copy(
                    store, from_id, to_id, not args.apply or noop, own_target, subset
                ),
            )
    except ValueError as exc:
        # The module's bad-input channel: an id that cannot be bound is
        # caller input, not a system fault. Rendered inert because it is
        # echoed back on a surface the caller parses and prints.
        _error(
            "INVALID_INPUT",
            escape_for_envelope(str(exc)),
            exit_code=2,
        )
    except _RekeyCopyFailed as exc:
        folder = exc.args[0] if exc.args else None
        _error(
            "REKEY_FAILED",
            escape_for_envelope(_scrub(
                "the dry run could not write its temporary copy of the store "
                + (f"in {folder}" if folder else "because no usable temporary folder was found")
                + f" (set TMPDIR to a writable folder with room for it): {exc.__cause__}"
            )),
            exit_code=3,
        )
    except _RekeyStoreMissing as exc:
        _error(
            "REKEY_FAILED",
            escape_for_envelope(_scrub(
                f"the store {exc.args[0]} could not be found while the dry run "
                f"copied it (it was moved or deleted); nothing was changed: "
                f"{exc.__cause__}"
            )),
            exit_code=3,
        )
    except _RekeyStoreFailed as exc:
        _error(
            "REKEY_FAILED",
            escape_for_envelope(_scrub(
                f"the store {exc.args[0]} failed an integrity check while the "
                f"dry run copied it, so its disk may be failing: {exc.__cause__}"
            )),
            exit_code=3,
        )
    except db_sqlite3.DatabaseError as exc:
        # OPERATIONAL FAILURE, NOT BAD INPUT: a locked store, an integrity
        # error or an I/O fault says nothing about the caller's arguments.
        _exit_store_fault(exc, store, "REKEY_FAILED")
    if args.apply:
        # The move changed the bucket set this process cached.
        _invalidate_legacy_scope_cache()
    # A PARTIAL MOVE (--only-placed-here) MOVES ONLY MEMORIES PLACED HERE, by
    # their file rows or their recorded session, so the bucket-wide count of
    # memories no session wrote says nothing about what it moved: no note.
    # A session a cut prune ledger may have dropped is found in no record
    # either; it is counted apart, because its cause is the cut ledger.
    noted = legacy_verdict is not None and not noop and placed_split is None
    unattributed = (state.get("sessions") or {}).get("unattributed", 0) if noted else 0
    past_tail = (state.get("sessions") or {}).get("past_ledger_tail", 0) if noted else 0
    unattributed_note = None
    if (unattributed or past_tail) and not counters.get("from_bucket_empty"):
        # A MOVE OF ROWS NO RECORDED SESSION WROTE IS IN `warnings` ON EVERY
        # RUN, a plan included, and SAID EXACTLY ONCE on stderr: the read's
        # disclosure is quiet during --apply, so the rekey prints it then; a
        # dry run prints it only when its read did not.
        of_bucket = f"of the memories in {shlex.quote('--from=' + from_id)} "
        unattributed_note = (
            (
                f"{unattributed} {of_bucket}"
                + "came from no recorded session"
                # Only an unproven bucket's rows lack every sign of this owner.
                + (
                    ", so a different checkout with the same folder name may "
                    "have written them"
                    if legacy_verdict == "unproven"
                    else ""
                )
                if unattributed
                else ""
            )
            + ("; " if unattributed and past_tail else "")
            + (
                f"{past_tail} {'' if unattributed else of_bucket}came from "
                "sessions found in no session record while a prune ledger is "
                "longer than the part read or has lost lines, so they may have "
                "been recorded at another folder"
                if past_tail
                else ""
            )
            + "; this rekey "
            + ("moved" if args.apply else "would move")
            + " them with the bucket."
        )
        if not read_disclosed:
            _best_effort_report(
                print,
                escape_for_envelope(f"note: {unattributed_note}"),
                file=_envelope_stream(),
            )
    # EACH WARNING IS SAID TWICE, on stderr and in the envelope's `warnings`,
    # because a caller that parses stdout never sees stderr.
    warnings = []
    if counters.get("from_bucket_empty"):
        warnings.append(_empty_from_bucket(from_id))
    if args.apply and counters.get("vectors_pending", 0) > 0:
        # THE WARNING BELOW PROMISES THE NEXT MEMORY COMMAND MOVES THE
        # VECTORS. That move runs in the once-per-session catch-up, so the
        # session's spent marker is cleared here for the next command to run
        # it again.
        # THE ROWS HAVE COMMITTED, so a marker that cannot be removed does
        # not fail the rekey (an exit 3 would invite a second run of a move
        # that is done): the warning then names the next session instead.
        from scripts.memory_init import clear_embedding_marker

        marker_fault = ""
        try:
            clear_embedding_marker()
        except OSError as exc:
            marker_fault = f"{type(exc).__name__}: {exc.strerror or exc}"
        warnings.append(
            _vectors_left_behind(
                counters["vectors_pending"], bool(counters.get("vectors_unread")),
                marker_fault,
            )
        )
    for warning in warnings:
        _best_effort_report(
            print,
            escape_for_envelope(f"warning: {warning}"),
            file=_envelope_stream(),
        )
    if unattributed_note is not None:
        warnings.append(unattributed_note)  # stderr has it already, once
    if placed_split is not None:
        _best_effort_report(
            print,
            f"note: --only-placed-here moves only {PLACED_MEMORIES}, with their "
            "vectors; memories keep their "
            "ids, so no link to a memory is lost, and a file row a staying "
            "memory also links is copied to the target and kept for it.",
            file=_envelope_stream(),
        )
    _success({
        **counters,
        **({"warnings": [escape_for_envelope(w) for w in warnings]} if warnings else {}),
        **({"noop": True} if noop else {}),
        "target_defaulted": target_defaulted,
        "legacy_verdict": legacy_verdict,
        **(
            {
                "only_placed_here": True,
                "placed_by_session": placed_split["placed_by_session"],
                "left_no_files": placed_split["left_no_files"],
                "left_files_elsewhere": placed_split["left_files_elsewhere"],
            }
            if placed_split is not None
            else {}
        ),
    })


def cmd_delete(args, db_path=None):
    """Handle the 'delete' subcommand.

    Accepts a full 32-char memory ID or a unique prefix. Ambiguous prefix
    refuses the delete and surfaces an AMBIGUOUS_PREFIX envelope.
    """
    memory = PACTMemory(db_path=db_path)
    try:
        resolved_id = memory.delete(args.memory_id)
    except ProjectScopeDisagreementError as exc:
        # Same deliberate refusal shape as cmd_save: both values + remedy.
        _scope_refusal(exc)
    except PrefixTooShortError as exc:
        _error("PREFIX_TOO_SHORT", str(exc), minimum=exc.minimum)
    except AmbiguousPrefixError as exc:
        # Scrub user HOME from each match's `context` snippet so a memory
        # whose context recorded an absolute path doesn't leak it via the
        # disambiguation envelope. Per-site scrub keeps the redaction
        # obvious; do not centralize into `_error`. THEN RENDER IT INERT:
        # `_scrub` only redacts HOME and does not escape, so a control or
        # bidi character would otherwise reach the terminal of a reader
        # that parses the envelope and prints it. `matches[].id` is already
        # the display form and `matches[].raw_id` is the replay-only raw
        # value; see AmbiguousPrefixError for that contract.
        scrubbed_matches = [
            {**m, "context": escape_for_envelope(_scrub(m["context"]))}
            for m in exc.matches
        ]
        _error(
            "AMBIGUOUS_PREFIX",
            str(exc),
            # Echoed caller input, escaped for the same reason as the message:
            # a parsed envelope is printed by its reader. `exc.prefix` stays
            # raw on the exception for programmatic callers; this field and
            # the message are the rendering boundary.
            prefix=escape_for_envelope(exc.prefix),
            matches=scrubbed_matches,
            matches_capped=exc.matches_capped,
            total_matches=exc.total_matches,
        )
    if resolved_id is None:
        # The id is CALLER INPUT and this is the one place it is echoed back.
        # Escape it before it reaches a rendered envelope: a control or bidi
        # character would otherwise reach the reader's terminal verbatim.
        _error("NOT_FOUND", f"Memory '{escape_for_envelope(args.memory_id)}' not found")
    _success({"deleted": True, "memory_id": resolved_id})


def _positive_int(value):
    """Argparse type for positive integers. Rejects zero and negative values."""
    try:
        ivalue = int(value)
    except ValueError:
        # `!r` renders a control or bidi character as an escape, so an
        # untrusted value forwarded as --limit cannot steer the terminal
        # through argparse's stderr `error:` line.
        raise argparse.ArgumentTypeError(f"invalid int value: {value!r}")
    if ivalue < 1:
        raise argparse.ArgumentTypeError(f"--limit must be a positive integer, got {ivalue}")
    return ivalue


def _cli_examples(*lines: str) -> str:
    return "Examples:\n" + "\n".join(f"  {line}" for line in lines)


class _TeachParser(argparse.ArgumentParser):
    """Usage errors stay argparse exit 2 and append one pasteable example.

    NO ABBREVIATED FLAG: a prefix of a flag (`--app` for `--apply`) is a
    usage error on this parser and on every subparser made from it, so an
    approval flag is given only when it is written out."""

    _teach_example = ""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message):
        self.print_usage(sys.stderr)
        extra = (
            f"\n\nExamples:\n  {self._teach_example}\n"
            if self._teach_example
            else "\n"
        )
        self.exit(2, f"{self.prog}: error: {message}{extra}")


def build_parser():
    """Build the argparse parser with all subcommands."""
    # Shared parent parser for the hidden --db-path flag.
    # Using a parent parser lets --db-path appear after any subcommand.
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--db-path",
        help=argparse.SUPPRESS,  # Hidden flag for testing
    )
    # A nested action's own --db-path: with no default it leaves the value
    # parsed before the action (`project-id --db-path X show`) in place.
    action_parent = argparse.ArgumentParser(add_help=False)
    action_parent.add_argument(
        "--db-path", default=argparse.SUPPRESS, help=argparse.SUPPRESS
    )

    prog = sys.argv[0]
    fmt = argparse.RawDescriptionHelpFormatter
    # Interpreter-prefixed so a pasted example executes verbatim: the script
    # has no shebang or exec bit, so the bare path is not shell-executable.
    examples = {
        "save": f'python3 "{prog}" save --stdin',
        "search": f'python3 "{prog}" search "query"',
        "list": f'python3 "{prog}" list',
        "get": f"python3 \"{prog}\" get '<memory-id>'",
        "status": f'python3 "{prog}" status',
        "setup": f'python3 "{prog}" setup',
        "update": f"python3 \"{prog}\" update '<memory-id>' --stdin",
        "delete": f"python3 \"{prog}\" delete '<memory-id>'",
        "sync": f'python3 "{prog}" sync',
        "project-file": f'python3 "{prog}" project-file',
        "project-id": f'python3 "{prog}" project-id show',
        # THE SHARED HELPER RENDERS IT, with the script path quoted as the
        # other examples quote it (`example_prog`). Every placeholder is
        # shell-quoted, here and above: an unquoted `<id>` is a redirection.
        # A dry run is the default, so it names no --dry-run.
        "project-id-rekey": render_rekey_command(
            "<id>", "<canonical>", prog=prog, example_prog=True
        ),
    }

    parser = _TeachParser(
        prog=prog,
        description="PACT Memory CLI — persistent memory for PACT agents",
        formatter_class=fmt,
        epilog=_cli_examples(*examples.values()),
    )
    parser._teach_example = examples["save"]

    subparsers = parser.add_subparsers(dest="command", parser_class=_TeachParser)

    # save
    save_parser = subparsers.add_parser(
        "save",
        help="Save a memory object",
        parents=[parent],
        formatter_class=fmt,
        epilog=_cli_examples(examples["save"]),
    )
    save_parser._teach_example = examples["save"]
    save_parser.add_argument("json_data", nargs="?", help="JSON memory object")
    save_parser.add_argument(
        "--stdin", action="store_true", help="Read JSON from stdin"
    )
    save_parser.add_argument(
        "--no-sync",
        action="store_true",
        help=(
            "Do not project this memory into CLAUDE.md's Working Memory. "
            "Use when the projection would undo the caller's purpose, e.g. "
            "archiving a pin that is about to be removed from CLAUDE.md."
        ),
    )
    save_parser.add_argument(
        "--claude-md-root",
        default=None,
        help=(
            "Declare the directory the CLAUDE.md write must stay inside. The "
            "write is refused if it would land outside. This does NOT choose "
            "which CLAUDE.md is written -- resolution is unchanged -- it "
            "bounds where the result may be."
        ),
    )

    # search
    search_parser = subparsers.add_parser(
        "search",
        help="Search memories",
        parents=[parent],
        formatter_class=fmt,
        epilog=_cli_examples(examples["search"]),
    )
    search_parser._teach_example = examples["search"]
    search_parser.add_argument("query", help="Search query text")
    search_parser.add_argument(
        "--limit", type=_positive_int, default=20, help="Max results (default: 20)"
    )
    # PLUMBED EVEN THOUGH THE SEARCH PATH CANNOT SYNC TODAY. `cmd_search`
    # passes `sync_to_claude=False`, so this is inert right now -- which is
    # exactly why it is here. That suppression is an observation about one call
    # site, not a property of the command; the day it changes, the anchor is
    # already available rather than needing to be discovered as missing.
    search_parser.add_argument(
        "--claude-md-root",
        default=None,
        help=(
            "Declare the directory a Retrieved Context write must stay inside. "
            "Inert while the search path suppresses its sync."
        ),
    )
    search_parser.add_argument(
        "--current-file", help="Current file path for graph-enhanced relevance boosting"
    )

    # list
    list_parser = subparsers.add_parser(
        "list",
        help="List recent memories",
        parents=[parent],
        formatter_class=fmt,
        epilog=_cli_examples(examples["list"]),
    )
    list_parser._teach_example = examples["list"]
    list_parser.add_argument(
        "--limit", type=_positive_int, default=20, help="Max results (default: 20)"
    )

    # get
    get_parser = subparsers.add_parser(
        "get",
        help="Get a memory by full ID or unique prefix (>= 7 chars)",
        description=(
            "Retrieve a memory by its full 32-char ID or a unique prefix of "
            "at least 7 characters. A unique prefix returns the matching "
            "memory; an ambiguous prefix returns an AMBIGUOUS_PREFIX error "
            "with a capped list of matching IDs (matches_capped/"
            "total_matches fields indicate when the cap was applied); "
            "a prefix shorter "
            "than 7 characters returns a PREFIX_TOO_SHORT error; no match "
            "returns NOT_FOUND. Prefix is case-insensitive."
        ),
        parents=[parent],
        formatter_class=fmt,
        epilog=_cli_examples(examples["get"]),
    )
    get_parser._teach_example = examples["get"]
    get_parser.add_argument(
        "memory_id",
        help="Full 32-char memory ID, or a unique prefix of >= 7 characters",
    )

    # status
    status_parser = subparsers.add_parser(
        "status",
        help="Show memory system status",
        parents=[parent],
        formatter_class=fmt,
        epilog=_cli_examples(examples["status"]),
    )
    status_parser._teach_example = examples["status"]

    # setup
    setup_parser = subparsers.add_parser(
        "setup",
        help="Initialize the memory system",
        parents=[parent],
        formatter_class=fmt,
        epilog=_cli_examples(examples["setup"]),
    )
    setup_parser._teach_example = examples["setup"]

    # update
    update_parser = subparsers.add_parser(
        "update",
        help="Update a memory by full ID or unique prefix (>= 7 chars)",
        description=(
            "Update an existing memory by its full 32-char ID or a unique "
            "prefix of at least 7 characters. An ambiguous prefix is refused "
            "(AMBIGUOUS_PREFIX error with a capped match list); a prefix "
            "shorter than 7 characters returns PREFIX_TOO_SHORT; no match "
            "returns NOT_FOUND. Prefix is case-insensitive."
        ),
        parents=[parent],
        formatter_class=fmt,
        epilog=_cli_examples(examples["update"]),
    )
    update_parser._teach_example = examples["update"]
    update_parser.add_argument(
        "memory_id",
        help="Full 32-char memory ID, or a unique prefix of >= 7 characters",
    )
    update_parser.add_argument("json_data", nargs="?", help="JSON with fields to update")
    update_parser.add_argument(
        "--stdin", action="store_true", help="Read JSON from stdin"
    )
    update_parser.add_argument(
        "--replace",
        action="store_true",
        help=(
            "Replace list-valued fields wholesale instead of merging "
            "additively (default: additive merge with content-hash dedup). "
            "Use when you intentionally want to remove items from a list."
        ),
    )

    # delete
    delete_parser = subparsers.add_parser(
        "delete",
        help="Delete a memory by full ID or unique prefix (>= 7 chars)",
        description=(
            "Delete a memory by its full 32-char ID or a unique prefix of "
            "at least 7 characters. An ambiguous prefix is refused "
            "(AMBIGUOUS_PREFIX error with a capped match list); a prefix "
            "shorter than 7 characters returns PREFIX_TOO_SHORT; no match "
            "returns NOT_FOUND. Prefix is case-insensitive."
        ),
        parents=[parent],
        formatter_class=fmt,
        epilog=_cli_examples(examples["delete"]),
    )
    delete_parser._teach_example = examples["delete"]
    delete_parser.add_argument(
        "memory_id",
        help="Full 32-char memory ID, or a unique prefix of >= 7 characters",
    )

    # sync
    sync_parser = subparsers.add_parser(
        "sync",
        help="Rebuild CLAUDE.md's Working Memory from this project's newest memories",
        description=(
            "Replace the Working Memory section of CLAUDE.md with this "
            "project's newest memories, each under its own date. Stateless: "
            "the section is a view of the store, so fix a record with update "
            "or delete and run sync again. When project identity is unresolved "
            "or the project has no memories, sync reports sync_status 'empty' "
            "and leaves the file untouched, except that a resolved project with "
            "no memories whose section's every entry names, by its Memory ID, a "
            "row of a bucket this read hides for this checkout has the section "
            "rewritten with none ('wrote'). If that section holds an entry "
            "sync may not clear (one with no Memory ID, or one naming a row no "
            "hidden bucket holds), sync reports 'kept' and leaves the file "
            "untouched. When the project has memories but "
            "no CLAUDE.md resolves, sync reports 'unresolved' and writes "
            "nothing. An empty result is not proof the "
            "project has no memories: run `project-id show`. Only this "
            "checkout's own bucket that is not excluded carries a rekey "
            "command; "
            + render_rekey_command("<id>", "<canonical>")
            + " names both ends and previews moving that bucket into the "
            "canonical id; --apply, only with the user's explicit approval, "
            "performs it. Never apply it for an excluded bucket or another "
            "repository's id."
        ),
        parents=[parent],
        formatter_class=fmt,
        epilog=_cli_examples(examples["sync"]),
    )
    sync_parser._teach_example = examples["sync"]
    sync_parser.add_argument(
        "--claude-md-root",
        default=None,
        help=(
            "Declare the directory the CLAUDE.md write must stay inside. The "
            "write is refused if it would land outside. This does NOT choose "
            "which CLAUDE.md is written -- resolution is unchanged -- it "
            "bounds where the result may be."
        ),
    )

    # project-file
    project_file_parser = subparsers.add_parser(
        "project-file",
        help="Print this session's project memory file path",
        description=(
            "Print one line: the absolute path of this session's project "
            "memory file (exit 0), or 'unavailable: <reason>' (exit 3). The "
            "path is the one the SessionStart context names, whether or not "
            "the file exists yet. Reads no store and writes nothing."
        ),
        formatter_class=fmt,
        epilog=_cli_examples(examples["project-file"]),
    )
    project_file_parser._teach_example = examples["project-file"]

    # project-id
    project_id_parser = subparsers.add_parser(
        "project-id",
        help="Show the project identity pact-memory keys this repository by",
        parents=[parent],
        description=(
            "Report the detected project id, how it was decided (`source` and "
            "`id_shape`), the read scope, and every populated bucket with the "
            "literal command that moves it. Reads an existing store only; it "
            "creates none."
        ),
        formatter_class=fmt,
        epilog=_cli_examples(examples["project-id"]),
    )
    project_id_parser._teach_example = examples["project-id"]
    project_id_actions = project_id_parser.add_subparsers(
        dest="project_id_action", parser_class=_TeachParser
    )
    project_id_show_parser = project_id_actions.add_parser(
        "show",
        help="Show the detected identity and the bucket census",
        parents=[action_parent],
        description=(
            "The detected project id, `source`, `id_shape`, any structured "
            "`decline_reason` (with the override path that remedies it), the "
            "resolved read scope, and every non-empty bucket with its memory "
            "count and its relation to this checkout. Only this checkout's own "
            "buckets carry a rekey command, which names both ends."
        ),
        formatter_class=fmt,
        epilog=_cli_examples(examples["project-id"]),
    )
    project_id_show_parser._teach_example = examples["project-id"]

    project_id_rekey_parser = project_id_actions.add_parser(
        "rekey",
        help="Move an entire project bucket to the canonical id",
        parents=[action_parent],
        description=(
            "Move EVERY row filed under `--from` to `--to` in one "
            "transaction: memories, file rows (merging the UNIQUE(path, "
            "project_id) collision), graph links and vector partitions. "
            "`--dry-run` is the default and reports the plan by running it "
            "on a temporary copy of the store, which is then deleted. Name "
            "both ends: an omitted `--to` "
            "is accepted only when `--from` is this checkout's own legacy "
            "bucket and it is verified (a file row places it here). Run --apply only "
            "with the user's "
            "explicit approval, and never for an excluded bucket or another "
            "repository's id: the move merges rows and cannot be undone. A "
            "move into this checkout's own id from either is refused, the dry "
            "run included, unless --from-another-repository is passed. Exit "
            "codes: 0 for a clean plan or an applied move, 1 for a refusal, 2 "
            "for bad input, 3 for an operational failure (nothing moved)."
        ),
        formatter_class=fmt,
        epilog=_cli_examples(examples["project-id-rekey"]),
    )
    project_id_rekey_parser._teach_example = examples["project-id-rekey"]
    project_id_rekey_parser.add_argument(
        "--from",
        dest="from_id",
        metavar="<id>",
        help="The entire bucket to retire.",
    )
    project_id_rekey_parser.add_argument(
        "--to",
        dest="to_id",
        metavar="<canonical>",
        help=(
            "Target canonical id. Name it: it defaults only for this "
            "checkout's own legacy bucket, and only when that bucket is "
            "verified (a file row places it here)."
        ),
    )
    project_id_rekey_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report the plan without changing anything (the default).",
    )
    project_id_rekey_parser.add_argument(
        "--apply",
        action="store_true",
        help="Perform the move; only with the user's explicit approval.",
    )
    project_id_rekey_parser.add_argument(
        "--into-another-repository",
        dest="into_another_repository",
        action="store_true",
        help=(
            "Allow --apply into a canonical --to that is not this checkout's "
            "own id; only with the user's explicit approval."
        ),
    )
    project_id_rekey_parser.add_argument(
        "--from-another-repository",
        dest="from_another_repository",
        action="store_true",
        help=(
            "Allow a move into this checkout's own id from a bucket that is "
            "excluded here, a folder-name bucket nothing places here (one "
            "`project-id show` lists as other, such as a renamed folder's old "
            "bucket), or a canonical id that is neither this checkout's nor an "
            "earlier id of it; only with the user's explicit approval."
        ),
    )
    project_id_rekey_parser.add_argument(
        "--only-placed-here",
        dest="only_placed_here",
        action="store_true",
        help=(
            "Move only the memories of --from placed in this checkout (every "
            "file row in it, or written by a session recorded here with no file "
            "row elsewhere), into this checkout's own --to; the rest stay. Needs no "
            "--from-another-repository."
        ),
    )
    project_id_rekey_parser.add_argument(
        "--candidates",
        action="store_true",
        help=(
            "List every populated bucket with its count; only this "
            "checkout's own buckets carry a rekey command."
        ),
    )

    return parser


# Dispatch table mapping command names to handler functions
_COMMANDS = {
    "save": cmd_save,
    "search": cmd_search,
    "list": cmd_list,
    "get": cmd_get,
    "status": cmd_status,
    "setup": cmd_setup,
    "update": cmd_update,
    "delete": cmd_delete,
    "sync": cmd_sync,
    "project-file": cmd_project_file,
    "project-id": cmd_project_id,
}

# The commands that never open a store. They run before every store guard
# and scope below, and take no `--db-path`.
_COMMANDS_WITHOUT_A_STORE = frozenset({"project-file"})

# THE COMMANDS THAT MAY BRING A STORE INTO EXISTENCE AT A CALLER PATH.
#
# DECLARED AS A SET RATHER THAN TESTED AS A STRING, so the exemption has one
# name and a future author who adds a second command must justify the addition
# rather than widen a comparison in passing.
#
# ⚠️ EACH OTHER COMMAND CREATES A SCHEMA ON AN ABSENT STORE TODAY, so this set
# is NOT a description of which commands can create. `database.ensure_initialized`
# builds the schema for `save`, `get` and the rest. This set states which
# command is ALLOWED to, at a path a caller typed. Read it as a rule and not as
# a summary of the code below it.
_COMMANDS_THAT_MAY_CREATE_A_CALLER_PATH = frozenset({"setup"})


def main(argv=None):
    """
    CLI entry point. Parses arguments and dispatches to the appropriate
    command handler.

    Args:
        argv: Optional argument list (defaults to sys.argv[1:]).
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        # A missing command is a usage error, exit 2 like any other.
        parser.print_help(sys.stderr)
        sys.exit(2)

    handler = _COMMANDS.get(args.command)
    if handler is None:
        # Caller input on a rendered surface, same rule as the NOT_FOUND
        # echo: escape before it reaches a terminal. argparse rejects a
        # truly unknown choice with its own repr-escaped error, so this
        # branch is reachable only when a registered name loses its handler
        # — hardened anyway so the branch cannot become the weaker surface
        # the day it is reached.
        _error(
            "UNKNOWN_COMMAND",
            f"Unknown command: {escape_for_envelope(str(args.command))}",
        )

    # A SET BUT UNUSABLE PACT_TEST_MEMORY_DIR IS REFUSED BEFORE ANY COMMAND
    # RUNS: whoever set it meant to stay out of the home store, so nothing is
    # resolved, opened or created on a guess about where it meant.
    try:
        memory_dir_override()
    except MemoryDirOverrideError as exc:
        _error("MEMORY_DIR_INVALID", escape_for_envelope(_scrub(str(exc))), exit_code=2)

    # ONE DETECTION PASS PER COMMAND: the store's construction and the
    # command's own work (a save's filing check and CLAUDE.md sync among
    # them) read one set of git answers, each question asked once.
    if args.command in _COMMANDS_WITHOUT_A_STORE:
        with detection_pass():
            handler(args)

    db_path = Path(args.db_path) if args.db_path else None

    # Checked AFTER the falsy coercion above, deliberately: `--db-path ""`
    # collapses to None there, so guarding the coerced value covers the empty
    # string on the same branch as an omitted flag rather than needing a
    # second predicate for it.
    _refuse_live_db_under_pytest(db_path)

    # THE SCOPE ENTERS AFTER THE REFUSAL GUARD, AND THE ORDER IS LOAD-BEARING.
    # The guard keys on `db_path is None` and must read the caller's own
    # argument. Bind the store first and a later reader of the resolver sees a
    # path where the caller supplied none, which is how a guard gets disarmed by
    # a change that looks unrelated to it. An assertion in the test suite pins
    # this order.
    #
    # ONE SCOPE COVERS EVERY HANDLER IN `_COMMANDS`, whatever that set holds --
    # the count is deliberately not written here, because the sentence's claim
    # is that the scope is universal over them and a figure beside it only adds
    # something that can go stale. It already had: it read EIGHT while
    # `_COMMANDS` held nine. That is what repairs the three legs
    # of `setup` together: the leg that CREATES the directory and the leg that
    # REPORTS it both reach `get_memory_dir()` with no argument, so neither one
    # could honour `--db-path` while only the schema leg took a parameter.
    # THE STDERR GUARD WRAPS THE SCOPE, NOT THE OTHER WAY ROUND, so that
    # anything the store scope reaches can write to stderr without reaching
    # the channel the error envelope leaves on.
    try:
        with _own_stderr_for_envelope():
            # ⚠️ A CALLER PATH IS OPENED, NEVER BROUGHT INTO EXISTENCE. THE FILE
            # HALF OF THE PATH REFUSAL LIVES HERE.
            #
            # A path a caller TYPED is a spelling somebody chose, so an absent
            # store at that path is a TYPO, and the correct answer to a typo is
            # to fail. `--db-path` aimed at a directory that is present with a
            # mistyped FILE NAME used to build a store and report an ordinary
            # result, which put a throwaway store inside the live store
            # directory. An archive then landed in a database about to be
            # discarded, while the pin it came from became eligible for delete.
            #
            # WHY THIS BOUNDARY AND NOT `database.get_connection`. That location
            # was built and rejected. A refusal there reaches EACH caller of the
            # connection factory, which breaks the custom-store contract that
            # production and the test suite depend on, and `get_connection`
            # cannot tell a person from a library caller. Here the command name
            # is a FACT on `args`, so the decision reads something rather than
            # infers it.
            #
            # THE DERIVED ROUTE IS UNTOUCHED, AND THAT OUTRANKS THE REFUSAL. A
            # caller that passes no `--db-path` never reaches this branch, so an
            # environment-derived or home-derived store still creates on its
            # first run. `config.DERIVED_STORE_ORIGINS` carries that rule.
            #
            # RESIDUAL 1, STATED RATHER THAN IMPLIED: a library caller that
            # passes a mistyped path stays uncovered here. The accepted reason
            # is that a library caller is code, and code does not typo.
            #
            # RESIDUAL 2, AND IT IS AN EXCEPTION TO THE RULE ABOVE. `--db-path
            # ""` is a caller path that is not a store, and it is NOT refused
            # here. The falsy coercion further up collapses it to None before
            # this branch reads it, so it takes the DERIVED route. That
            # coercion is deliberate and stays. Naming the exception is what
            # keeps the rule honest: the refusal covers a caller path that
            # ARRIVES as a path, not the empty string.
            #
            # RESIDUAL 3: a caller path that names a DIRECTORY is present to
            # this test, so it is not refused here. It fails later, loudly and
            # without a create, as SYSTEM_ERROR from sqlite. A tighter test
            # (`is_file`) would give it the named refusal, and it would also
            # redden two arms that pin SYSTEM_ERROR for that input, so the
            # loud-and-non-destructive answer stays.
            #
            # ⚠️ THE MESSAGE STATES THE OBSERVATION: nothing was found at the
            # path. `_store_present` answers False only for that. A PATH THAT
            # CANNOT BE LOOKED AT (a parent directory this process may not
            # search) IS NOT THIS REFUSAL: the question itself raises there,
            # and that is a store fault (exit 3) with its own remedy, reported
            # after a wrong argument as an absent store is. So the message
            # sends no caller to check permissions, and says where a
            # permission fault is reported instead.
            caller_path_absent = False
            if (
                db_path is not None
                and args.command not in _COMMANDS_THAT_MAY_CREATE_A_CALLER_PATH
            ):
                from scripts.database import sqlite3 as db_sqlite3

                try:
                    caller_path_absent = not _store_present(db_path)
                except db_sqlite3.OperationalError:
                    _check_arguments(args)
                    raise
            if caller_path_absent:
                # The path is caller input echoed back on a rendered
                # surface; `_scrub` redacts HOME and this makes the rest
                # inert (a control or bidi character would otherwise reach
                # the reader's terminal after the envelope is parsed).
                # A WRONG ARGUMENT IS NAMED FIRST (exit 2): it is wrong whether
                # or not the store is there, and it exits before any open.
                _check_arguments(args)
                shown = escape_for_envelope(_scrub(str(db_path)))
                _error(
                    "DB_PATH_NOT_FOUND",
                    f"--db-path '{shown}' names a path where nothing was "
                    f"found. This command opens a store that is present and "
                    f"does not bring one into existence. If the path is a "
                    f"typo, correct it. A path this process cannot look at "
                    f"is reported as a store fault instead, never as this "
                    f"refusal. To bring a store into existence at that "
                    f"path, run: setup --db-path '{shown}'",
                )

            with store_scope(db_path), detection_pass():
                handler(args, db_path=db_path)
    except SystemExit:
        raise  # Let _success/_error exits propagate
    except Exception as exc:
        # Scrub the user's home directory (both the literal expansion and
        # the realpath form) from the message so absolute paths
        # (e.g. ~/.claude/pact-memory/... — illustrative example, not a live path) don't leak into stderr for
        # callers piping the JSON envelope into logs.
        # Nothing that reaches this handler is bad input, so nothing here
        # exits 2. A store fault (sqlite could not open, read or write the
        # store) exits 3, whichever verb reached it, as the project-id verbs
        # do, and names the store's remedy when it has one. Every other
        # failure (a save whose read-back finds no row, or an unexpected
        # internal error) exits 3 as well.
        from scripts.database import sqlite3 as db_sqlite3

        # A PERMISSION FAULT GOES THE SAME WAY: when it is the store's folder
        # that cannot be searched, the reporter names that remedy; any other
        # one keeps its own text.
        if isinstance(exc, (db_sqlite3.DatabaseError, PermissionError)):
            store = db_path if db_path is not None else resolve_db_path()
            _exit_store_fault(exc, store, "SYSTEM_ERROR")
        _error("SYSTEM_ERROR", escape_for_envelope(_scrub(str(exc))), exit_code=3)


if __name__ == "__main__":
    # THE NEUTRALISE STEP BELONGS HERE AND NOT INSIDE `main()`. This block runs
    # only when a shell started this file, which is the only case where the
    # process is about to end and a rebind of a standard descriptor harms
    # nobody. `main()` is ALSO called in-process by the unit tests of this CLI,
    # and there the same rebind would point a descriptor of the TEST RUNNER at
    # the null device and silence the remainder of that run.
    #
    # `finally` AND NOT AN `except`: `main()` leaves through SystemExit on every
    # path, success and failure alike, so an except clause for one of them would
    # cover half the exits.
    try:
        main()
    finally:
        _neutralise_unwritable_std_streams()
