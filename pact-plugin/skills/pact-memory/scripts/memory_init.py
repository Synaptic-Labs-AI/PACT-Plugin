"""
PACT Memory Lazy Initialization Module

Location: pact-plugin/skills/pact-memory/scripts/memory_init.py

Summary: Provides lazy initialization for the PACT memory system. Instead of
running at session start (which penalizes non-memory users), initialization
happens on first actual memory operation.

Handles:
1. Auto-installing dependencies (pysqlite3, sqlite-vec, model2vec)
2. Migrating embeddings when dimension changes (e.g., backend switch)
3. Catch-up embedding for memories that failed embedding at save time

Used by:
- memory_api.py: Calls ensure_memory_ready() before database operations
- Can be called directly for explicit initialization

Thread-safety: Uses threading.Lock for the session-scoped initialization flag.
"""

from __future__ import annotations

import atexit
import glob
import hashlib
import logging
import os
import re
import uuid
import struct
import subprocess
import sys
import threading
from pathlib import Path

# Mirror of the canonical interpreter-resolution block in
# pact-plugin/tests/helpers.py; correct it there first.
# The interpreter that launched this process, made absolute ONCE. Captured at
# import: a call-time resolution
# would resolve a relative sys.executable (relative PATH entry) against
# whatever directory a chdir'ing caller left behind. An already-absolute
# spelling passes through BYTE-IDENTICALLY; a relative one resolves its
# DIRECTORY physically with os.path.realpath and keeps the basename, so the
# interpreter NAME is preserved. Physical resolution is required, not
# cosmetic: the kernel follows a symlink before `..`, so a lexical abspath
# would name a file that does not exist when `..` crosses one. The environment
# is not always preserved: a directory-symlink PATH entry resolves physically
# into the venv, so the child may enter the venv environment even though the
# parent did not.
#
# A broken sys.executable does NOT raise here: an embedded-CPython host can
# have an empty or non-string value and still import the memory stack. The
# refusal is LAZY, at the install site, so reads and writes keep working when
# no pip child would ever run.
# A bare name (`os.path.dirname` empty) is refused too: it would name
# `<cwd>/<name>`, and a value containing NUL is refused whatever its
# spelling: an ABSOLUTE NUL passes os.path.isabs and would be stored, then
# raise at launch. A relative spelling that passes the component check but
# resolves to a path that does not exist (for example whose directory was
# removed) leaves the capture None, refused at the install site, and a
# genuine OSError from the resolution itself is caught the same way; a NUL
# never reaches either because the component check refuses it first.
try:
    _resolved_python: str | None = (
        None
        if (not isinstance(sys.executable, str) or not sys.executable
            or not os.path.dirname(sys.executable)
            or "\x00" in sys.executable)
        else (
            sys.executable
            if os.path.isabs(sys.executable)
            else os.path.join(
                os.path.realpath(os.path.dirname(sys.executable)),
                os.path.basename(sys.executable),
            )
        )
    )
    if (_resolved_python is not None
            and not os.path.isabs(sys.executable)
            and not os.path.exists(_resolved_python)):
        _resolved_python = None
    _ABSOLUTE_PYTHON = _resolved_python
except (OSError, ValueError, TypeError):
    _ABSOLUTE_PYTHON = None

# Configure logging
logger = logging.getLogger(__name__)

# Session-scoped initialization state
# Two state mechanisms exist:
# 1. _initialized (in-memory): Controls overall lazy init, reset per process
# 2. Session marker file (in _get_embedding_attempted_path): Controls maybe_embed_pending()
#    specifically, persists across process restarts within the same session
_init_lock = threading.Lock()
_initialized = False
# The stores (resolved paths, `_store_key`) whose embedding migration a read
# postponed: initialization ran inside a read scope and skipped it. The first
# call outside a read scope ON THAT STORE runs it.
_migration_deferred: "set[str]" = set()
# The stores whose embedding catch-up a read postponed because it could not do
# its work there (no vector table, or a migration due). The first call outside
# a read scope on that store runs it after the migration. A postponed sweep
# does not touch the session marker, so the marker is not spent.
_catchup_deferred: "set[str]" = set()

# (store, read scope) pairs whose read-time catch-up already ran in this
# process: a later read with another scope (after a by-id `get`, whose scope
# is empty, for one) still runs its own.
_read_caught_up: "set[tuple]" = set()

# Outcome of this session's embedding catch-up, kept so a STATUS READER can see
# it. `_ensure_ready()` discards `ensure_memory_ready()`'s return value, and an
# ignored return is syntactically indistinguishable from a call made for its
# side effects -- which is why the sweep's reason reached no consumer despite
# being carried correctly at every hop below this one. Session-scoped, mirroring
# `_initialized`, because the catch-up itself runs at most once per session.
_last_catchup_result: "dict | None" = None

