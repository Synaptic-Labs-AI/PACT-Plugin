"""Verify fast-suite artifacts and the distributed run record. Never runs pytest.

The selector and workflow base SHA are independent inputs. The serial canary
proves the exact node IDs that selection collected; the real run and its
schema-v3 in-band record must prove the same nodes reached terminal outcomes,
with every xdist worker reporting and all outcome/skip arithmetic intact.
Absent evidence is a failure, never a zero. Full-suite skip-allowlist findings
remain advisory because this lane deliberately runs a selected subset. The
recorded and recomputed interpreters must share a physical DIRECTORY and a
file-content identity. The record carries the interpreter PATH, not a digest,
so this comparison is a verify-time staleness and spelling guard: it proves
the recorded command names the verifier's physical interpreter directory and
a file with the same content, not that the runner executed those bytes; an
interpreter replaced between the run and verification is an accepted limit of
a path-only record. A byte-identical copy in one directory unifies for a
readable regular file at or below the 64 MiB cap; above the cap or when the
file cannot be read the identity is file-specific stat data, so a copy does
not unify, and a non-regular file gets its own ``special:<mode>`` sentinel. The
sentinel records only the file's mode, so two distinct non-regular files of one
mode are indistinguishable; the expected side is the running interpreter, always
a regular file, so this cannot become a false accept. The fast-tests workflow
runs the canary/run and verify steps in one
job, and setup-python supplies an absolute interpreter, so both resolve the
same file. A RELATIVE recorded argv[0] is refused outright; the expected side
is the verifier's own interpreter, captured absolutely at import, so a
verifier launched through a relative PATH entry still compares by physical
identity and verifies (the path-entry arm pins this), and a chdir between
process start and verification cannot move it (the chdir arm pins this). The
directory identity is a string comparison after ``os.path.realpath``, so a
case-insensitive filesystem can refuse two case-different spellings of one
directory; CI is Linux.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fast_suite_selection import (  # noqa: E402  (path must precede import)
    ManifestError,
    build_argv,
    load_manifest,
    parse_pytest_summary,
    select_for_change,
)
# DELIBERATE PRIVATE-IMPORT CONTRACT on verify_full_run: this verifier reuses
# the full-run verifier's record validation instead of re-implementing it, so
# both lanes refuse a malformed record identically. The five underscore names
# below are that contract, per name:
#   _load               read a JSON-object record; absent/unparseable is
#                       RunFailure, never None.
#   _require_int        a field that is an int (bool refused), else
#                       RunFailure(BAD-FIELD-<KEY>).
#   _require_keys       every schema-v3 record key present, else
#                       RunFailure(KEY-MISSING) naming the missing key in
#                       the detail text (the condition name is bare).
#   _require_run_identity  under Actions the record's run_id/run_attempt must
#                       equal the environment, else RunFailure(RUN-IDENTITY).
#   _require_skip_sites structurally validated (file, reason, count) sites,
#                       else RunFailure(SKIP-SITES-BAD).
# An upstream RENAME breaks this module at import time with a loud
# ImportError before any verification runs — the fail-closed direction — and
# a semantic drift of any helper is caught by the shared record tests
# (tests/test_verify_full_run.py) both lanes' verdicts rest on.
from verify_full_run import (  # noqa: E402  (path must precede import)
    RunFailure,
    SKIP_ALLOWLIST,
    _load as _load_record,
    _require_int as _require_record_int,
    _require_keys as _require_record_keys,
    _require_run_identity,
    _require_skip_sites,
    load_skip_allowlist,
    skip_site_problems,
)

# DELIBERATE PRIVATE-IMPORT CONTRACT on run_fast_suite: the verifier
# re-derives run.collected from the persisted header line with the WRITER's
# own regex, so the two parse rules cannot drift apart. An upstream rename
# breaks this module at import time — the fail-closed direction — and a
# semantic drift of the regex is caught by the header tests in
# tests/test_verify_fast_summary.py.
from run_fast_suite import _ITEMS_LINE_RE  # noqa: E402  (path precedes import)

SCHEMA_VERSION = 2
RECORD_SCHEMA_VERSION = 3
_OUTCOME_KEYS = (
    "passed", "failed", "errors", "skipped", "deselected", "xfailed", "xpassed",
)
_SELECTION_KEYS = (
    "status", "select_all_reason", "discovered", "excluded", "added_back",
    "included", "included_files", "included_sha256",
)
_CANARY_KEYS = (
    "command", "ignore_paths", "rc", "summary_line", "expected_files",
    "collected_files", "collected_items", "collected_node_ids", "missing",
    "extra", "unresolvable_node_id_bases",
)
_RUN_KEYS = ("command", "rc", "summary_line", "collected",
             "collected_header", *_OUTCOME_KEYS)
_COMMON_KEYS = (
    "manifest", "base_sha", "head_sha", "run_id", "run_attempt", "selection",
    "mode",
)


class VerificationFailure(Exception):
    """One named failure condition. The message names the condition."""

    def __init__(self, condition: str, detail: str):
        self.condition = condition
        self.detail = detail
        super().__init__(f"[{condition}] {detail}")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_artifact(path: Path, label: str) -> dict:
    if not path.is_file():
        raise VerificationFailure(
            f"ARTIFACT-ABSENT-{label.upper()}",
            f"{path} does not exist. A missing artifact is a failure, never "
            "'nothing to check'.",
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VerificationFailure(
            f"ARTIFACT-UNPARSEABLE-{label.upper()}",
            f"{path} is not readable JSON ({exc})",
        ) from exc
    if not isinstance(data, dict):
        raise VerificationFailure(
            f"ARTIFACT-UNPARSEABLE-{label.upper()}",
            f"{path} does not carry a JSON object at top level",
        )
    return data


def _require_keys(artifact: dict, keys: tuple[str, ...], parent: str,
                  label: str) -> None:
    for key in keys:
        if key not in artifact:
            raise VerificationFailure(
                f"KEY-MISSING-{label.upper()}",
                f"{label}: required key {key!r} is missing from {parent}",
            )


def _require_schema_version(artifact: dict, label: str) -> None:
    if artifact.get("schema_version") != SCHEMA_VERSION:
        raise VerificationFailure(
            f"SCHEMA-VERSION-{label.upper()}",
            f"{label}: schema_version is {artifact.get('schema_version')!r}, "
            f"expected {SCHEMA_VERSION}",
        )


def _require_summary_line(artifact: dict, label: str) -> dict:
    line = artifact.get("summary_line")
    parsed = parse_pytest_summary(line) if isinstance(line, str) else None
    if parsed is None:
        raise VerificationFailure(
            f"NO-SUMMARY-{label.upper()}",
            f"{label}: summary_line {line!r} is absent or unparseable; counts "
            "cannot distinguish that from a clean run.",
        )
    return parsed


def _positive_int(container: dict, key: str, condition: str, label: str) -> int:
    value = container.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise VerificationFailure(
            condition, f"{label}.{key} is {value!r}; expected an integer > 0")
    return value


def _outcome_int(container: dict, key: str, label: str) -> int:
    value = container.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise VerificationFailure(
            f"BAD-FIELD-{label.upper()}-{key.upper()}",
            f"{label}.{key} is {value!r}; expected an integer >= 0")
    return value


def _record_outcome_int(record: dict, key: str) -> int:
    value = _require_record_int(record, key)
    if value < 0:
        raise VerificationFailure(
            f"BAD-FIELD-{key.upper()}",
            f"record.{key} is {value!r}; expected an integer >= 0")
    return value


def _require_object(value, label: str) -> dict:
    if not isinstance(value, dict):
        raise VerificationFailure(
            f"BAD-FIELD-{label.upper().replace('.', '-')}",
            f"{label} is {value!r}; expected a JSON object")
    return value


def _set_difference(expected: list[str], actual: list[str],
                    condition: str, label: str) -> None:
    if (not isinstance(actual, list)
            or any(not isinstance(item, str) or not item for item in actual)):
        raise VerificationFailure(
            condition, f"{label} must be a list of non-empty file paths")
    expected_set, actual_set = set(expected), set(actual)
    missing = sorted(expected_set - actual_set)
    extra = sorted(actual_set - expected_set)
    if missing or extra:
        raise VerificationFailure(
            condition,
            f"{label}: file-set mismatch. missing={missing} extra={extra}",
        )


def _require_canary_delta_empty(canary: dict) -> None:
    """The canary's missing/extra fields are write-time outputs of the same
    expected/collected comparison main re-derives: a clean canary carries
    both empty. Type first, then emptiness, per the module's typed-reads
    convention.
    """
    for key in ("missing", "extra"):
        files = canary["canary"][key]
        if (not isinstance(files, list)
                or any(not isinstance(item, str) or not item
                       for item in files)):
            raise VerificationFailure(
                f"BAD-FIELD-CANARY-{key.upper()}",
                f"canary.{key} is {files!r}; expected a list of non-empty "
                "file-path strings, possibly empty")
        if files:
            raise VerificationFailure(
                f"CANARY-{key.upper()}",
                f"canary.{key} is {files!r}; the expected and collected file "
                "sets are checked against the recomputation directly, so a "
                "delta the recomputation does not corroborate is evidence of "
                "tampering")


def _require_artifact_shape(canary: dict, summary: dict, record: dict) -> tuple[dict, dict, dict]:
    _require_schema_version(canary, "canary")
    _require_schema_version(summary, "run")
    if record.get("schema_version") != RECORD_SCHEMA_VERSION:
        raise VerificationFailure(
            "SCHEMA-VERSION-RECORD",
            f"record schema_version is {record.get('schema_version')!r}; "
            f"expected {RECORD_SCHEMA_VERSION}")
    _require_keys(canary, (*_COMMON_KEYS, "canary"), "the canary artifact", "canary")
    _require_keys(summary, (*_COMMON_KEYS, "run"), "the run artifact", "run")
    _require_record_keys(record)
    for artifact, nested, label, expected_mode in (
            (canary, "canary", "canary", "collect-only"),
            (summary, "run", "run", "run")):
        if artifact["mode"] != expected_mode:
            raise VerificationFailure(
                "MODE-MISMATCH",
                f"{label} mode is {artifact['mode']!r}; expected {expected_mode!r}")
        _require_object(artifact["manifest"], f"{label}.manifest")
        _require_keys(artifact["manifest"], ("path", "sha256"),
                      f"{label}.manifest", label)
        _require_object(artifact["selection"], f"{label}.selection")
        _require_keys(artifact["selection"], _SELECTION_KEYS,
                      f"{label}.selection", label)
        _require_object(artifact[nested], f"{label}.{nested}")
        _require_keys(artifact[nested],
                      _CANARY_KEYS if label == "canary" else _RUN_KEYS,
                      f"{label}.{nested}", label)
    canary_summary = _require_summary_line(canary["canary"], "canary")
    run_summary = _require_summary_line(summary["run"], "run")
    record_summary = _require_summary_line(record, "record")
    return canary_summary, run_summary, record_summary


def _require_identity(canary: dict, summary: dict, record: dict) -> None:
    for key in ("base_sha", "head_sha"):
        if canary.get(key) != summary.get(key):
            raise VerificationFailure(
                "ARTIFACT-SHA-MISMATCH",
                f"{key}: canary records {canary.get(key)!r} but run records "
                f"{summary.get(key)!r}")
    # Under Actions, head_sha must be THE checkout this job verified, not
    # merely canary-to-run equal: a stale artifact pair from another head
    # would otherwise agree with each other. Locally there is no checkout
    # anchor, so the check stays Actions-gated like the run-identity one.
    if os.environ.get("GITHUB_ACTIONS") == "true":
        expected_head = os.environ.get("GITHUB_SHA")
        if (not expected_head or canary.get("head_sha") != expected_head
                or summary.get("head_sha") != expected_head):
            raise VerificationFailure(
                "HEAD-SHA-MISMATCH",
                f"head_sha is canary={canary.get('head_sha')!r} "
                f"run={summary.get('head_sha')!r} but GITHUB_SHA is "
                f"{expected_head!r}")
    for key, env_name in (("run_id", "GITHUB_RUN_ID"),
                          ("run_attempt", "GITHUB_RUN_ATTEMPT")):
        values = (canary.get(key), summary.get(key), record.get(key))
        if any(value != values[0] for value in values[1:]):
            raise VerificationFailure(
                "RUN-IDENTITY", f"{key} differs across canary/run/record: {values!r}")
        value = values[0]
        if value is not None and (not isinstance(value, str) or not value):
            raise VerificationFailure(
                "RUN-IDENTITY", f"{key} must be a non-empty string or null, got {value!r}")
        if os.environ.get("GITHUB_ACTIONS") == "true":
            expected = os.environ.get(env_name)
            if not expected or value != expected:
                raise VerificationFailure(
                    "RUN-IDENTITY",
                    f"{key} is {value!r} but {env_name} is {expected!r}")
    _require_run_identity(record, "run record")


_CONTENT_IDENTITIES: dict[str, str | None] = {}
# A recorded artifact must not control how much memory the gate uses: hash in
# fixed-size chunks, and above the cap identify the file by its stat data.
_MAX_HASH_BYTES = 64 * 1024 * 1024
_HASH_CHUNK = 65536


def _content_identity(executable: str) -> str | None:
    """Identity of the interpreter file, memoized per resolved path.

    The sha256 of its bytes when the file is readable. An execute-only
    interpreter (mode 0111) is valid for execve but cannot be read, so a
    stat-based identity ``stat:<dev>:<ino>:<size>:<mtime_ns>`` is the
    fallback: it identifies the FILE, so a symlink or hardlink name unifies,
    while a byte-identical COPY does not (a different inode). That asymmetry
    is the strongest identity available without read permission; a
    size/mtime key across different inodes would over-unify distinct
    programs. A non-regular file (FIFO, device, socket, directory) is never
    opened -- a recorded FIFO would block and ``/dev/zero`` would exhaust
    memory -- and gets the distinct ``special:<mode>`` sentinel. That sentinel
    is a MODE, not a file identity: two distinct non-regular files of one mode
    compare equal. The interpreter comparison's expected side is always a
    regular file, so a recorded non-regular path is still refused. Regular files
    are hashed in fixed-size chunks while the bytes read are counted; the read
    stops as soon as the running total passes the 64 MiB cap -- whatever size
    the file reported -- and the stat identity (device, inode, size, mtime) is
    used instead, so a file that reports a small size but streams data cannot
    exhaust memory. A missing, unstattable or malformed path yields ``None``;
    no input raises. A ``None`` identity is never comparison evidence: the
    interpreter comparison refuses every pair in which either side carries
    it. Identities are MEMOIZED BY RESOLVED PATH (``_CONTENT_IDENTITIES``):
    the EXPECTED side populates that cache at import
    (``_EXPECTED_INTERPRETER_IDENTITY``), so the interpreter file read there
    is the one the verifier started as; a RECORDED path that resolves to the
    same file reuses that cached import-time identity, and the first
    computation for a path not cached at import happens at verification
    time. The record holds only a path, so a file replaced between the run
    and this check is not detected.
    """
    if not isinstance(executable, str) or not executable:
        # A non-string or empty value is malformed: realpath("") is the cwd,
        # which would name a directory identity the docstring never promised.
        return None
    try:
        resolved = os.path.realpath(executable)
    except (OSError, ValueError, TypeError):
        return None
    if resolved in _CONTENT_IDENTITIES:
        return _CONTENT_IDENTITIES[resolved]
    try:
        stat_result = os.stat(resolved)
    except (OSError, ValueError, TypeError):
        digest: str | None = None
    else:
        if not stat.S_ISREG(stat_result.st_mode):
            # Mode only: distinct non-regular files of one mode share this.
            digest = f"special:{stat_result.st_mode}"
        else:
            try:
                if stat_result.st_size > _MAX_HASH_BYTES:
                    digest = (
                        f"stat:{stat_result.st_dev}:{stat_result.st_ino}:"
                        f"{stat_result.st_size}:{stat_result.st_mtime_ns}")
                else:
                    hasher = hashlib.sha256()
                    read_total = 0
                    capped = False
                    with open(resolved, "rb") as handle:
                        for chunk in iter(
                                lambda: handle.read(_HASH_CHUNK), b""):
                            read_total += len(chunk)
                            if read_total > _MAX_HASH_BYTES:
                                capped = True
                                break
                            hasher.update(chunk)
                    if capped:
                        digest = (
                            f"stat:{stat_result.st_dev}:{stat_result.st_ino}:"
                            f"{stat_result.st_size}:"
                            f"{stat_result.st_mtime_ns}")
                    else:
                        digest = hasher.hexdigest()
            except OSError:
                digest = (
                    f"stat:{stat_result.st_dev}:{stat_result.st_ino}:"
                    f"{stat_result.st_size}:{stat_result.st_mtime_ns}")
    _CONTENT_IDENTITIES[resolved] = digest
    return digest


def _identity_is_evidenced(identity) -> bool:
    """True when an interpreter identity carries a file identity.

    A missing or unstattable path has none. Two such identities in one
    directory compare equal as tuples, so the command comparison refuses any
    pair in which either side is unevidenced: absent evidence is a failure,
    never a zero.
    """
    return (
        isinstance(identity, tuple)
        and len(identity) == 2
        and identity[1] is not None
    )


def _interpreter_identity(executable: str) -> tuple[str, str | None]:
    """The interpreter's identity: (physical directory, file identity).

    The DIRECTORY is the environment boundary: a venv and the system python
    resolve to different directories even though the venv's ``python3``
    symlinks to the base binary (so a file-only comparison would read them as
    the same program). The FILE IDENTITY is the program boundary: within the
    SAME physical directory, the sha256 of its bytes when readable, so a
    symlink or hardlink name for one file, or a byte-identical copy, unifies,
    while another program (``pytest``, a modified copy) is refused; the same
    file identity under a different physical directory is a different
    environment and is refused. An execute-only
    interpreter cannot be read, so a stat identity (device, inode, size,
    mtime) identifies the file instead: symlink and hardlink names still
    unify, but a byte-identical copy does not, because copy unification is
    unobservable without read permission. Both names resolve physically, so a
    symlink-crossing ``..`` is not collapsed lexically. A missing or
    unstattable path yields ``None`` for the file identity and an unresolvable
    path the ``("<malformed>", None)`` pair, never an exception; a non-regular
    file gets its ``special:<mode>`` sentinel instead of being opened. The
    sentinel records only the mode, so same-mode non-regular files are
    indistinguishable; the expected side is the running interpreter (a regular
    file), so a recorded non-regular path always fails the comparison. A
    recorded artifact must fail the comparison, not crash the verifier. The
    comparison also refuses any pair in which either side's file identity is
    ``None``: absent evidence is a failure, never a zero.
    """
    if (not isinstance(executable, str) or not executable
            or not os.path.dirname(executable)):
        # dirname("") and dirname("python3") are "", and realpath("") is the
        # cwd; neither is a resolvable interpreter path, so both are
        # malformed by contract.
        return ("<malformed>", None)
    try:
        directory = os.path.realpath(os.path.dirname(executable))
    except (OSError, ValueError, TypeError):
        return ("<malformed>", None)
    return (directory, _content_identity(executable))


# The verifier's own interpreter, captured ABSOLUTELY AT IMPORT, and the
# identity the independently constructed command must carry. `build_argv`
# returns the process's raw ``sys.executable``; every launcher replaces that
# element with a value captured at import, and this verifier is such a
# consumer -- it builds the EXPECTED command and compares it with a recorded
# one. A process started through a relative PATH entry has a
# ``sys.executable`` valid only against its START directory, so resolving
# that spelling at comparison time made a chdir between start and
# verification name the wrong directory and refuse a valid pair. The
# derivation is the six mirrors': a relative spelling resolves its DIRECTORY
# physically (the kernel follows a symlink before ``..``) and keeps the
# basename. Unlike them, this module stays importable with a broken
# interpreter: the raw value is kept so the comparison refuses the artifact
# with its named malformed-identity condition instead of failing at import.
# Only the RECORDED side is transformed at call time; the expected identity
# is computed here once.
if (isinstance(sys.executable, str) and sys.executable
        and os.path.dirname(sys.executable)
        and "\x00" not in sys.executable):
    try:
        _VERIFIER_PYTHON = (
            sys.executable
            if os.path.isabs(sys.executable)
            else os.path.join(
                os.path.realpath(os.path.dirname(sys.executable)),
                os.path.basename(sys.executable),
            )
        )
    except (OSError, ValueError, TypeError):
        _VERIFIER_PYTHON = sys.executable
else:
    _VERIFIER_PYTHON = sys.executable
_EXPECTED_INTERPRETER_IDENTITY = _interpreter_identity(_VERIFIER_PYTHON)


class _AbsentArgument:
    """A command element past the end of the shorter list."""

    def __repr__(self) -> str:
        return "<absent>"


_ABSENT_ARGUMENT = _AbsentArgument()


def _first_command_difference(
        recorded: list, expected: list) -> tuple[int, object, object]:
    """The first index at which two command lists differ.

    An element past the shorter list's end is the ``_ABSENT_ARGUMENT``
    sentinel, so a length difference names the index and the extra value.
    Only called when the lists are known to differ.
    """
    for index in range(max(len(recorded), len(expected))):
        recorded_value = (
            recorded[index] if index < len(recorded) else _ABSENT_ARGUMENT)
        expected_value = (
            expected[index] if index < len(expected) else _ABSENT_ARGUMENT)
        if recorded_value != expected_value:
            return index, recorded_value, expected_value
    raise AssertionError("the command lists compare equal")


def _require_commands(canary: dict, summary: dict, recomputed, plugin_root: Path) -> None:
    canary_command = canary["canary"]["command"]
    run_command = summary["run"]["command"]
    canary_ignores = canary["canary"]["ignore_paths"]
    if (not isinstance(canary_command, list) or not canary_command
            or any(not isinstance(argument, str) for argument in canary_command)):
        raise VerificationFailure(
            "CANARY-COMMAND-MISMATCH",
            "canary command must be a non-empty list of strings")
    if (not isinstance(run_command, list) or not run_command
            or any(not isinstance(argument, str) for argument in run_command)):
        raise VerificationFailure(
            "RUN-COMMAND-MISMATCH",
            "run command must be a non-empty list of strings")
    for label, command, condition in (
        ("canary", canary_command, "CANARY-COMMAND-MISMATCH"),
        ("run", run_command, "RUN-COMMAND-MISMATCH"),
    ):
        if not os.path.isabs(command[0]):
            raise VerificationFailure(
                condition,
                f"recorded {label} argv[0] is relative ({command[0]!r}); the "
                "runner records an absolute path, so this artifact is stale "
                "or edited")

    if (not isinstance(canary_ignores, list)
            or any(not isinstance(argument, str) for argument in canary_ignores)):
        raise VerificationFailure(
            "IGNORE-ARGS-MISMATCH", "canary ignore_paths must be a list of strings")
    run_ignores = [
        argument.split("=", 1)[1] for argument in run_command
        if argument.startswith("--ignore=")
    ]
    if sorted(canary_ignores or []) != sorted(run_ignores):
        raise VerificationFailure(
            "IGNORE-ARGS-MISMATCH",
            f"canary/run ignore paths differ: {canary_ignores!r} != {run_ignores!r}")
    try:
        expected_canary = build_argv(recomputed, plugin_root, "collect-only")
        expected_run = build_argv(recomputed, plugin_root, "run", workers=4)
    except ValueError as exc:
        # to_pytest_args refuses an excluded path that is missing or escapes
        # the working directory. In CI the tree cannot change between the
        # run and this verify, so this names a corrupted recomputation
        # rather than a live hazard -- but a named condition with the reason
        # beats an uncaught traceback.
        raise VerificationFailure(
            "SELECTION-ARGS-INVALID",
            f"the recomputed selection could not be converted to pytest "
            f"arguments ({exc})") from exc
    # Build the expected command from the interpreter captured at import,
    # never from the raw element `build_argv` read at call time.
    expected_canary[0] = _VERIFIER_PYTHON
    expected_run[0] = _VERIFIER_PYTHON
    # Physical directory AND file CONTENT -- in BOTH directions. The
    # directory is the environment boundary: a file-only comparison would
    # read a venv and the system python as the same program (the venv's
    # python3 symlinks to the base binary). The content is the program
    # boundary: a directory-only identity would accept any program in that
    # directory, while a symlink or hardlink name for one file, or a
    # byte-identical copy in the same directory, unifies. Resolving both
    # components physically (without abspath, which would collapse a
    # symlink-crossing `..` lexically) unifies relative spellings,
    # unnormalized absolute spellings and the worktree `.venv` directory
    # symlink, while keeping distinct environments and distinct programs
    # apart. The runner records argv[0] as the absolute path it captured at
    # import, which CPython spells WITHOUT normalizing when the runner was
    # started by a relative argv[0] containing a slash
    # (`/…/pact-plugin/../.venv/bin/python3`). Apply the identity transform to
    # the recorded side at call time so a valid run is not refused for a
    # spelling difference; the expected side is the import-time capture
    # above, already absolute, so a later chdir cannot move it. The originals
    # are kept so the mismatch messages print paths, not hashes.
    recorded_canary_program = canary_command[0]
    recorded_run_program = run_command[0]
    expected_canary_program = expected_canary[0]
    expected_run_program = expected_run[0]
    canary_command = [
        _interpreter_identity(recorded_canary_program), *canary_command[1:]
    ]
    run_command = [
        _interpreter_identity(recorded_run_program), *run_command[1:]
    ]
    expected_canary[0] = _EXPECTED_INTERPRETER_IDENTITY
    expected_run[0] = _EXPECTED_INTERPRETER_IDENTITY
    canary_identity_absent = not (
        _identity_is_evidenced(canary_command[0])
        and _identity_is_evidenced(expected_canary[0]))
    if canary_identity_absent or canary_command != expected_canary:
        if canary_identity_absent:
            detail = (
                f"interpreter identity is absent for the canary argv[0] "
                f"(recorded {recorded_canary_program!r}, independently "
                f"constructed {expected_canary_program!r}); absent evidence "
                f"is a failure, never a zero")
        else:
            index, recorded_value, expected_value = _first_command_difference(
                canary_command, expected_canary)
            if index == 0:
                detail = (
                    f"recorded canary argv[0] {recorded_canary_program!r} != "
                    f"independently constructed {expected_canary_program!r}")
            else:
                detail = (
                    f"recorded canary differs at argv[{index}]: recorded "
                    f"{recorded_value!r} != independently constructed "
                    f"{expected_value!r}")
        raise VerificationFailure("CANARY-COMMAND-MISMATCH", detail)
    run_identity_absent = not (
        _identity_is_evidenced(run_command[0])
        and _identity_is_evidenced(expected_run[0]))
    if run_identity_absent or run_command != expected_run:
        if run_identity_absent:
            detail = (
                f"interpreter identity is absent for the run argv[0] "
                f"(recorded {recorded_run_program!r}, independently "
                f"constructed {expected_run_program!r}); absent evidence "
                f"is a failure, never a zero")
        else:
            index, recorded_value, expected_value = _first_command_difference(
                run_command, expected_run)
            if index == 0:
                detail = (
                    f"recorded run argv[0] {recorded_run_program!r} != "
                    f"independently constructed {expected_run_program!r}")
            else:
                detail = (
                    f"recorded run differs at argv[{index}]: recorded "
                    f"{recorded_value!r} != independently constructed "
                    f"{expected_value!r}")
        raise VerificationFailure("RUN-COMMAND-MISMATCH", detail)


def _require_selection_identity(canary: dict, summary: dict, selection) -> None:
    included = sorted(selection.included)
    included_sha256 = hashlib.sha256()
    for path in included:
        included_sha256.update(path.encode("utf-8"))
        included_sha256.update(b"\n")
    expected = {
        "status": selection.status,
        "select_all_reason": selection.select_all_reason,
        "discovered": len(selection.discovered),
        "excluded": len(selection.excluded),
        "added_back": len(selection.added_back),
        "included": len(included),
        "included_files": included,
        "included_sha256": included_sha256.hexdigest(),
    }
    for label, artifact in (("canary", canary), ("run", summary)):
        actual = artifact["selection"]
        if actual != expected:
            differing = sorted(
                key for key in set(actual) | set(expected)
                if actual.get(key) != expected.get(key))
            raise VerificationFailure(
                "SELECTION-METADATA-MISMATCH",
                f"{label}.selection differs from the independently recomputed "
                f"selection; mismatched fields={differing}")


def _require_clean_exits_and_collection_identity(canary: dict, summary: dict,
                                                 record: dict) -> None:
    """The three exits finished clean and no outcome contradicts zero-failure.

    Checks canary rc, run rc, and record exitstatus are 0; run and record
    failed/errors/deselected are 0; and the collection-hook identity
    (after + deselected == before, after == collected) holds. Worker evidence
    itself is enforced elsewhere: the recorder nulls the collection fields
    when the worker population is unprovable (refused here as BAD-FIELD),
    and exact terminal node sets are _require_node_identity's.
    """
    # JSON false == 0 in Python, so rc truthiness cannot gate: False passed
    # an untyped comparison as a clean exit, and True failed only by the
    # accident that True != 0. Type first, then value.
    canary_rc = canary["canary"].get("rc")
    if type(canary_rc) is not int:
        raise VerificationFailure(
            "BAD-FIELD-CANARY-RC",
            f"canary.rc is {canary_rc!r}; expected an integer, not a JSON "
            "boolean, string, or null")
    if canary_rc != 0:
        raise VerificationFailure("CANARY-RC", f"canary rc is {canary_rc}")
    # Mirror of the runner's write-time token scan: a canary summary that
    # reports deselection or errors narrows the selection, and only this
    # re-check sees it -- a deselection leaves the file collected, so the
    # file-set comparisons stay equal.
    canary_summary_line = canary["canary"]["summary_line"]
    if ("deselected" in canary_summary_line
            or re.search(r"\berrors?\b", canary_summary_line)):
        raise VerificationFailure(
            "CANARY-DESELECTED",
            f"canary summary_line {canary_summary_line!r} reports "
            "deselection or errors; the serial canary must collect the "
            "full selection")
    run_rc = summary["run"].get("rc")
    if type(run_rc) is not int:
        raise VerificationFailure(
            "BAD-FIELD-RUN-RC",
            f"run.rc is {run_rc!r}; expected an integer, not a JSON "
            "boolean, string, or null")
    if run_rc != 0:
        raise VerificationFailure("RUN-RC", f"run rc is {run_rc}")
    # Exit status is read BEFORE the deselected null-check: a non-zero exit
    # reports EXITSTATUS, and the exit-0 late-worker-loss case (null fields)
    # reports BAD-FIELD-DESELECTED. Both orders fail closed.
    if _require_record_int(record, "exitstatus") != 0:
        raise VerificationFailure("EXITSTATUS", f"record exitstatus is {record['exitstatus']}")
    deselected = _record_outcome_int(record, "deselected")
    for key in ("failed", "errors", "deselected"):
        # Type first, then value (the rc checks' rule): JSON false equals 0
        # in Python, so an untyped comparison let false pass as a clean zero
        # here and refuse only later at the outcome-summary check under the
        # same condition name but a distant site.
        run_value = summary["run"].get(key)
        if not isinstance(run_value, int) or isinstance(run_value, bool):
            raise VerificationFailure(
                f"BAD-FIELD-RUN-{key.upper()}",
                f"run.{key} is {run_value!r}; expected an integer, not a "
                "JSON boolean, string, or null")
        if run_value != 0:
            raise VerificationFailure(
                f"RUN-{key.upper()}", f"run.{key} is {run_value!r}; expected 0")
        if _record_outcome_int(record, key) != 0:
            raise VerificationFailure(
                f"RECORD-{key.upper()}", f"record.{key} is {record[key]!r}; expected 0")
    before = _require_record_int(record, "items_before_modifyitems")
    after = _require_record_int(record, "items_after_modifyitems")
    collected = _require_record_int(record, "collected")
    if after != collected or after + deselected != before:
        raise VerificationFailure(
            "COLLECTION-HOOK-NARROWING",
            f"before={before}, after={after}, deselected={deselected}, collected={collected}")


def _require_node_identity(canary: dict, summary: dict, record: dict,
                           canary_summary: dict) -> None:
    """The canary's node IDs are the corpus; the run's terminal set equals it.

    run.collected is additionally re-derived from the run's persisted header
    line (RUN-COLLECTED-HEADER), so the count carries its printed provenance
    rather than resting on the cross-artifact equalities alone.

    SCOPING (honest blind spot): this binding detects ASYMMETRIC divergence
    only — a repo-side pytest_collection_modifyitems hook dropping the SAME
    items from both the serial canary and the parallel run stays
    self-consistent by construction here. That symmetric blind spot is
    shared with the required full lane's before/after identity, and this
    lane remains advisory: it never certifies a merge.
    """
    unresolvable = canary["canary"]["unresolvable_node_id_bases"]
    # Type first, then emptiness: a truthiness-only guard let a falsy
    # non-list ("", 0, false) read as the honest all-accounted-for case,
    # against the module's rule that absent or malformed evidence fails.
    if (not isinstance(unresolvable, list)
            or any(not isinstance(base, str) or not base
                   for base in unresolvable)):
        raise VerificationFailure(
            "BAD-FIELD-CANARY-UNRESOLVED-BASES",
            f"canary.unresolvable_node_id_bases is {unresolvable!r}; expected "
            "a list of non-empty file-path strings, possibly empty")
    if unresolvable:
        raise VerificationFailure(
            "CANARY-UNRESOLVED-BASES",
            f"canary.unresolvable_node_id_bases is {unresolvable!r}; the "
            "canary must account for every file it collected")
    canary_items = _positive_int(
        canary["canary"], "collected_items", "CANARY-COLLECTED", "canary")
    run_collected = _positive_int(summary["run"], "collected", "RUN-COLLECTED", "run")
    # The count above is only as good as its provenance: re-derive it from
    # the header line the run itself printed, with the writer's own parse
    # rule (the imported regex). A count inferred from the outcome sum, or
    # tampered after the fact, moves with every cross-artifact check; the
    # stored header raises the bar -- it catches the demoted-everywhere
    # tamper the tests pin -- but it is not tamper-evident: a complete
    # forgery edits it alongside the rest.
    header = summary["run"].get("collected_header")
    if not isinstance(header, str) or not header:
        raise VerificationFailure(
            "BAD-FIELD-RUN-COLLECTED-HEADER",
            f"run.collected_header is {header!r}; expected the captured "
            "start-of-run header line")
    header_match = _ITEMS_LINE_RE.search(header)
    if header_match is None:
        raise VerificationFailure(
            "RUN-COLLECTED-HEADER",
            f"run.collected_header {header!r} matches no known header shape "
            "(expected 'collected N items' or 'N workers [M items]')")
    # The header's FORM must match the command's shape: a parallel command
    # (-n --dist loadfile) is distributed by xdist and prints the workers
    # form; a serial command prints pytest's collected form. A header of the
    # wrong form evidences a different run than the command recorded.
    # _require_commands has already bound run.command to the rebuilt argv.
    # Coupling note: parallel-ness is read from the command's own workers
    # flag element, the same marker build_argv emits. If build_argv's
    # parallel marker ever changes, this line must change with it -- and it
    # fails in the false-red direction: a changed marker reads every run as
    # serial and refuses the workers-form header, never silently green.
    is_parallel = "-n" in summary["run"]["command"]
    workers_form = re.search(r"\d+ workers \[\d+ items?\]", header) is not None
    if is_parallel != workers_form:
        raise VerificationFailure(
            "RUN-COLLECTED-HEADER-FORM",
            f"run.collected_header {header!r} does not match the run "
            f"command's shape: a {'parallel' if is_parallel else 'serial'} "
            f"command requires the "
            f"{'workers' if is_parallel else 'collected'} form")
    header_count = int(header_match.group(1) or header_match.group(2))
    if header_count != run_collected:
        raise VerificationFailure(
            "RUN-COLLECTED-HEADER",
            f"run.collected ({run_collected}) disagrees with the count "
            f"re-derived from run.collected_header ({header_count}: "
            f"{header!r})")
    record_collected = _require_record_int(record, "collected")
    if record_collected <= 0:
        raise VerificationFailure("RECORD-COLLECTED", "record collected must be positive")
    if canary_summary["collected"] != canary_items:
        raise VerificationFailure(
            "CANARY-COLLECTED",
            f"canary summary collected {canary_summary['collected']} != {canary_items}")
    if not canary_items == run_collected == record_collected:
        raise VerificationFailure(
            "COLLECTED-COUNT-MISMATCH",
            f"canary/run/record collected counts are {canary_items}/"
            f"{run_collected}/{record_collected}")
    node_ids = canary["canary"]["collected_node_ids"]
    if (not isinstance(node_ids, list)
            or any(not isinstance(node_id, str) or not node_id for node_id in node_ids)
            or node_ids != sorted(node_ids)
            or len(set(node_ids)) != len(node_ids)
            or len(node_ids) != canary_items):
        raise VerificationFailure(
            "CANARY-NODE-IDS",
            "collected_node_ids must be sorted, unique, non-empty strings "
            "whose length equals collected_items")
    terminal = record["terminal_node_ids"]
    if (not isinstance(terminal, list)
            or any(not isinstance(node_id, str) or not node_id for node_id in terminal)
            or len(set(terminal)) != len(terminal)
            or len(terminal) != record_collected):
        raise VerificationFailure(
            "TERMINAL-SET",
            "terminal_node_ids must be unique, non-empty strings whose length "
            "equals record collected")
    missing = sorted(set(node_ids) - set(terminal))
    extra = sorted(set(terminal) - set(node_ids))
    if missing or extra:
        raise VerificationFailure(
            "NODE-ID-SET-MISMATCH",
            f"canary/run node-ID sets differ: missing={missing} extra={extra}")


def _require_outcomes(summary: dict, record: dict, run_summary: dict,
                      record_summary: dict) -> None:
    run_counts = {key: _outcome_int(summary["run"], key, "run") for key in _OUTCOME_KEYS}
    record_counts = {key: _record_outcome_int(record, key) for key in _OUTCOME_KEYS}
    for key in _OUTCOME_KEYS:
        if run_summary[key] != run_counts[key]:
            raise VerificationFailure(
                "RUN-SUMMARY-OUTCOME-MISMATCH",
                f"run summary {key}={run_summary[key]} != run field {run_counts[key]}")
        if record_summary[key] != record_counts[key]:
            raise VerificationFailure(
                "RECORD-SUMMARY-OUTCOME-MISMATCH",
                f"record summary {key}={record_summary[key]} != record field {record_counts[key]}")
        if run_counts[key] != record_counts[key]:
            raise VerificationFailure(
                "OUTCOME-MISMATCH",
                f"run/record {key} differ: {run_counts[key]} != {record_counts[key]}")
    collection_skips = _require_record_int(record, "skipped_at_collection")
    if not 0 <= collection_skips <= record_counts["skipped"]:
        raise VerificationFailure(
            "BAD-FIELD-SKIPPED_AT_COLLECTION",
            f"skipped_at_collection={collection_skips}, skipped={record_counts['skipped']}")
    # Counts are report events, not mutually exclusive node categories: a
    # fixture can skip during teardown after its test passed. Every collected
    # node needs a non-skip outcome or a runtest skip, and an extra non-skip
    # outcome cannot belong to any collected node. Exact terminal-node set
    # equality above remains the per-node completeness proof.
    non_skip_outcomes = sum(record_counts[key] for key in _OUTCOME_KEYS
                            if key not in {"skipped", "deselected"})
    runtest_skips = record_counts["skipped"] - collection_skips
    covered = non_skip_outcomes + runtest_skips
    if non_skip_outcomes > record["collected"] or covered < record["collected"]:
        raise VerificationFailure(
            "ACCOUNTING",
            f"outcome coverage non_skip={non_skip_outcomes}, "
            f"with_skips={covered}, collected={record['collected']}")
    sites = _require_skip_sites(record)
    if sum(site["count"] for site in sites) != record_counts["skipped"]:
        raise VerificationFailure(
            "SKIP-SITES-INCOMPLETE",
            f"skip_sites total {sum(site['count'] for site in sites)} != "
            f"skipped {record_counts['skipped']}")


def _skip_advisory(record_path: str) -> None:
    """Compare structurally valid skip sites with the full allowlist; never fail."""
    try:
        record = json.loads(Path(record_path).read_text(encoding="utf-8"))
        problems = skip_site_problems(
            record["skip_sites"], load_skip_allowlist(SKIP_ALLOWLIST))
    # json.JSONDecodeError is a ValueError subclass; ValueError covers it.
    except (OSError, ValueError, KeyError, TypeError, RunFailure) as exc:
        print(f"SKIP-ADVISORY: skip sites not compared ({exc})", file=sys.stderr)
        return
    for condition, detail in problems:
        print(f"SKIP-ADVISORY {condition}: {detail}. The required full-suite "
              "gate will refuse this; add the allowlist entry in the commit "
              "that adds the skip.", file=sys.stderr)
    if not problems:
        print("SKIP-ADVISORY-OK every skip site is in the allowlist")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify fast-suite evidence.")
    parser.add_argument("--summary", required=True)
    parser.add_argument("--canary", required=True)
    parser.add_argument("--run-record", required=True,
                        help="schema-v3 in-band record from this fast run")
    parser.add_argument("--repo-root", default=None)
    parser.add_argument("--manifest", default=None)
    parser.add_argument("--base-sha", default=None,
                        help="independent PR base SHA; falls back to BASE_SHA")
    args = parser.parse_args(argv)
    independent_base = (args.base_sha or os.environ.get("BASE_SHA") or "").strip()
    repo_root = (Path(args.repo_root).resolve() if args.repo_root
                 else Path(__file__).resolve().parent.parent)
    plugin_root = repo_root / "pact-plugin"
    manifest_path = (Path(args.manifest) if args.manifest
                     else repo_root / "scripts" / "fast_suite_exclusions.json")
    try:
        canary = _load_artifact(Path(args.canary), "canary")
        summary = _load_artifact(Path(args.summary), "run")
        record = _load_record(Path(args.run_record), "RECORD-ABSENT")
        canary_summary, run_summary, record_summary = _require_artifact_shape(
            canary, summary, record)
        if not independent_base:
            raise VerificationFailure(
                "BASE-SHA-MISSING", "no independent base SHA was supplied")
        for label, artifact in (("canary", canary), ("run", summary)):
            if artifact["base_sha"] != independent_base:
                raise VerificationFailure(
                    "BASE-SHA-MISMATCH",
                    f"{label} base_sha {artifact['base_sha']!r} != {independent_base!r}")
        try:
            manifest = load_manifest(
                manifest_path, plugin_root=plugin_root, repo_root=repo_root)
        except ManifestError as exc:
            raise VerificationFailure(
                "MANIFEST-INVALID", f"{manifest_path}: " + "; ".join(exc.errors)) from exc
        recomputed, _, _ = select_for_change(repo_root, manifest, independent_base)
        _require_commands(canary, summary, recomputed, plugin_root)
        _require_identity(canary, summary, record)
        expected = sorted(recomputed.included)
        if not expected:
            raise VerificationFailure("EMPTY-EXPECTED", "the recomputed expected set is empty")
        collected_files = canary["canary"]["collected_files"]
        if not collected_files:
            raise VerificationFailure("EMPTY-COLLECTED", "the canary collected no files")
        _set_difference(expected, canary["canary"]["expected_files"],
                        "EXPECTED-SET-MISMATCH", "canary.expected_files")
        _set_difference(expected, collected_files,
                        "COLLECTED-SET-MISMATCH", "canary.collected_files")
        _require_canary_delta_empty(canary)
        _require_selection_identity(canary, summary, recomputed)
        manifest_sha = _sha256_file(manifest_path)
        expected_manifest_path = (
            str(manifest_path.relative_to(repo_root))
            if manifest_path.is_relative_to(repo_root) else str(manifest_path))
        for label, artifact in (("canary", canary), ("run", summary)):
            if artifact["manifest"].get("path") != expected_manifest_path:
                raise VerificationFailure(
                    "MANIFEST-PATH-MISMATCH",
                    f"{label} manifest path differs from the current manifest")
            if artifact["manifest"].get("sha256") != manifest_sha:
                raise VerificationFailure(
                    "MANIFEST-DRIFT", f"{label} manifest hash differs from the current manifest")
        _require_clean_exits_and_collection_identity(canary, summary, record)
        _require_node_identity(canary, summary, record, canary_summary)
        _require_outcomes(summary, record, run_summary, record_summary)
        identity = len(recomputed.discovered) - len(recomputed.excluded)
        if len(recomputed.included) != identity:
            raise VerificationFailure(
                "SELECTION-ARITHMETIC",
                f"included {len(recomputed.included)} != discovered "
                f"{len(recomputed.discovered)} - excluded {len(recomputed.excluded)}")
    except (VerificationFailure, RunFailure) as failure:
        print(f"VERIFY-FAILURE {failure.condition}: {failure.detail}", file=sys.stderr)
        # The advisory follows the failure line on the same stream, so a
        # red-lane author keeps the allowlist hint while masking stays
        # impossible: the advisory can inform a verdict, never flip one.
        _skip_advisory(args.run_record)
        return 1
    _skip_advisory(args.run_record)
    print(f"VERIFY-OK expected={len(expected)} collected={len(collected_files)} "
          f"status={recomputed.status} select_all={recomputed.select_all_reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