# The full outcome of this session's initialization, kept for a STATUS READER
# for the same reason as `_last_catchup_result`: `_ensure_ready()` discards
# `ensure_memory_ready()`'s return value, and the dependency refusal in
# particular is deliberately silent on stderr and carries nothing in `failed`,
# so without this channel a host that cannot install is invisible. Written
# once on the real initialization path; the fast-path return does NOT overwrite
# it, or a second call in the same session would erase the recorded refusal.
_last_ready_result: "dict | None" = None


# Values of `CI` that mean "NOT running under CI" even though the variable is
# SET. A bare `os.environ.get('CI')` treats every one of these as CI, because a
# non-empty string is truthy — so `CI=false` took the CI branch and skipped the
# install it was meant to permit. Pinned as an explicit set so the intent is
# readable at the call site instead of resting on a truthiness accident.
_CI_FALSY_VALUES = frozenset({'', '0', 'false', 'no'})


def _ci_is_declared() -> bool:
    """
    Report whether the environment declares that this is a CI run.

    Absent, empty, `0`, `false` and `no` all mean NOT CI, in any letter case and
    ignoring surrounding whitespace. Every other value means CI.

    Returns:
        True when the run is under CI, False otherwise.
    """
    return os.environ.get('CI', '').strip().lower() not in _CI_FALSY_VALUES


def check_and_install_dependencies() -> dict:
    """
    Check for pact-memory dependencies and auto-install if missing.

    Returns:
        dict with status, installed, and failed packages. A host that needs an
        install but whose ``sys.executable`` has no absolute form gets
        ``{'status': 'error', 'installed': [], 'failed': [], 'error': ...}``:
        the refusal is programmatic only, because the ``failed`` channel is
        logged to stderr and would break the CLI's structured-JSON contract.
    """
    packages = [
        ('pysqlite3', 'pysqlite3'),  # CRITICAL: enables SQLite extension loading
        ('sqlite-vec', 'sqlite_vec'),
        ('model2vec', 'model2vec'),  # Embedding backend
    ]

    missing = []
    installed = []
    failed = []

    # Check what's missing
    for pip_name, import_name in packages:
        try:
            __import__(import_name)
        except ImportError:
            missing.append(pip_name)

    if not missing:
        return {'status': 'ok', 'installed': [], 'failed': []}

    # CI declares these packages up front (see the workflow's DEPENDENCY SET),
    # so reaching here under CI means that list and the one above have drifted
    # apart. Report it and skip, rather than install mid-run: a test-time
    # `pip install` reaches the network, mutates the environment the suite is
    # measuring, and lands AFTER collection-time availability checks have
    # already skipped their tests — so the suite silently runs fewer tests than
    # it reports.
    #
    # `failed` stays EMPTY on purpose: nothing was attempted. That means
    # ensure_memory_ready's "Failed to install" branch does NOT fire, and the
    # `skipped` key below has no production consumer — so if this branch did not
    # emit here, the drift it exists to detect would be reported NOWHERE.
    #
    # THIS BRANCH IS DELIBERATELY SILENT, and that is a measured decision rather
    # than the oversight it looks like. Do not "fix" it by adding a log line.
    #
    # The DOMINANT caller of this function is not the pytest process: it is a
    # CLI SUBPROCESS (scripts/cli.py invoked via subprocess.run by the CLI
    # tests). On that path the CLI's STDERR IS A STRUCTURED JSON CONTRACT — the
    # tests do `json.loads(result.stderr)` and read `ok`/`error` out of it. Any
    # free text written there corrupts the parse. Measured, drift forced, same
    # suite, one variable changed at a time:
    #     no emission at all ................ 154 passed
    #     print(file=sys.stderr) ............ 15 failed
    #     logger.warning (lastResort→stderr)  15 failed
    #     warnings.warn (default→stderr) .... 15 failed
    # All three reach stderr, so all three break the contract identically. There
    # is no in-process emission that is both visible here and safe.
    #
    # And visibility does not survive the process boundary anyway: a warning
    # raised in a subprocess never reaches pytest's warnings summary, which only
    # collects warnings raised in the pytest process.
    #
    # So drift is detected STATICALLY instead, by the package-list/workflow
    # parity test in tests/test_memory_init.py. A failing test is both louder
    # than any log line and immune to capture, to the process boundary, and to
    # the `-r` flag. `status` and `skipped` below remain the programmatic signal
    # for any caller that wants to inspect the result.
    if _ci_is_declared():
        return {'status': 'skipped_ci', 'installed': [], 'failed': [],
                'skipped': list(missing)}

    # Lazy refusal: only a host that actually needs an install and cannot
    # name an absolute interpreter is refused; importing the module and
    # reading/writing memory stay possible without one.
    if _ABSOLUTE_PYTHON is None:
        return {
            'status': 'error',
            'installed': [],
            # The refusal stays OUT of the failed channel: ensure_memory_ready
            # logs that channel to stderr ("Failed to install: ..."), and this
            # module's stderr stays quiet -- the CI-drift branch above is
            # silent for the same measured reason. `status` and `error` carry
            # the refusal to programmatic callers; `failed` stays empty, as on
            # the branch that attempted nothing.
            'failed': [],
            'error': (
                "cannot install memory dependencies: sys.executable is "
                f"{sys.executable!r}, which has no absolute form"),
        }

    # Attempt installation
    for pkg in missing:
        try:
            result = subprocess.run(
                [_ABSOLUTE_PYTHON, '-m', 'pip', 'install', '-q', pkg],
                capture_output=True,
                timeout=60
            )
            if result.returncode == 0:
                installed.append(pkg)
            else:
                failed.append(pkg)
        except subprocess.TimeoutExpired:
            failed.append(f"{pkg} (timeout)")
        except Exception as e:
            failed.append(f"{pkg} ({str(e)[:20]})")

    status = 'ok' if not failed else ('partial' if installed else 'failed')
    return {'status': status, 'installed': installed, 'failed': failed}


_DECLARED_DIMENSION = re.compile(r"\bembedding\s+float\[(\d+)\]", re.IGNORECASE)


def _stored_vector_dimension(conn) -> "tuple[bool, int | None]":
    """Whether `conn`'s store has a vector table, and its dimension.

    The dimension is the one the table's own definition declares, so an empty
    table left at an older dimension reads as that dimension rather than as
    "nothing stored". Without a declaration this can parse, it is the size of
    one stored vector; with neither, None, which callers treat as a migration
    being due. sqlite-vec must be loaded on `conn`. Reads only."""
    found = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='vec_memories'"
    ).fetchone()
    if found is None:
        return False, None
    declared = _DECLARED_DIMENSION.search(found[0] or "")
    if declared:
        return True, int(declared[1])
    row = conn.execute("SELECT embedding FROM vec_memories LIMIT 1").fetchone()
    return True, (None if row is None else len(row[0]) // 4)  # 4 bytes per float


def _read_can_catch_up() -> bool:
    """Whether the embedding catch-up can do its work inside a read scope.

    Under the read scope no vector table is created and no migration runs, so
    the catch-up can only add vectors to a table that already exists at the
    current dimension. With no table, or with a migration due (a table declared
    at another dimension, empty or not, or one whose dimension cannot be read),
    it is postponed to the first call outside the scope. A store this cannot inspect is
    postponed too, which writes nothing. Without sqlite-vec the catch-up writes
    nothing and reports why, so it runs; so it does when sqlite-vec is installed
    but will not load and a vector table exists, since its query then fails the
    same way and reports that.
    """
    try:
        import sqlite_vec  # noqa: F401  # availability probe
        from .database import get_connection, load_sqlite_vec
        from .embeddings import EMBEDDING_DIM
    except ImportError:
        return True
    try:
        conn = get_connection()
    except Exception:  # noqa: BLE001
        return False
    try:
        try:
            load_sqlite_vec(conn)
        except Exception:  # noqa: BLE001
            return conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'vec_memories'"
            ).fetchone() is not None
        exists, dim = _stored_vector_dimension(conn)
    except Exception:  # noqa: BLE001
        return False
    finally:
        conn.close()
    return exists and dim == EMBEDDING_DIM


def maybe_migrate_embeddings() -> dict:
    """
    Check if embeddings need migration due to dimension change.

    When switching embedding backends, dimensions may change (e.g., 384->256).
    This function:
    1. Detects dimension mismatch
    2. Drops the old vector table
    3. Re-embeds all existing memories

    Returns:
        dict with status and message
    """
    result = {"status": "ok", "message": None}

    try:
        # Import required modules - we're inside the scripts package now
        try:
            import pysqlite3 as sqlite3  # noqa: F401  # availability probe: absence must route to skipped_deps
            import sqlite_vec  # noqa: F401  # availability probe: absence must route to skipped_deps
            from .database import get_connection, load_sqlite_vec
            from .embeddings import get_embedding_service, generate_embedding_text, EMBEDDING_DIM
        except ImportError:
            # Distinct status to differentiate from "nothing to migrate"
            return {"status": "skipped_deps", "message": "Dependencies not available"}

        # Get expected dimension
        expected_dim = EMBEDDING_DIM

        # Connect to database
        conn = get_connection()
        load_sqlite_vec(conn)

        # The table's dimension (`_stored_vector_dimension`): the one its
        # definition declares, else one stored vector's size. The value itself
        # is needed for the diagnostic message below.
        try:
            exists, actual_dim = _stored_vector_dimension(conn)
        except Exception:
            conn.close()
            return result
        if not exists or actual_dim == expected_dim:
            conn.close()
            return result  # No table, or one at the current dimension

        # Dimension mismatch detected - need to migrate
        result["status"] = "migrating"
        result["message"] = f"Migrating embeddings: {actual_dim or 'unknown'}-dim -> {expected_dim}-dim"

        # Drop old table
        conn.execute("DROP TABLE IF EXISTS vec_memories")
        conn.commit()

        # Recreate with new dimension
        conn.execute(f"""
            CREATE VIRTUAL TABLE IF NOT EXISTS vec_memories USING vec0(
                memory_id TEXT PRIMARY KEY,
                project_id TEXT PARTITION KEY,
                embedding float[{expected_dim}]
            )
        """)
        conn.commit()

        # Re-embed all memories using SELECT * to capture all fields (including CT fields)
        service = get_embedding_service()
        rows = conn.execute("SELECT * FROM memories").fetchall()

        success = 0
        for row in rows:
            # Bound before the try so the handler below can always name the row.
            # Assigning it inside meant a failure on the two lines that follow
            # left it unbound, so the handler raised NameError instead of
            # logging — masking the real error and killing the `continue`, which
            # turned one bad row into the loss of the whole sweep.
            mem_id = None
            try:
                memory_dict = dict(row)
                mem_id = memory_dict["id"]
                embed_text = generate_embedding_text(memory_dict)
                embedding = service.generate(embed_text)

                if embedding:
                    embedding_blob = struct.pack(f'{len(embedding)}f', *embedding)
                    conn.execute(
                        "INSERT OR REPLACE INTO vec_memories(memory_id, project_id, embedding) VALUES (?, ?, ?)",
                        (mem_id, memory_dict.get("project_id"), embedding_blob)
                    )
                    success += 1
            except Exception as e:
                logger.debug(f"Failed to re-embed memory {mem_id}: {e}")
                continue

        conn.commit()
        conn.close()

        result["status"] = "ok"
        result["message"] = f"Migrated {success}/{len(rows)} embeddings to {expected_dim}-dim"
        return result

    except Exception as e:
        result["status"] = "error"
        result["message"] = str(e)[:50]
        return result


# Dual import: relative (when loaded as package) vs absolute (when tests add scripts/ to sys.path)
try:
    from .pact_session import get_session_id_from_context_file
except ImportError:
    from pact_session import get_session_id_from_context_file
try:
    from .config import catchup_projects_bound, read_only_scope_active, resolve_db_path
except ImportError:
    from config import catchup_projects_bound, read_only_scope_active, resolve_db_path


def _store_key() -> str:
    """The store this call is bound to, resolved, as the postponement key."""
    return os.path.realpath(resolve_db_path())


# Fallback marker name for when the session id cannot be resolved. Process-
# unique, and stable for the life of the process so it still suppresses a retry
# after a sweep raises.
#
# A shared constant here would be fail-OPEN: every unresolved process would land
# on one machine-wide name, so the first sweep to finish would suppress recovery
# for every later session permanently. A process-unique name is fail-SAFE — the
# worst case is that a sweep runs more than once.
_PROCESS_MARKER_TOKEN = f"process-{os.getpid()}-{uuid.uuid4().hex[:8]}"

# Where the session markers live. A test harness relocates them with this
# variable, read once at import, as it relocates the store
# (`config.MEMORY_DIR_ENV`); production leaves it unset. It stays in shipped
# code because the CLI tests run this module in child processes, which a
# test-side patch cannot reach and an environment variable does; set, it only
# moves the markers to another directory.
MARKER_DIR_ENV = "PACT_TEST_MARKER_DIR"


def _marker_dir(value: str | None) -> Path:
    """The marker directory for the variable's `value`: that path when it is
    absolute, else `/tmp`. Markers are created and unlinked by pattern in this
    directory, so a relative value, which would follow the process's working
    directory, is read as unset.

    NOT REFUSED, unlike a relative `config.MEMORY_DIR_ENV`: that variable
    falls back to the user's store, which a test must never open, so it
    raises. This one falls back to the directory production always uses,
    where a marker only records that one session's catch-up ran, and it is
    read at import, where raising would fail every importer."""
    if value and os.path.isabs(value):
        return Path(value)
    return Path("/tmp")


_MARKER_DIR = _marker_dir(os.environ.get(MARKER_DIR_ENV))

# Upper bound for the session-derived part of the /tmp marker filename. 64
# keeps the whole name far below NAME_MAX (255 on the usual filesystems) while
# leaving room for the hash suffix used when the slug is longer.
_MAX_MARKER_SLUG_CHARS = 64


def _remove_process_marker() -> None:
    """Delete this process's own fallback marker as the process exits.

    The fallback marker's ONLY remaining job is to suppress a retry within the
    process that created it, so its useful life ends when that process does.
    Left behind it is pure litter: no other process can ever match the token,
    and every CLI invocation is a fresh process.

    Scoped to the process-unique token alone. A session-scoped marker MUST
    survive process exit -- suppressing the sweep across the calls of one
    session is the whole point of it -- so this must never touch that path.
    Rebuild the path from the token here rather than calling
    _get_embedding_attempted_path(): that helper returns whichever path this
    process resolved, so reusing it would delete a session-scoped marker.

    BEST EFFORT. A process killed by a signal, or exiting through os._exit,
    never runs atexit handlers and leaves its marker behind. Those markers are
    empty and unmatchable rather than harmful, so nothing recovers them.
    """
    base = _MARKER_DIR / f"pact_embedding_attempted_{_PROCESS_MARKER_TOKEN}"
    # BY NAME, not by listing: this runs at the exit of every process that
    # imported the module, and the directory is `/tmp` in production. Only
    # this process can have written a marker under its own token, so the
    # read-attempt markers it recorded are all there are.
    for marker in (base, *sorted(_process_read_markers)):
        try:
            os.unlink(marker)
        except OSError:  # absent included: there is nothing to remove
            pass


# The read-attempt markers this process wrote under its own fallback token,
# for `_remove_process_marker`.
_process_read_markers: set = set()


def _unlink_marker(base: Path) -> None:
    """Remove the attempt marker `base` and every read-attempt marker beside
    it (`_read_attempt_path`, one per read scope). Raises what unlink raises.

    It lists the marker directory, because another process of the same
    session may have written a read-attempt marker; only an explicit clear
    calls it, never the exit hook."""
    base.unlink(missing_ok=True)
    # EXACTLY `_read_attempt_path`'s names: a looser `<name>_read_*` glob also
    # matches another session's marker whose id starts with `<id>_read_`.
    own = re.compile(re.escape(base.name) + r"_read_[0-9a-f]{%d}" % _READ_DIGEST_LENGTH)
    for read_marker in base.parent.glob(f"{glob.escape(base.name)}_read_*"):
        if own.fullmatch(read_marker.name):
            read_marker.unlink(missing_ok=True)


# Registered unconditionally: it is a no-op when no fallback marker was created,
# and registering here cannot miss a creation site the way a call-site hook could.
atexit.register(_remove_process_marker)


def _get_embedding_attempted_path() -> Path:
    """Get path to session-scoped embedding attempt marker file.

    The session id is SANITISED, exactly as `_build_session_path` sanitises
    the directory it composes from the same value: it is read from a session
    context file, so it is not this module's own text, and it is about to be
    a path component under /tmp. Path traversal (`../`), a separator, a NUL
    or a control character must not survive into the filename; the shared
    substitution keeps the two surfaces on one rule.

    THE SANITISER FILTERS CHARACTERS, NOT LENGTH, so it is bounded here. The
    regex leaves every ASCII alphanumeric intact, which means a long context
    value composes a filename past the filesystem's NAME_MAX and the first
    `exists()` raises ENAMETOOLONG — out of `ensure_memory_ready` and into
    every memory operation of the process. A bare truncation would make two
    sessions sharing a long prefix share one marker and suppress each
    other's catch-up, so the suffix is a hash of the full slug.
    """
    from shared.pact_context import _UNSAFE_SLUG_CHARS_RE

    session_id = get_session_id_from_context_file() or _PROCESS_MARKER_TOKEN
    slug = _UNSAFE_SLUG_CHARS_RE.sub('_', str(session_id))
    if len(slug) > _MAX_MARKER_SLUG_CHARS:
        digest = hashlib.sha256(slug.encode("utf-8")).hexdigest()[:16]
        slug = f"{slug[:_MAX_MARKER_SLUG_CHARS - 17]}-{digest}"
    return _MARKER_DIR / f"pact_embedding_attempted_{slug}"


# The hex digits of a read-attempt marker's scope digest (`_unlink_marker`).
_READ_DIGEST_LENGTH = 16


def _read_attempt_path(marker_path: Path, scope) -> Path:
    """The marker a read's catch-up writes for this session and `scope` (its
    project ids), beside the session marker, which only a store-wide sweep
    writes. It keeps that marker's predictable name under /tmp on purpose:
    the name holds no secret, and a planted or missing marker only skips or
    repeats one catch-up attempt, as it does for the session marker."""
    digest = hashlib.sha256("\0".join(sorted(scope)).encode("utf-8")).hexdigest()[:_READ_DIGEST_LENGTH]
    return marker_path.with_name(f"{marker_path.name}_read_{digest}")


def maybe_embed_pending() -> dict:
    """
    Check for and process unembedded memories.

    This is a catch-up mechanism for embeddings that failed at save time.

    Features:
    - Session-scoped: Only attempts once per session
    - RAM check: Skips if available RAM is below threshold
    - Fail-fast: Stops on first failure (no retry loops)

    Returns:
        dict with status info (embedded count, skipped reason, etc.)
    """
    result = {"status": "skipped", "message": None}

    # Check if we've already attempted this session, then mark it as attempted
    # (first, to prevent retry on errors). BOTH FILESYSTEM CALLS ARE GUARDED:
    # `exists()` raises OSError for more than a missing file (ENAMETOOLONG,
    # EACCES on a parent, ...), and a marker fault is a reason to skip the
    # sweep, not to fail the caller's memory operation.
    #
    # THE TWO FAILURES ARE REPORTED SEPARATELY. When the PROBE fails, the
    # file may exist and be unreadable; telling the caller creation failed
    # sends them to the wrong remedy (permissions or the path, not a write
    # that was never attempted). Both skip the sweep.
    # A READ'S CATCH-UP IS LIMITED TO ITS SCOPE (`catchup_projects`), so it
    # does not spend the session marker: the store-wide sweep stays due, and
    # `ensure_memory_ready` postpones it to the first call outside the read
    # scope. It honours that marker, and records its own attempt in a marker
    # for the session and that scope (`_read_attempt_path`), so a memory
    # whose embedding keeps failing is tried once per session by reads, not by
    # every read.
    scope = catchup_projects_bound()
    if scope is not None and not scope:
        # AN EMPTY SCOPE (a `get` by full id) EMBEDS NOTHING, so it spends
        # no marker and starts no pass.
        return result
    marker_path = _get_embedding_attempted_path()
    attempt_path = marker_path if scope is None else _read_attempt_path(marker_path, scope)
    try:
        already_attempted = marker_path.exists() or attempt_path.exists()
    except OSError:
        result["message"] = "Could not check session marker"
        return result
    if already_attempted:
        result["message"] = "Already attempted this session"
        return result
    try:
        attempt_path.touch()
    except OSError:
        result["message"] = "Could not create session marker"
        return result
    if scope is not None and _PROCESS_MARKER_TOKEN in marker_path.name:
        _process_read_markers.add(attempt_path)

    try:
        # Import the embedding catch-up function from sibling module
        from .embedding_catchup import embed_pending_memories

        # Process pending embeddings
        embed_result = embed_pending_memories(limit=20)

        if embed_result.get("skipped_ram"):
            result["status"] = "skipped_ram"
            result["message"] = "Low RAM, skipping"
            return result

        processed = embed_result.get("processed", 0)
        if processed > 0:
            result["status"] = "ok"
            result["message"] = f"Embedded {processed} pending memories"
            return result

        if embed_result.get("failed"):
            result["status"] = "partial"
            result["message"] = embed_result.get("error", "Unknown error")
            return result

        # READ THE REASON BEFORE READING THE ABSENCE OF WORK. `processed == 0`
        # with no failure has two causes that mean opposite things: the sweep
        # LOOKED and found nothing, or it COULD NOT LOOK. Reporting `ok` for the
        # second announces that the catch-up succeeded in exactly the degraded
        # state the catch-up exists to repair, which is the defect the sweep's
        # reason channel was added to expose and which nothing yet read.
        unknown = embed_result.get("unembedded_unknown")
        if unknown:
            # `query_failed` is a FAULT and the other two are CONFIGURATION.
            # Both dependencies were present and the query raised anyway, so it
            # is an incident rather than a capability limit; filing it under
            # `degraded` would bury the one reason that warrants attention.
            #
            # The other two are ordinary degraded states, NOT anomalies:
            # `SQLITE_EXTENSIONS_ENABLED` tracks pysqlite3 only, so a process
            # with pysqlite3 and WITHOUT sqlite-vec passes the extensions check,
            # fails to create the vector table (`database._init_vector_table`
            # returns False on that ImportError), and reaches the sweep with the
            # table genuinely absent. That is a configuration, not a defect.
            result["status"] = "error" if unknown == "query_failed" else "degraded"
            result["unembedded_unknown"] = unknown
            result["message"] = (
                "There is no vector table and none can be created here, so no "
                "memory was embedded; this is not a report of zero work."
                if unknown == "vector_table_missing"
                else f"Outstanding embedding work is UNKNOWN ({unknown}) -- the "
                f"sweep could not query the vector table, so this is not a "
                f"report of zero work."
            )
            return result

        # No pending memories to process
        result["status"] = "ok"
        result["message"] = None
        return result

    except Exception as e:
        result["status"] = "error"
        result["message"] = str(e)[:50]
        return result


def _postponed_work_due() -> bool:
    """Whether a migration or a store-wide catch-up a read postponed is due
    on this call's store: each runs on the first call outside a read scope,
    the catch-up whether or not a migration was postponed with it."""
    if not (_migration_deferred or _catchup_deferred) or read_only_scope_active():
        return False
    store = _store_key()
    return store in _migration_deferred or store in _catchup_deferred


def ensure_memory_ready() -> dict:
    """
    Ensure the memory system is fully initialized.

    This is the main entry point for lazy initialization. It runs once per
    session, performing:
    1. Dependency installation (if needed)
    2. Embedding migration (if dimension changed)
    3. Pending embedding catch-up (if any)

    Thread-safe: Multiple calls will only run initialization once.

    Returns:
        dict with initialization results:
            - already_initialized: bool - True if this was a no-op
            - deps: dict - Dependency installation result
            - migration: dict - Migration result
            - embedding: dict - Embedding catch-up result
    """
    global _initialized, _last_catchup_result, _last_ready_result

    # Fast path: already initialized this session, and nothing a read
    # postponed is due on this call's store.
    if _initialized and not _postponed_work_due() and not _read_catchup_due():
        return {"already_initialized": True}

    with _init_lock:
        # Double-check after acquiring lock
        if _initialized:
            store = _store_key()
            if _postponed_work_due():
                deferred: dict = {"already_initialized": True}
                if store in _migration_deferred:
                    _migration_deferred.discard(store)
                    deferred["migration"] = maybe_migrate_embeddings()
                if store in _catchup_deferred:
                    # After the migration, which may have rebuilt the table.
                    _catchup_deferred.discard(store)
                    swept = maybe_embed_pending()
                    # A SKIP IS NOT AN OUTCOME here either: a sweep that skips
                    # looked at nothing, so it does not replace what an
                    # earlier sweep found. It does replace a postponement
                    # (what `_read_catchup` records), which this call has
                    # now taken up.
                    postponed = {"status": "deferred", "message": None}
                    found_earlier = _last_catchup_result not in (None, postponed)
                    if swept.get("status") != "skipped" or not found_earlier:
                        _last_catchup_result = swept
                    deferred["embedding"] = swept
                return deferred
            if _read_catchup_due():
                return {"already_initialized": True, "embedding": _read_catchup()}
            return {"already_initialized": True}

        result = {
            "already_initialized": False,
            "deps": None,
            "migration": None,
            "embedding": None,
        }

        # 1. Check and install dependencies
        deps_result = check_and_install_dependencies()
        result["deps"] = deps_result

        if deps_result.get("installed"):
            logger.info(f"Installed dependencies: {', '.join(deps_result['installed'])}")
        if deps_result.get("failed"):
            logger.warning(f"Failed to install: {', '.join(deps_result['failed'])}")

        # 2. Migrate embeddings if dimension changed. A READ RUNS NO MIGRATION:
        # the migration drops and recreates the vector table, so inside a read
        # scope it waits for the first call outside one.
        if read_only_scope_active():
            _migration_deferred.add(_store_key())
            migration_result = {"status": "deferred", "message": None}
        else:
            migration_result = maybe_migrate_embeddings()
        result["migration"] = migration_result

        if migration_result.get("message"):
            logger.info(f"Migration: {migration_result['message']}")

        # 3. Process any unembedded memories. THE ONE WRITE A READ MAY MAKE:
        # under the read scope the catch-up runs only when a vector table
        # exists at the current dimension, and then it writes vector rows
        # only, for the read's projects: it adds one for a memory not yet
        # embedded, moves one left under another project id to its memory's
        # id with the same stored values, and removes one whose memory is
        # gone. No memory, file or schema changes. Without that
        # table, or with a migration due, it cannot work there, so it is
        # postponed without spending the session marker and runs after the
        # migration on the first call outside the scope. Until then a read's
        # search still returns those memories: with no vector table, search
        # falls back to keyword matching. Running it whenever a table exists
        # matters because search falls back to keywords only when vector search
        # returns nothing, so an unembedded memory beside embedded ones would
        # not be found.
        if read_only_scope_active():
            embedding_result = _read_catchup()
        else:
            embedding_result = maybe_embed_pending()
            # Record it for `get_embedding_catchup_status()`. Assigned here
            # rather than inside `maybe_embed_pending` so there is ONE write
            # site instead of one per early return.
            _last_catchup_result = embedding_result
        result["embedding"] = embedding_result
        # The one write site for `get_memory_init_status()`: `result` carries
        # `deps` (including the interpreter refusal), `migration` and
        # `embedding`. The fast-path returns above are deliberately outside it.
        _last_ready_result = result

        if embedding_result.get("message") and embedding_result.get("status") == "ok":
            logger.info(f"Embedding catch-up: {embedding_result['message']}")

        # Mark as initialized
        _initialized = True
        logger.debug("Memory system initialized")

        return result


def _read_catchup_due() -> bool:
    """Whether this read's scope has a catch-up this process has not run."""
    if not read_only_scope_active():
        return False
    scope = catchup_projects_bound()
    return bool(scope) and (_store_key(), scope) not in _read_caught_up


def _read_catchup() -> dict:
    """The catch-up a read runs for its own scope, or postpones when it
    cannot work in a read (`_read_can_catch_up`). Caller holds `_init_lock`."""
    global _last_catchup_result
    scope = catchup_projects_bound()
    if not _read_can_catch_up():
        _catchup_deferred.add(_store_key())
        # The outcome is recorded too, so a later read of the same scope does
        # not probe again; the store-wide sweep outside a read takes it up.
        if scope:
            _read_caught_up.add((_store_key(), scope))
        # A STATUS READER SEES THE POSTPONEMENT, not an older outcome.
        postponed = {"status": "deferred", "message": None}
        _last_catchup_result = postponed
        return postponed
    swept = maybe_embed_pending()
    # A SKIP IS NOT AN OUTCOME: a read that skips (the session's sweep already
    # ran, an empty scope, a marker fault) looked at nothing, so it does not
    # replace what an earlier sweep found. A status reader keeps that.
    if _last_catchup_result is None or swept.get("status") != "skipped":
        _last_catchup_result = swept
    if scope is not None:
        # A read's scoped catch-up leaves the store-wide sweep due.
        _catchup_deferred.add(_store_key())
    if scope:
        _read_caught_up.add((_store_key(), scope))
    return swept


def get_embedding_catchup_status() -> "dict | None":
    """This session's embedding catch-up outcome, for a status reader.

    None means the catch-up has not run in this process yet; `deferred` means
    the last call postponed it (a read that could not do it). Otherwise the dict
    `maybe_embed_pending()` returned, kept while later catch-ups skip (a skip
    looked at nothing), whose `status` distinguishes a sweep that
    LOOKED and found nothing (`ok`) from one that COULD NOT LOOK (`degraded`, or
    `error` when the query raised despite both dependencies being present).

    READ `status` RATHER THAN INFERRING FROM A COUNT. There is no processed
    count here that means "no outstanding work": zero processed is produced both
    by an empty backlog and by a sweep that could not see the backlog at all,
    and telling those apart is the entire reason this accessor exists.
    """
    return _last_catchup_result


def get_memory_init_status() -> "dict | None":
    """This session's initialization outcome, for a status reader.

    None means initialization has not run in this process yet. Otherwise the
    dict `ensure_memory_ready()` returned: `deps` carries the dependency
    install result, `migration` the embedding migration, and `embedding` the
    catch-up. A host that needs an install but cannot name an absolute
    interpreter reports ``deps.status == 'error'`` with the reason in
    ``deps.error`` and an EMPTY ``deps.failed`` list -- nothing was attempted,
    and the module keeps its stderr quiet.

    READ ``deps.status``, NOT ONLY THE LISTS. The refusal deliberately
    occupies neither ``installed`` nor ``failed``, so an empty pair is
    consistent with success AND with the refusal; the status is what tells
    them apart. This accessor is the production channel that `_ensure_ready()`
    discarding the return value left missing.
    """
    return _last_ready_result


def reset_initialization() -> None:
    """
    Reset the in-memory initialization state.

    Useful for testing or when forcing re-initialization.

    This resets the in-memory flag AND clears the outcomes the status readers
    expose (`get_memory_init_status()` and `get_embedding_catchup_status()`),
    so a status read after the reset returns None until the next
    initialization -- a forced re-run must not leave the previous cycle's
    result readable. It deliberately does not delete the embedding marker:
    the marker path is shared with any real session running on the same
    machine, so deleting it here would reach outside the caller. Call
    clear_embedding_marker() when the marker itself needs removing.
    """
    global _initialized, _last_ready_result, _last_catchup_result
    with _init_lock:
        _initialized = False
        _migration_deferred.clear()
        _catchup_deferred.clear()
        _read_caught_up.clear()
        _last_ready_result = None
        _last_catchup_result = None


def clear_embedding_marker() -> None:
    """
    Delete the embedding attempt marker, and the session's read-attempt
    markers, so maybe_embed_pending() can run again for a write and a read.

    Separated from reset_initialization() so that resetting the in-memory flag
    cannot remove a marker belonging to another process.
    """
    _unlink_marker(_get_embedding_attempted_path())


def is_initialized() -> bool:
    """
    Check if the memory system has been initialized this session.

    Returns:
        True if ensure_memory_ready() has completed, False otherwise.
    """
    return _initialized
