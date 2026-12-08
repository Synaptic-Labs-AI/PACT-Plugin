"""
PACT Memory API

Location: pact-plugin/skills/pact-memory/scripts/memory_api.py

High-level API for the PACT Memory skill providing a clean interface
for saving, searching, and managing memories.

This is the primary entry point for agents and hooks to interact
with the memory system.

Used by:
- SKILL.md: Documents API usage for skill invocation
- Agents: Direct memory operations during PACT phases

Note: Memory initialization is lazy-loaded on first use via memory_init.py,
eliminating startup cost for non-memory users.
"""

from __future__ import annotations

import contextvars
import copy
import errno
import functools
import json
import logging
import os
import shlex
import stat
import struct
import subprocess
import threading
import unicodedata
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, NamedTuple, Optional, Tuple, cast

# Use the same sqlite3 module as database.py for type consistency
try:
    import pysqlite3 as sqlite3
except ImportError:
    import sqlite3

from .config import (
    DERIVED_STORE_ORIGINS,
    catchup_projects,
    get_user_memory_dir,
    home_default_db_path,
    read_only_scope,
    resolve_db_path,
    store_path_origin,
    store_scope,
)
from .database import (
    db_connection,
    create_memory,
    get_memory,
    update_memory,
    delete_memory,
    list_memories,
    load_sqlite_vec,
    ensure_initialized,
    resolve_memory_id_prefix,
    _unusable_identifier,
    MEMORY_ID_LENGTH,
    MIN_PREFIX_LENGTH,
    PrefixTooShortError,
    SQLITE_EXTENSIONS_ENABLED,
    BUCKET_EVIDENCE_KEYS,
    UNKNOWN_NAME,
    checkout_is_same_owner,
    recorded_after,
    common_dir_parent_name,
    origin_url_in_config,
    folded_github_id,
    pre_change_name,
    pre_change_name_of_common,
    validate_identifier_for_write,
    validate_project_id_for_write,
)
from .embeddings import (
    generate_embedding,
    generate_embedding_text
)
from .graph import (
    count_project_file_paths,
    link_memory_to_paths,
    track_file,
    get_files_for_memory
)
from .models import MemoryObject, memory_from_db_row
from . import project_identity
from .project_identity import (
    EMPTY_LISTING,
    UNREADABLE_LISTING,
    _submodule_admin_dir,
    decline_record,
    detect_id_for_root,
    find_git_marker,
    marker_folder,
    is_canonical,
    read_user_setting,
)
if TYPE_CHECKING:
    # ANNOTATION-ONLY. `RootIdentity` appears solely in the string
    # annotations of `_disclosed_source` and `_warn_override_ignored`, which
    # an AST usage walk cannot see; the repo's import-hygiene sweep has an
    # explicit carve-out for this block, so this is the intended shape rather
    # than a noqa.
    from .project_identity import RootIdentity
from .search import (
    graph_enhanced_search,
    search_by_file,
    get_search_capabilities
)
from .working_memory import (
    MAX_WORKING_MEMORIES,
    AmbientSyncRefused,
    SyncResult,
    entry_memory_id,
    project_memories_to_claude_md,
    sync_to_claude_md,
    sync_retrieved_to_claude_md,
)
from .memory_init import ensure_memory_ready, get_embedding_catchup_status, get_memory_init_status
# Dual import: relative (when loaded as package) vs absolute (when tests add scripts/ to sys.path)
try:
    from .pact_session import (
        ProjectScopeDisagreementError,
        env_record_project_dir_disagreement,
        format_project_dir_disagreement,
        get_project_dir_from_session_record,
        get_session_id_from_context_file,
        get_worktree_identity_from_session_record,
    )
except ImportError:
    from pact_session import (
        ProjectScopeDisagreementError,
        env_record_project_dir_disagreement,
        format_project_dir_disagreement,
        get_project_dir_from_session_record,
        get_session_id_from_context_file,
        get_worktree_identity_from_session_record,
    )

# Configure logging
logger = logging.getLogger(__name__)


def _resolved(path: Any) -> Path:
    """`Path(path).resolve()`, raising RuntimeError on a symlink loop on every
    Python (`shared.git_helpers.loopfree_resolve`, the one copy)."""
    from shared.git_helpers import loopfree_resolve

    return loopfree_resolve(path)

# Fields whose changes should trigger embedding regeneration.
# Kept as a module-level constant so tests can import and verify it.
CONTENT_FIELDS = {
    "context", "goal", "lessons_learned", "decisions", "entities",
    "reasoning_chains", "agreements_reached", "disagreements_resolved",
}


class _DetectedIdentity(NamedTuple):
    """One detection pass's full result.

    `legacy_basename` is what the PRE-change resolver produced for this
    location — the id existing stored rows were keyed by. It is carried from
    this same pass rather than re-derived: re-deriving it from the canonical
    id yields the REMOTE's repo name, not the folder name, and the two differ
    whenever a checkout folder is named differently from its repository. The
    read-scope union uses this value to find the legacy bucket, so a drifted
    derivation would silently stop finding it.

    `override_ignored` is a structured {path, reason} when an override file
    was read and found unusable — a stderr warning alone is invisible to a
    caller that parses the envelope. It is None, with nothing read, when a
    rung declines before the identity read (a repository with no working
    tree, a `.git` naming a linked worktree's admin dir that does not link
    back, a broken `.git` marker, a declaration that cannot be resolved) and
    when the checkout the session is in is the user's home directory
    (inside a repository, a stray `.git` that git looks past, such as an
    empty directory or a dangling symlink, does not make its folder a
    checkout). `path` is None (the reason is kept) when the checkout's
    `.git` is a redirect, or points at a git directory outside the checkout
    that is neither a linked worktree's nor a submodule's admin dir.
    """

    project_id: Optional[str]
    source: str
    legacy_basename: Optional[str]
    override_ignored: Optional[dict]
    # THE ROOT THE WINNING RUNG RESOLVED. The plausibility gate compares a
    # legacy bucket's absolute file rows against THIS, not against the
    # process's cwd repository: in a declared-repo session the two differ, and
    # gating on the cwd would exclude the declared repo's own legacy bucket.
    identity_root: Optional[Path]
    # STRUCTURED DECLINE DISCLOSURE — `{source, reason, override_path}`, built
    # by `project_identity.decline_record`, when a rung declined for a named
    # cause, else None. `project-id show` reports it; a warning alone is
    # invisible to a caller that parses the envelope.
    decline_reason: Optional[dict] = None
    # A FIXED sentence naming a narrower cause than the reason token
    # (`RootIdentity.detail`), printed once in the warning and the refusal.
    decline_detail: Optional[str] = None
    # WHAT THE PRE-CHANGE RESOLVER PRODUCED for this exact input, or None
    # where it refused. The backlog file name reads only this.
    pre_change_name: Optional[str] = None
    # THE COMMON DIR THE IDENTITY WAS READ FROM, when a rung bound one. Every
    # later git question about the identity (the read gate's worktree
    # listing and submodule exemption, the suppression disclosure) is asked
    # of this repository. Asking git again at `identity_root` would not do:
    # that root is git's work-tree top level, and a `core.worktree` that
    # places it inside ANOTHER repository makes git, asked there, answer
    # for that repository.
    identity_common_dir: Optional[Path] = None
    # True when the id came from the HOME-landing branch: a folder-name id the
    # user chose by working at HOME, which the legacy gate does not judge.
    home_landing: bool = False
    # The DECLARED rung (`CLAUDE_PROJECT_DIR`, `session record`) whose id
    # is disclosed as `origin remote`, else None: the identity root is that
    # declaration's, not the process's own git root.
    declared_rung: Optional[str] = None


# `_read_project_scopes` result cache, held for ONE DETECTION PASS: (store,
# store stat, identity root, canonical, legacy) -> (scope tuple, scope state).
# It is read and written only while a pass is open, and the outermost pass
# empties it when it ends, so a read scope lives exactly as
# long as the command that computed it, like every other answer the pass
# holds, and the next command computes it afresh from the files it depends on
# (the store, the worktree listing and links, session records, prune ledgers,
# the repository's `description`, row paths). Keying on the store's stat is
# what makes a rekey performed by ANOTHER process during the pass observable;
# an in-process write clears it (`_invalidate_legacy_scope_cache`).
# EVERY WRITER IS INSIDE A PASS: the three sites that store an entry (the
# recorded-dirs set, a bucket verdict, a read scope) each test that a pass is
# open first, so no entry outlives the command that made it.
# SINGLE-THREAD CONTRACT: this is one module-level dict, so detection passes
# running at once in two threads would share it. Run at most one pass at a
# time per process (the memory CLI and the backlog command each run one); a
# caller that needs concurrent passes must first move this into a ContextVar
# like the other pass memos.
_LEGACY_SCOPE_CACHE: Dict[tuple, tuple] = {}

# The bucket census a submodule session's reads count the suppressed bucket
# from, for ONE DETECTION PASS: (store, store and WAL stat) -> census. Read and
# written only while a pass is open, emptied when the outermost pass ends.
_BUCKET_CENSUS_CACHE: Dict[tuple, Dict[str, int]] = {}
# The case-variant buckets of one scope, {bucket: memory count}, keyed by
# (store, store stamp, scope) and held for one detection pass, so a command's
# reads scan the host's id range once (`PACTMemory._case_variant_ids`).
_CASE_VARIANT_IDS: Dict[tuple, Dict[str, int]] = {}

# Exclusion notices already emitted, keyed by (store, candidate). A warning
# repeated on every read is a warning readers learn to ignore.
_EXCLUSION_WARNED: set = set()
# Roots whose remote-helper folder-name id was disclosed, once per process.
_REMOTE_HELPER_WARNED: set = set()
# Earlier canonical buckets of this repository, computed once per store stamp
# and root within one detection pass (`PACTMemory._earlier_canonical_buckets`;
# emptied with `_LEGACY_SCOPE_CACHE` when the pass ends), and the ones named.
_EARLIER_CANONICAL: Dict[tuple, Dict[str, Optional[str]]] = {}
_EARLIER_CANONICAL_WARNED: set = set()
# Beside each `_EARLIER_CANONICAL` answer: the origin-named bucket nothing
# places here (`PACTMemory.unplaced_origin_bucket`), under the same key.
_UNPLACED_ORIGIN: Dict[tuple, Tuple[str, int]] = {}
# Beside each `_EARLIER_CANONICAL` answer: for each bucket named with no
# command, why it has none (`PACTMemory._earlier_no_command_cause`), under
# the same key. Causes: "sessions_alone", "submodule", "ledger_cut", and
# "pinned_origin" for the id this checkout's own origin names under a pin.
_EARLIER_NO_COMMAND_CAUSE: Dict[tuple, Dict[str, Tuple[str, ...]]] = {}

# Set while a command reads the scope only to act on the bucket it names
# (`legacy_notices_quiet`): the legacy notices advise a move, and printing
# that advice beside the move's own result contradicts it. A quiet read
# marks nothing as disclosed, so a later read still discloses.
_LEGACY_NOTICES_QUIET: contextvars.ContextVar = contextvars.ContextVar(
    "pact_legacy_notices_quiet", default=False
)


# Set while `project-id rekey` dry-runs a move (`rekey_preview`): a notice
# whose printed command is that same move does not print it again.
_REKEY_PREVIEW: contextvars.ContextVar = contextvars.ContextVar(
    "pact_rekey_preview", default=None
)


@contextmanager
def rekey_preview(from_id: str, to_id: str):
    """Mark the reads inside as `project-id rekey --from=from_id --to=to_id`'s
    dry run, so a legacy notice does not print that command back."""
    token = _REKEY_PREVIEW.set((from_id, to_id))
    try:
        yield
    finally:
        _REKEY_PREVIEW.reset(token)


def _preview_clause(lead: str, candidate: str, target: str, command) -> str:
    """` <lead> <command>`, the sentence a legacy notice ends with, or "" when
    this run is already that preview."""
    if _REKEY_PREVIEW.get() == (candidate, target):
        return ""
    return " " + lead + " " + _printed_rekey_remedy([command])


# Set while `project-id show` runs: an identity warning then does not tell the
# user to run the command they are running (`project_id_show`).
_PROJECT_ID_SHOW: contextvars.ContextVar = contextvars.ContextVar(
    "pact_project_id_show", default=False
)


@contextmanager
def project_id_show():
    """Mark the reads inside as `project-id show`'s: the identity warnings
    they log leave out their "run `project-id show`" remedy, which the
    command's own output is."""
    token = _PROJECT_ID_SHOW.set(True)
    try:
        yield
    finally:
        _PROJECT_ID_SHOW.reset(token)


def _show_remedy(sentence: str) -> str:
    """`sentence`, or "" while `project-id show` runs (`project_id_show`)."""
    return "" if _PROJECT_ID_SHOW.get() else sentence


@contextmanager
def legacy_notices_quiet():
    """Suppress the legacy-bucket read notices for the reads inside, as
    `project-id rekey --apply` does for the scope read before its move."""
    token = _LEGACY_NOTICES_QUIET.set(True)
    try:
        yield
    finally:
        _LEGACY_NOTICES_QUIET.reset(token)


# Case-variant notices already emitted, keyed by (store, variants). The fold
# suppression is silent loss unless it is reported; reported once per process
# for the same reason as the exclusion notice.
_CASE_VARIANT_WARNED: set = set()

# Submodule legacy-suppression notices already emitted, keyed by admin dir.
# Detection runs on every memory operation, so this disclosure is once per
# process for the same reason `_EXCLUSION_WARNED` is.
_SUBMODULE_SUPPRESSED: set = set()
# Unproven legacy buckets already disclosed in this process, (store, bucket).
_UNPROVEN_WARNED: set = set()
# Folder-name buckets of a declined identity already disclosed, (store, bucket).
_DECLINED_BUCKET_WARNED: set = set()
# A folder's own bucket that the user-scope setting leaves out, already
# disclosed: (store, bucket, the setting's id).
_SETTING_HIDDEN_WARNED: set = set()


LEGACY_SCOPE_KEYS = frozenset({
    "candidate", "memory_count", "file_paths", "rekey", "included",
    "verified", "included_unverified", "excluded", "unproven",
    "session_evidence", "ambiguous", "canonical_count", "detail",
    "case_variant", "case_variant_rekey", "suppressed",
    "suppressed_candidate", "degraded", "sessions", "unproven_reason",
})


def _legacy_scope_record(**overrides: Any) -> Dict[str, Any]:
    """THE ONE BUILDER for `legacy_scope`: every key, in every state.

    A consumer reads a fixed key set, so a branch that forgets a key cannot
    turn "absent" into a second meaning of "false". Exactly one of
    `included`, `excluded` and `unproven` is true when `candidate` is set;
    all three are false when it is not.
    """
    unknown = set(overrides) - LEGACY_SCOPE_KEYS
    if unknown:
        raise ValueError(f"unknown legacy_scope keys: {sorted(unknown)}")
    record: Dict[str, Any] = {
        "candidate": None,
        "memory_count": 0,
        "file_paths": None,
        "rekey": None,
        "included": False,
        "verified": False,
        "included_unverified": False,
        "excluded": False,
        "unproven": False,
        "session_evidence": None,
        "ambiguous": [],
        "canonical_count": None,
        "detail": None,
        "case_variant": [],
        "case_variant_rekey": [],
        "suppressed": None,
        "suppressed_candidate": None,
        "degraded": None,
        "sessions": None,
        "unproven_reason": None,
    }
    record.update(overrides)
    return record


def hidden_legacy_buckets(state: Optional[Dict[str, Any]]) -> List[str]:
    """EVERY BUCKET A READ HIDES FOR THIS CHECKOUT, from its `legacy_scope`
    record: the legacy candidate when unproven or excluded, its case variants
    and ambiguous folded matches (never read), and a submodule's suppressed
    candidate. THE ONE PREDICATE for the stale Working Memory section and the
    `legacy_scope` key `list` and `search` put on stdout."""
    legacy = state or {}
    return [
        *(
            [legacy["candidate"]]
            if legacy.get("candidate") is not None
            and (legacy.get("unproven") or legacy.get("excluded"))
            else []
        ),
        *(legacy.get("case_variant") or []),
        *(legacy.get("ambiguous") or []),
        *(
            [legacy["suppressed_candidate"]]
            if legacy.get("suppressed_candidate")
            else []
        ),
    ]


def _pass_bucket_census(store: str) -> Dict[str, int]:
    """`read_project_bucket_census(store)`, read once per detection pass while
    the store and its WAL are unchanged (`_BUCKET_CENSUS_CACHE`); outside a
    pass every call reads."""
    in_pass = project_identity.DETECTION_ANSWERS.get() is not None
    key = (store, _store_stat_key(store))
    if in_pass and key in _BUCKET_CENSUS_CACHE:
        return _BUCKET_CENSUS_CACHE[key]
    census = read_project_bucket_census(store)
    if in_pass:
        _BUCKET_CENSUS_CACHE[key] = census
    return census


def _suppressed_bucket_rows(store: str, bucket: Optional[str]) -> int:
    """Rows in a SUPPRESSED legacy bucket, read read-only; disclosed if any.

    The suppression must never be silent when it hides rows: an operator
    whose pre-upgrade memories sit in that bucket would otherwise see them
    disappear with no notice. It is silent when the bucket is empty, because
    a notice with nothing behind it is one readers learn to skip. Once per
    process per (store, bucket). The bucket is never read beyond its count.
    """
    if not bucket:
        return 0
    # ONE CENSUS PER PASS for an unchanged store: every read in a submodule
    # session asks, and the census counts the whole store.
    census = _pass_bucket_census(store)
    count = census[bucket] if bucket in census else 0
    key = (store, bucket)
    # QUIET DURING A REKEY --apply, as every legacy notice is; the count is
    # still returned, and a later read still discloses.
    if count and key not in _SUBMODULE_SUPPRESSED and not _LEGACY_NOTICES_QUIET.get():
        _SUBMODULE_SUPPRESSED.add(key)
        logger.warning(
            "this repository is a submodule, so the pre-upgrade project "
            "bucket %r derived from its admin directory (%d memories) is NOT "
            "in this project's read scope: a superproject chooses that name "
            "through its tracked .gitmodules, so reading it would let a "
            "repository read another project's memories. If those rows belong "
            "to this checkout, list them with `project-id show` and move them "
            "with `project-id rekey` and --from-another-repository, only with "
            "the user's approval.",
            bucket,
            count,
        )
    return count


# The prune ledger is read from its end, at most this many bytes. A line is
# about 200 bytes, so this covers roughly the last 5,000 pruned sessions of
# one project. A session whose line lies past the tail, or was dropped by a
# compaction, is found nowhere: while any ledger is longer than this or has
# lost lines (`pact_context.PRUNE_LEDGER_CUT_NAME` beside it), such a session
# counts `past_ledger_tail`. Its bucket is read as without it, but moves only
# with approval (`BucketVerdict.moves_gated`).
_PRUNE_LEDGER_TAIL_BYTES = 1024 * 1024


def _description_predates(common_dir: Optional[Path], started_at: Any) -> bool:
    """Whether `<common_dir>/description` last changed before `started_at`,
    or the repository has no `description` file at all.

    `started_at` must be an ISO-8601 timestamp that carries its zone; a naive
    or unparseable one fails closed. A description that exists must be a
    regular file by `lstat` (a symlink to an old file is refused), and its
    ctime must be earlier than the session's start (`recorded_after`: a
    start cut to whole seconds counts from the end of its second). The ctime
    is the file's last status change, not its creation: a copied, restored or
    re-cloned repository (an `rsync -a` copy included) has a new description,
    and a `chmod` or `chown` that reaches the file moves its ctime later too,
    so in each case the old sessions fail.

    NO DESCRIPTION FILE, NO ORDERING CHECK. A repository made from a template
    without one (`git init --template=<dir>`) has nothing to date it by, so a
    session recorded at its root counts on the record alone. The record
    still names the root it was launched at and the session id that wrote
    the rows, so it admits only a bucket that session wrote into. With no
    common dir (git could not name the repository) there is nothing to date
    by and nothing to show the root is a repository, so the record is no
    evidence. Never raises.
    """
    if common_dir is None or not isinstance(started_at, str) or not started_at:
        return False
    try:
        started = datetime.fromisoformat(started_at)
        if started.tzinfo is None:
            return False
        try:
            described = os.lstat(Path(common_dir) / "description")
        except FileNotFoundError:
            return True
        return (
            stat.S_ISREG(described.st_mode)
            and recorded_after(described.st_ctime, started)
        )
    except Exception:
        return False


def _session_record_counts(
    record: Any, roots: set, common_dir: Optional[Path]
) -> bool:
    """Whether one recorded session (a live context or a ledger line) counts.

    It ran in a gate root (its `project_dir` resolves to one) and started
    after this repository's `description` file last changed, or the
    repository has no `description` file (`_description_predates`). Never
    raises.
    """
    try:
        project_dir = record.get("project_dir")
        return (
            isinstance(project_dir, str)
            and bool(project_dir)
            and os.path.realpath(project_dir) in roots
            and _description_predates(common_dir, record.get("started_at"))
        )
    except Exception:
        return False


def _ledger_read_offset(size: int) -> int:
    """Where `_pruned_session_records` starts reading a ledger of `size`
    bytes; 0 means the ledger is read whole. A cut read starts ONE BYTE
    EARLY, so dropping through the first newline drops only a partial line:
    a window that starts exactly on a line boundary keeps its first line."""
    offset = max(0, size - _PRUNE_LEDGER_TAIL_BYTES)
    return offset - 1 if offset > 0 else 0


def _pruned_session_records(ledger: Path) -> List[dict]:
    """The parseable lines at the end of a prune ledger, newest last.

    Reads from `_ledger_read_offset` (the last `_PRUNE_LEDGER_TAIL_BYTES`
    and the byte before them) to the end of a REGULAR file
    (a symlink or FIFO is refused, O_NONBLOCK keeps a FIFO from blocking the
    open), drops the partial first line of a cut read (never a whole one),
    and skips every line
    that is not a JSON object. Never raises; any failure is an empty list.
    """
    try:
        if not stat.S_ISREG(os.lstat(ledger).st_mode):
            return []
        fd = os.open(
            ledger,
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0),
        )
    except Exception:
        return []
    try:
        size = os.fstat(fd).st_size
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return []
        offset = _ledger_read_offset(size)
        os.lseek(fd, offset, os.SEEK_SET)
        chunks = []
        remaining = size - offset
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if offset > 0:
            data = data.partition(b"\n")[2]
        records = []
        for line in data.split(b"\n"):
            try:
                record = json.loads(line)
            except Exception:
                continue
            if isinstance(record, dict):
                records.append(record)
        return records
    except Exception:
        return []
    finally:
        os.close(fd)


# One parsed ledger per (path, size, mtime, ctime, inode) for the life of the process. A
# bucket that stays unproven re-runs the evidence check whenever the store
# changes, and without this each run re-reads and re-parses the same ledger.
_PRUNED_SESSION_INDEX: Dict[str, tuple] = {}


def _pruned_session_index(ledger: Path) -> Dict[str, List[dict]]:
    """The ledger's parseable lines grouped by `session_id`; never raises.

    Built once per ledger state and then reused, so the evidence check costs
    one dictionary lookup per writing session instead of a scan of every
    line. The cache key carries the file's size, mtime, change time and inode,
    so an appended line or a cut-back (the reaper's two writes) is seen on the
    next read, as is a compaction's new file renamed over the ledger at the
    same size within one mtime tick.
    """
    try:
        status = os.lstat(ledger)
        stamp = (status.st_size, status.st_mtime_ns, status.st_ctime_ns, status.st_ino)
    except OSError:
        return {}
    cached = _PRUNED_SESSION_INDEX.get(str(ledger))
    if cached is not None and cached[0] == stamp:
        return cached[1]
    index: Dict[str, List[dict]] = {}
    for record in _pruned_session_records(ledger):
        session_id = record.get("session_id")
        if isinstance(session_id, str):
            index.setdefault(session_id, []).append(record)
    _PRUNED_SESSION_INDEX[str(ledger)] = (stamp, index)
    return index


# Where a legacy bucket's writing sessions are recorded, by row count:
# `here` (a session that counts as evidence here), `elsewhere` (recorded at a
# directory outside every gate root, or inside another checkout nested under
# one), `subfolder` (recorded at a folder of a gate root's own checkout, below
# the root), `description_newer` (recorded at a gate
# root but started before `description` last changed), `undated` (recorded
# at a gate root with no confirmed start: its journal has no readable first
# event, so it cannot be dated against `description`), `unattributed`
# (no session id, no record found, or a record whose directory no longer
# exists), `past_ledger_tail` (a named session found in no record while some
# prune ledger is longer than the part read (`_ledger_read_offset`), or
# has lost lines to a compaction: its line may have placed it elsewhere).
# Every place but
# `unattributed` and `past_ledger_tail` is a directory that exists.
_SESSION_CENSUS_KEYS = (
    "here", "elsewhere", "subfolder", "description_newer", "undated", "unattributed",
    "past_ledger_tail",
)


# Directory listings the session census and the recorded-dir loader reuse
# across commands in one process: {path: ((st_mtime_ns, st_ctime_ns, st_size,
# st_ino, st_nlink), names)}. A folder is listed again only when its stat
# moves, so an unchanged sessions root costs one stat per folder, not one
# listing per verdict. What each field sees: the mtime and ctime, an entry
# added, removed or renamed, once the clock has ticked; the inode, a folder
# replaced by another; the link count, a subfolder added or removed inside
# one tick (a session folder is one), on a filesystem that counts subfolders
# in it; the size, an entry change on a filesystem whose folder size follows
# its entries. STILL MISSED: a plain file added or removed inside one tick of
# a coarse clock where the size stays put, and a subfolder there on a
# filesystem that keeps a folder's link count at 1 (btrfs). Writes to the
# store do not clear it: they change no session folder.
_DIR_LISTINGS: Dict[str, tuple] = {}


def _listing(directory: Path) -> set:
    """The names in `directory`, from `_DIR_LISTINGS` while its stat is
    unchanged. Raises what `os.stat` and `os.listdir` raise."""
    key = str(directory)
    status = os.stat(key)
    stamp = (
        status.st_mtime_ns, status.st_ctime_ns, status.st_size, status.st_ino,
        status.st_nlink,
    )
    cached = _DIR_LISTINGS.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    names = set(os.listdir(key))
    _DIR_LISTINGS[key] = (stamp, names)
    return names


def _legacy_session_census(
    conn: Any,
    candidate: str,
    gate_roots: list,
    common_dir: Optional[Path],
    own: Optional[Tuple[str, Optional[str]]] = None,
    exclude_sessions: frozenset = frozenset(),
    here_sessions: Optional[set] = None,
) -> Dict[str, int]:
    """`candidate`'s memories counted by where their writing session is
    recorded (`_SESSION_CENSUS_KEYS`). `here_sessions`, when given, gains
    the id of every session the census counts `here`.

    EVERY SLUG FOLDER UNDER THE SESSIONS ROOT, NOT ONLY THE GATE ROOTS'. A
    session recorded at ANOTHER checkout is what marks a row as that
    checkout's, and a subfolder launch is recorded under the subfolder's own
    slug. Each slug folder is listed once per call. A session with records in
    two places counts by the first of elsewhere, here, subfolder,
    description_newer, undated.

    A PRESENT ENTRY IS A LIVE FOLDER: its context file is the record, and a
    present entry that is not a folder is no record. An absent entry, or a
    folder with no readable record (a reap whose delete failed after removing
    the context file), lets that slug folder's prune ledger stand in. A slug folder that exists but cannot
    be listed is not taken as empty: each session is then looked up in it by
    path. Never raises: a store or filesystem failure leaves the affected
    rows `unattributed`.

    A SESSION RECORDED IN A SAME-OWNER CHECKOUT (`checkout_is_same_owner`
    with `own`, this session's canonical id and origin url: a sibling clone
    of the same origin or pin) is not elsewhere: it
    places the session nowhere, as `bucket_evidence` treats that checkout's
    rows as no rival's.

    WHAT THIS CANNOT TELL APART: a row whose writing session has no record
    anywhere (no session id, or, while no ledger is cut, a named session older
    than session records). Such
    a row reads like this repository's own once another of the bucket's
    sessions counts here. A NAMED SESSION FOUND NOWHERE WHILE A LEDGER IS
    CUT (longer than the part read, or marked as having lost lines) may
    instead have been pruned at a folder no read can name, so it counts
    `past_ledger_tail`, never `unattributed`. A row whose
    session IS recorded at another checkout keeps the whole bucket out of
    the read scope (its `elsewhere` count). A repository that has no
    origin keeps writing folder-name rows after the upgrade, so a bucket can
    gain rows of either kind at any time.
    """
    from shared.pact_context import (
        PRUNE_LEDGER_CUT_NAME,
        PRUNE_LEDGER_NAME,
        _UNSAFE_SLUG_CHARS_RE,
        read_session_record,
        reconstruct_session_dir,
    )

    from .database import bucket_session_counts

    counts = dict.fromkeys(_SESSION_CENSUS_KEYS, 0)
    try:
        rows = bucket_session_counts(conn, candidate)
    except sqlite3.Error:
        return counts
    # `exclude_sessions`' rows are left out of every count.
    rows = [(session_id, count) for session_id, count in rows if session_id not in exclude_sessions]
    roots = set()
    for root in gate_roots:
        try:
            roots.add(os.path.realpath(root))
        except (OSError, ValueError):
            continue
    named = [
        (session_id, count) for session_id, count in rows
        if isinstance(session_id, str) and session_id
    ]
    counts["unattributed"] = sum(count for _, count in rows) - sum(c for _, c in named)
    sessions_root: Optional[Path] = None
    # A SESSIONS ROOT THAT CANNOT BE LISTED counts as cut, as a ledger that
    # cannot be measured does: a ledger under it may hold any session's line.
    root_unreadable = False
    entries: Dict[str, Optional[set]] = {}
    if named:
        try:
            # Every session folder sits at `<sessions root>/<slug>/<id>`;
            # any named path gives the root (the filesystem root has no slug).
            sessions_root = Path(
                reconstruct_session_dir(os.path.join(os.sep, "x"), "_")
            ).parent.parent
            for slug in sorted(_listing(sessions_root)):
                try:
                    entries[slug] = _listing(sessions_root / slug)
                except (FileNotFoundError, NotADirectoryError):
                    continue
                except OSError:
                    entries[slug] = None
        except (FileNotFoundError, NotADirectoryError):
            sessions_root = None
        except OSError:
            sessions_root = None
            root_unreadable = True
        except Exception:
            sessions_root = None
    ledgers: Dict[str, Dict[str, List[dict]]] = {}
    cut: List[bool] = []

    def ledger_cut() -> bool:
        """Whether any slug folder's prune ledger is longer than the part
        `_pruned_session_records` reads, or has lost lines to a compaction
        (its cut marker, `pact_context.PRUNE_LEDGER_CUT_NAME`); asked once per
        call. A ledger that cannot be measured, or that is not a regular
        file (a symlink, FIFO or directory, which the reader refuses), counts
        as cut."""
        if not cut:
            found = False
            for slug, present in entries.items():
                ledger = sessions_root / slug / PRUNE_LEDGER_NAME
                try:
                    # A MARKER IS FOR GOOD: the lines it records are gone, so
                    # no later size makes the ledger whole again.
                    if (
                        PRUNE_LEDGER_CUT_NAME in present
                        if present is not None
                        else os.path.lexists(sessions_root / slug / PRUNE_LEDGER_CUT_NAME)
                    ):
                        found = True
                        break
                    if present is not None and PRUNE_LEDGER_NAME not in present:
                        continue
                    status = os.lstat(ledger)
                except FileNotFoundError:
                    continue
                except OSError:
                    found = True
                    break
                # CUT EXACTLY WHEN THE READER STARTS PAST BYTE 0, or when it
                # reads nothing: it refuses any ledger that is not a regular file.
                if not stat.S_ISREG(status.st_mode) or _ledger_read_offset(status.st_size) > 0:
                    found = True
                    break
            cut.append(found)
        return cut[0]

    names: Dict[str, Any] = {}

    def where(record: Any) -> Optional[str]:
        try:
            recorded = record.get("project_dir")
            # An empty or relative path would resolve against the reader's cwd.
            if not isinstance(recorded, str) or not os.path.isabs(recorded):
                return None
            project_dir = os.path.realpath(recorded)
        except Exception:
            return None
        if not os.path.exists(project_dir):
            # A DIRECTORY THAT IS GONE PLACES THE SESSION NOWHERE. A removed
            # linked worktree of this repository is gone and so is a deleted
            # checkout elsewhere, and nothing left on disk tells them apart.
            # The reaper writes no ledger line for such a folder, so the live
            # record and the reaped one both leave the row unattributed.
            return None
        if project_dir in roots:
            if _session_record_counts(record, roots, common_dir):
                return "here"
            # NO CONFIRMED START IS ITS OWN CAUSE: the record dates nothing
            # (`read_session_record` drops an unconfirmed start), so it is not
            # a session that started before `description` changed.
            started = record.get("started_at")
            return "description_newer" if isinstance(started, str) and started else "undated"
        if any(
            project_dir.startswith(root if root.endswith(os.sep) else root + os.sep)
            for root in roots
        ):
            # BELOW A ROOT IS A SUBFOLDER LAUNCH (neutral) unless the folder lies
            # in a separate checkout nested inside the root, which owns it. A
            # root with no `.git` (a non-git project folder) therefore never
            # makes its own subfolders "elsewhere", and neither does a gate
            # root inside another (a linked worktree at `<main>/.worktrees/`).
            marker = find_git_marker(project_dir)
            owner = os.path.realpath(marker_folder(marker)) if marker is not None else None
            nested = owner is not None and owner not in roots and any(
                owner.startswith(root if root.endswith(os.sep) else root + os.sep)
                for root in roots
            )
            return "elsewhere" if nested else "subfolder"
        if any(
            root.startswith(project_dir if project_dir.endswith(os.sep) else project_dir + os.sep)
            for root in roots
        ):
            # A FOLDER AROUND A ROOT (a session launched in `$HOME`) is this
            # repository's surroundings, neutral, unless its pre-change name is
            # the bucket's (a linked worktree of that project around the root)
            # or cannot be read.
            name = pre_change_name(project_dir, names)
            return "elsewhere" if name is UNKNOWN_NAME or name == candidate else None
        if own is not None:
            marker = find_git_marker(project_dir)
            if marker is not None and checkout_is_same_owner(
                os.path.realpath(marker_folder(marker)), *own
            ):
                return None
        return "elsewhere"

    for session_id, count in named:
        places = set()
        if sessions_root is not None:
            safe_id = _UNSAFE_SLUG_CHARS_RE.sub("_", session_id)
            for slug, present in entries.items():
                try:
                    # A LISTED SLUG IS DECIDED BY SET MEMBERSHIP, and a path is
                    # built only for a slug that answers, so a sessions root of
                    # thousands of slugs costs no path join per session per slug.
                    if safe_id in present if present is not None else os.path.lexists(
                        sessions_root / slug / safe_id
                    ):
                        recorded = read_session_record(sessions_root / slug / safe_id)
                        if recorded is not None:
                            places.add(where(recorded))
                            continue
                        if not stat.S_ISDIR(os.lstat(sessions_root / slug / safe_id).st_mode):
                            continue
                    if (
                        PRUNE_LEDGER_NAME in present
                        if present is not None
                        else os.path.lexists(sessions_root / slug / PRUNE_LEDGER_NAME)
                    ):
                        if slug not in ledgers:
                            ledgers[slug] = _pruned_session_index(sessions_root / slug / PRUNE_LEDGER_NAME)
                        for record in ledgers[slug].get(session_id, ()):
                            places.add(where(record))
                except Exception:
                    continue
        for place in ("elsewhere", "here", "subfolder", "description_newer", "undated"):
            if place in places:
                counts[place] += count
                if place == "here" and here_sessions is not None:
                    here_sessions.add(session_id)
                break
        else:
            if not places and (root_unreadable or (sessions_root is not None and ledger_cut())):
                counts["past_ledger_tail"] += count
            else:
                counts["unattributed"] += count
    return counts


def _recorded_project_dirs() -> set:
    """The resolved `project_dir` of every recorded session: each live
    session folder's context file and each slug's prune ledger. Rule (b)'s
    session-record marker (`bucket_evidence`) loads it only for a folder
    named like the bucket that has no `.git` or `.claude`; cached while a
    detection pass is open. Never raises; a failure is an empty set."""
    key = ("recorded_dirs",)
    in_pass = project_identity.DETECTION_ANSWERS.get() is not None
    if in_pass and key in _LEGACY_SCOPE_CACHE:
        return _LEGACY_SCOPE_CACHE[key]
    from shared.pact_context import (
        PRUNE_LEDGER_NAME,
        read_session_record,
        reconstruct_session_dir,
    )

    found: set = set()

    def add(record: Any) -> None:
        try:
            if isinstance(record, dict) and isinstance(record.get("project_dir"), str):
                found.add(os.path.realpath(record["project_dir"]))
        except (OSError, ValueError):
            pass

    try:
        sessions_root = Path(reconstruct_session_dir(os.path.join(os.sep, "x"), "_")).parent.parent
        for slug in _listing(sessions_root):
            slug_dir = sessions_root / slug
            try:
                entries = _listing(slug_dir)
            except OSError:
                continue
            for entry in entries:
                if entry == PRUNE_LEDGER_NAME:
                    for record in _pruned_session_records(slug_dir / entry):
                        add(record)
                elif (slug_dir / entry).is_dir():
                    add(read_session_record(slug_dir / entry))
    except Exception:
        pass
    if in_pass:
        _LEGACY_SCOPE_CACHE[key] = found
    return found


def _warn_legacy_excluded(
    store: str, candidate: str, memories: int, file_paths: int, cause: str,
    target: Optional[str] = None, placed_command: Optional[str] = None,
) -> None:
    """Disclose an EXCLUDED legacy bucket, once per process per bucket.

    NO WHOLE-BUCKET COMMAND IS RENDERED: an excluded bucket's own file rows or
    sessions are evidence of another owner and none of this repository
    (`decide_bucket`), so a printed move of the bucket into this id would
    file that owner's rows here. `placed_command`, when given, is the move of
    only the memories placed here into `target`
    (`database.placed_memory_split`: such a memory links only file rows in
    this checkout, filed under another bucket), and is printed as the
    shared-bucket warning prints it. `cause` is `_unproven_cause`'s clause
    for the verdict's reason.
    """
    if _LEGACY_NOTICES_QUIET.get():
        return
    key = (store, candidate)
    if key in _EXCLUSION_WARNED:
        return
    _EXCLUSION_WARNED.add(key)
    logger.warning(
        "legacy project bucket %r holds %d memor%s and %d file path%s, but "
        "%s, and nothing places it here, so it is NOT in this read scope. No "
        "%srekey command is printed: its rows belong where that evidence "
        "points, and the `project-id show` verb run there can move them.%s",
        candidate,
        memories,
        "y" if memories == 1 else "ies",
        file_paths,
        "" if file_paths == 1 else "s",
        cause,
        "whole-bucket " if placed_command else "",
        _preview_clause(
            f"To move only {PLACED_MEMORIES}, preview it with:",
            candidate, target, placed_command,
        ) if placed_command else "",
    )


def _starts_a_log_line(text: str) -> bool:
    """Whether `text` holds a control or format character, which printed in a
    log line could start a forged one."""
    return any(unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp") for char in text)


def _printed_rekey_remedy(commands: list) -> str:
    """The remedy text a warning prints: the commands as they run, or why not.

    A rendered command is shell-quoted, so pasted as printed it runs (`%r`
    made it one quoted word). None (`runnable_rekey_command` found the id is
    one rekey refuses) prints why no command exists. A command holding a
    control or format character (a store path with a newline) is NOT
    printed: in a log line it would start a forged line. `project-id show`
    carries the same command in its JSON envelope, where it is escaped.
    """
    if any(command is None for command in commands):
        return (
            "no command: `project-id rekey` refuses this bucket id (a control "
            "character, a lone surrogate or an over-long id)"
        )
    if any(_starts_a_log_line(command) for command in commands):
        return (
            "the command printed by the `project-id show` verb (its bucket id "
            "or store path holds a control character, so it is not printed "
            "in this log line)" + _APPLY_CLAUSE
        )
    return " ; ".join(commands) + _APPLY_CLAUSE


# A printed rekey command is a DRY RUN (`render_rekey_command` never adds
# --apply): it previews the move, and only --apply performs it.
_APPLY_CLAUSE = " (add --apply, with the user's approval, to perform it)"


# Why a bucket was not read: the verdict's `reason` and the clause every
# text prints for it (`_unproven_cause`). "another checkout" is said only
# when a file row lies in one; a session folder need not be a checkout.
_UNPROVEN_CAUSES = {
    # Rendered by `_foreign_rows_clause`, which names each kind of rival.
    "foreign_rows": "{foreign_rows} of its file rows lie in another checkout",
    "recorded_elsewhere": (
        "{elsewhere} of its memories {were} written by sessions recorded at "
        "another existing folder ({here} by sessions recorded here)"
    ),
    "subfolder_launch": (
        "no file row places it, and the sessions recorded as writing it were "
        "launched in a subfolder of this repository; only a session launched "
        "at the root of this repository or of one of its linked worktrees "
        "counts"
    ),
    "description_newer": (
        "no file row places it, and this repository's `description` file "
        "changed after the sessions that wrote it started (a copy, restore, "
        "chmod or chown changes it), or git could not name the repository "
        "to date them by"
    ),
    "undated": (
        "no file row places it, and the sessions recorded here that wrote it "
        "have no confirmed start (their journal has no readable first event) "
        "to date against this repository's `description` file"
    ),
    "no_session": (
        "no file row places it and no session launched at the root of this "
        "repository or of one of its linked worktrees wrote it"
    ),
}

# The clauses that differ when git names no repository for the session's
# folder (the count `no_repository`, set by `PACTMemory._bucket_verdict`: a
# canonical user setting in a plain folder; a supplied id has no legacy
# candidate, so no verdict). Such a folder has
# no linked worktree and no `description` file, so no session can be dated
# there and only a file row places a bucket.
_NO_REPOSITORY_LIMIT = (
    "git names no repository for this folder, so no session can be dated "
    "here and only a file row places a bucket"
)
_UNPROVEN_CAUSES_NO_REPOSITORY = {
    "subfolder_launch": (
        "no file row places it, and the sessions recorded as writing it were "
        "launched in a subfolder of this folder; " + _NO_REPOSITORY_LIMIT
    ),
    "description_newer": (
        "no file row places it, and the sessions recorded in this folder that "
        "wrote it do not place it: " + _NO_REPOSITORY_LIMIT
    ),
    "undated": (
        "no file row places it, and the sessions recorded in this folder that "
        "wrote it have no confirmed start (their journal has no readable "
        "first event); " + _NO_REPOSITORY_LIMIT
    ),
    "no_session": (
        "no file row places it and no session recorded in this folder or "
        "below it wrote it"
    ),
}


def _foreign_rows_clause(values: Dict[str, Any], bucket: Optional[str]) -> str:
    """The `foreign_rows` clause, naming each kind of rival that holds rows:
    a checkout, a marked project folder named like the bucket, or both."""
    checkout = values["foreign_checkout_rows"]
    folder = values["foreign_folder_rows"]
    if not checkout and not folder:
        checkout = values["foreign_rows"]
    named = f"another project folder named {bucket!r}"

    def lie(count: Any) -> str:
        return "lies" if count == 1 else "lie"

    if checkout and folder:
        return (
            f"{checkout} of its file rows {lie(checkout)} in another checkout and "
            f"{folder} {lie(folder)} in {named}"
        )
    if folder:
        return f"{folder} of its file rows {lie(folder)} in {named}"
    return f"{checkout} of its file rows {lie(checkout)} in another checkout"


def _unproven_cause(
    reason: str, counts: Optional[Dict[str, Any]], bucket: Optional[str] = None
) -> str:
    """The clause for a verdict's `reason`, filled from its counts
    (`decide_bucket`); `bucket` is the bucket's id, which the folder-kind
    clause names. THE ONE TEXT HELPER: the legacy read warnings
    (`_read_project_scopes`) and the rekey refusal (`cli._project_id_rekey`)
    both print it, so they cannot disagree. A
    shared bucket (`foreign_rows` with rows here too) says so in
    parentheses, never with a "so" that the templates' own "so" would
    double. A true `no_repository` count words the clause for a folder git
    names no repository for (`_UNPROVEN_CAUSES_NO_REPOSITORY`)."""
    values: Dict[str, Any] = {
        **dict.fromkeys(_SESSION_CENSUS_KEYS, 0),
        **dict.fromkeys(BUCKET_EVIDENCE_KEYS, 0),
        **(counts or {}),
    }
    values["were"] = "was" if values["elsewhere"] == 1 else "were"
    no_repository = bool(values.get("no_repository"))
    if no_repository and reason in _UNPROVEN_CAUSES_NO_REPOSITORY:
        # These clauses carry no count, so there is nothing to fill.
        clause = _UNPROVEN_CAUSES_NO_REPOSITORY[reason]
    elif reason == "foreign_rows":
        clause = _foreign_rows_clause(values, bucket)
    else:
        clause = _UNPROVEN_CAUSES[reason].format(**values)
    if reason == "foreign_rows" and values["contained_rows"]:
        clause += (
            f" ({values['contained_rows']} under this "
            f"{'folder' if no_repository else 'repository'}: the bucket is shared)"
        )
    return clause


class BucketVerdict(NamedTuple):
    """`decide_bucket`'s answer; every consumer reads only this."""

    read: bool
    rekey_default: bool
    state: Optional[str]
    reason: Optional[str]
    counts: Dict[str, Any]
    sessions_counted: bool
    # Moves need approval although the read is decided as without it: some
    # memories came from sessions a cut prune ledger may have placed elsewhere.
    moves_gated: bool = False


def decide_bucket(
    evidence: Dict[str, int], sessions: Optional[Dict[str, int]]
) -> BucketVerdict:
    """THE ONE OWNERSHIP RULE: what every consumer does with a legacy bucket.

    The bucket is a LEGACY CANDIDATE: the pre-change name of a session whose
    own id differs (a canonical id, or a folder-name id whose old resolver
    named it otherwise). A folder-name id's OWN bucket is never judged: it is
    read and saved into as before this change. `evidence` is
    `bucket_evidence`'s counts; `sessions` the session census, or None when
    it was skipped because file rows already showed another owner.

    FOREIGN = `foreign_rows` or `elsewhere`; OWN = `contained_rows` or
    `here`. The bucket is read only with OWN and no FOREIGN. The verdicts,
    tried in this order:

    - foreign file rows (`foreign_rows`): `unproven` when `contained_rows`
      is there too, else `excluded`; reason `foreign_rows`. The census is
      skipped, so `contained_rows` alone decides between the two.
    - sessions recorded elsewhere (`elsewhere`): `unproven` when
      `contained_rows` or `here` is there too, else `excluded`; reason
      `recorded_elsewhere`.
    - `contained_rows`: `verified` (read; a defaulted rekey may move it).
    - `here`: `included_unverified` (read; it moves only with an explicit
      --to).
    - no evidence either way: `unproven`, with the first reason that holds:
      `subfolder_launch` (sessions launched below a root), `description_newer`
      (root sessions that started before `description` changed), `undated`
      (root sessions with no confirmed start), else `no_session`.

    `excluded` always has foreign evidence: neutral rows (vanished,
    unresolvable, relative, outside any rival) never exclude.

    MOVES ARE GATED APART FROM THE READ: `past_ledger_tail` (sessions found
    in no record while a prune ledger is cut) takes no part in the order
    above, so such rows read like `unattributed` ones. Any of them sets
    `moves_gated`: no defaulted rekey (`rekey_default` False even when
    `verified`), no whole-bucket command, and a rekey without
    `--from-another-repository` is refused, since those sessions may have
    been recorded at another folder.

    Returns a `BucketVerdict` (read, rekey_default, state, reason, counts,
    sessions_counted, moves_gated): `read` is `state` being `verified` or
    `included_unverified`; `rekey_default` is `verified` and not
    `moves_gated`; `state` is `verified`, `included_unverified`,
    `unproven` or `excluded`; `reason` keys `_UNPROVEN_CAUSES` (None
    when read); `counts` holds the evidence and census counts. Pure: no
    I/O.
    """
    counts: Dict[str, Any] = {
        **dict.fromkeys(_SESSION_CENSUS_KEYS, 0),
        **(sessions or {}),
        **evidence,
    }
    contained = evidence.get("contained_rows", 0)
    if evidence.get("foreign_rows", 0):
        state, reason = ("unproven" if contained else "excluded"), "foreign_rows"
    elif counts["elsewhere"]:
        own = contained or counts["here"]
        state = "unproven" if own else "excluded"
        reason = "recorded_elsewhere"
    elif contained:
        state, reason = "verified", None
    elif counts["here"]:
        state, reason = "included_unverified", None
    else:
        state = "unproven"
        reason = (
            "subfolder_launch" if counts["subfolder"]
            else "description_newer" if counts["description_newer"]
            else "undated" if counts["undated"]
            else "no_session"
        )
    read = state in ("verified", "included_unverified")
    # A DEFAULTED REKEY MOVES THE WHOLE BUCKET, so it needs file rows that
    # place it here (`verified`). A bucket read on session evidence alone
    # (`included_unverified`) can carry many rows no session places, so it
    # moves only with an explicit --to the user has read.
    # READS AND MOVES ARE TWO SWITCHES: a session a cut ledger may have placed
    # elsewhere leaves the read as it is (it reads like an unattributed row),
    # but the bucket moves only with approval, never by default.
    moves_gated = bool(counts["past_ledger_tail"])
    rekey_default = state == "verified" and not moves_gated
    # Positional, in field order: read, rekey_default, state, reason, counts,
    # sessions_counted, moves_gated.
    return BucketVerdict(
        read,
        rekey_default,
        state,
        reason,
        counts,
        sessions is not None,
        moves_gated,
    )


def census_is_skipped(evidence: Dict[str, int]) -> bool:
    """Whether the session census is skipped for a bucket with this file-row
    evidence (`bucket_evidence`): rows that already show another owner
    decide the verdict, so `decide_bucket` is given no census (None)."""
    return bool(evidence["foreign_rows"])


def _census_part(verdict: BucketVerdict) -> Optional[Dict[str, int]]:
    """The session census counts of a verdict, or None when it was skipped."""
    if not verdict.sessions_counted:
        return None
    return {key: verdict.counts[key] for key in _SESSION_CENSUS_KEYS}


def _evidence_part(verdict: BucketVerdict) -> Dict[str, int]:
    """The file-row evidence counts of a verdict (`bucket_evidence`)."""
    return {key: verdict.counts[key] for key in BUCKET_EVIDENCE_KEYS}


# Which memories `project-id rekey --only-placed-here` moves
# (`database.placed_memory_split`), as every notice and the CLI name them.
PLACED_MEMORIES = (
    "the memories placed in this checkout (every file row in it, or written by "
    "a session recorded here with no file row elsewhere)"
)

# The unproven reasons whose evidence places rows in another checkout too:
# such a bucket is shared, so no surface offers a whole-bucket move.
SHARED_BUCKET_REASONS = frozenset({"foreign_rows", "recorded_elsewhere"})


def _warn_legacy_unproven(
    store: str,
    candidate: str,
    target: str,
    memories: int,
    file_paths: int,
    cause: str,
    shared: bool = False,
    placed_command: Optional[str] = None,
    unattributed: int = 0,
    repository: bool = True,
    gated: int = 0,
) -> None:
    """Disclose an UNPROVEN legacy bucket, once per process per bucket, with
    the reason it was not read (`_unproven_cause`). A `shared` bucket
    (`SHARED_BUCKET_REASONS`) gets no whole-bucket command: that move takes
    every row, the other checkout's too; it gets `placed_command`, the move
    of only the memories placed here, when there is one. `unattributed`
    counts its memories no recorded session wrote, which another checkout
    with the same folder name may have written. `gated` counts its
    memories from sessions a cut prune ledger may have placed elsewhere
    (`BucketVerdict.moves_gated`): such a bucket gets no whole-bucket
    command either. `repository` False (git names no repository for the
    session's folder) says "this folder's" where the text says "this
    repository's"."""
    if _LEGACY_NOTICES_QUIET.get():
        return
    key = (store, candidate)
    if key in _UNPROVEN_WARNED:
        return
    _UNPROVEN_WARNED.add(key)
    if (unattributed or gated) and not shared:
        # This warning states the count, so a rekey run's note does not again.
        _UNPROVEN_WARNED.add((store, candidate, "unproven_unattributed"))
    whose = "this repository's" if repository else "this folder's"
    logger.warning(
        "legacy project bucket %r holds %d memor%s and %d file path%s, but "
        "%s, so it is NOT in this read scope: its folder name alone does not "
        "show that the rows are %s.%s",
        candidate,
        memories,
        "y" if memories == 1 else "ies",
        file_paths,
        "" if file_paths == 1 else "s",
        cause,
        whose,
        (
            " Its rows include another checkout's, and a move takes the whole "
            "bucket, that checkout's rows with it: move it only with the "
            f"user's approval that every row is {whose}, passing "
            "--from-another-repository to `project-id rekey`."
            + (
                _preview_clause(
                    f"To move only {PLACED_MEMORIES}, preview it with:",
                    candidate, target, placed_command,
                )
                if placed_command
                else ""
            )
            if shared
            else _gated_move_clause(
                gated, unattributed, whose, candidate, target, placed_command,
            )
            if gated
            else (
                f" {unattributed} of its memories came from no recorded session "
                "and may have been written by a different checkout with the same "
                "folder name: "
                "a move takes them with the bucket, so move it only with the "
                f"user's approval that every row is {whose}."
                if unattributed
                else ""
            ) + _preview_clause(
                "If they are, preview the move with:", candidate, target,
                runnable_rekey_command(candidate, target, db_path=store),
            )
        ),
    )


# Why a bucket is named with no rekey command when a cut prune ledger may
# have placed some of its sessions elsewhere; a notice puts its own lead first.
_LEDGER_GATE_REASON = (
    " some of its memories came from sessions "
    "found in no session record while a prune ledger is longer than the part "
    "read or has lost lines, so they may have been written at another folder; "
    "this gate applies to every project with sessions recorded in this Claude "
    "config folder and stays once a prune ledger has lost lines. Moving it takes `--from-another-repository`, "
    "only with the user's approval that the rows are this repository's."
)


def _gated_move_clause(
    gated: int,
    unattributed: int,
    whose: str,
    candidate: str,
    target: str,
    placed_command: Optional[str],
) -> str:
    """The sentence a notice ends with for a bucket whose moves are gated
    (`BucketVerdict.moves_gated`): its rows MAY have been written elsewhere,
    which nothing proves either way, so no whole-bucket command is offered."""
    return (
        f" {gated} of its memories came from sessions found in no session "
        "record while a prune ledger is longer than the part read or has "
        "lost lines"
        + (f", and {unattributed} from no recorded session" if unattributed else "")
        + ", so they may have been written at another folder: no whole-bucket "
        "move is offered, and a move of it takes --from-another-repository, "
        f"only with the user's approval that every row is {whose}. This gate "
        "applies to every project with sessions recorded in this Claude config "
        "folder and stays once a prune ledger has lost lines."
        + (
            _preview_clause(
                f"To move only {PLACED_MEMORIES}, preview it with:",
                candidate, target, placed_command,
            )
            if placed_command
            else ""
        )
    )


def _warn_legacy_gated_read(
    store: str,
    candidate: str,
    target: str,
    counts: Dict[str, Any],
    placed_command: Optional[str] = None,
) -> None:
    """Disclose, once per process per bucket, a legacy bucket that is READ
    (`verified` or `included_unverified`) but whose moves are gated
    (`BucketVerdict.moves_gated`): the read is as it would be without the
    cut ledger, and only the move needs approval."""
    if _LEGACY_NOTICES_QUIET.get():
        return
    key = (store, candidate, "gated")
    if key in _UNPROVEN_WARNED:
        return
    _UNPROVEN_WARNED.add(key)
    where = "folder" if counts.get("no_repository") else "repository"
    logger.warning(
        "legacy project bucket %r is in this read scope (%s).%s",
        candidate,
        (
            f"its file rows place it here, {counts['contained_rows']} under this {where}"
            if counts.get("contained_rows")
            else f"{counts['here']} of its memories came from sessions recorded here"
        ),
        _gated_move_clause(
            counts["past_ledger_tail"], counts["unattributed"],
            f"this {where}'s", candidate, target, placed_command,
        ),
    )


def _warn_legacy_unattributed(
    store: str, candidate: str, target: str, counts: Dict[str, Any]
) -> None:
    """Disclose a legacy bucket read on session evidence alone
    (`included_unverified`) that holds rows no session record places, once
    per process per bucket. Such a row reads like this repository's own,
    though nothing shows it is (`_legacy_session_census`'s limit). A
    `verified` bucket's rows are placed by its file rows instead, so it gets
    the informational line (`_note_verified_unattributed`)."""
    if _LEGACY_NOTICES_QUIET.get():
        return
    key = (store, candidate, "unattributed")
    if key in _UNPROVEN_WARNED:
        return
    _UNPROVEN_WARNED.add(key)
    logger.warning(
        "legacy project bucket %r is in this read scope because %d of its "
        "memories came from sessions recorded here, but %d of its memories "
        "came from no recorded session, so nothing shows they are this "
        "repository's.%s",
        candidate,
        counts["here"],
        counts["unattributed"],
        _preview_clause(
            "If every row belongs here, preview the move to this repository's "
            "id with:", candidate, target,
            runnable_rekey_command(candidate, target, db_path=store),
        ),
    )


def _note_verified_unattributed(store: str, candidate: str, counts: Dict[str, Any]) -> None:
    """Say, once per process per bucket, how many memories of a `verified`
    legacy bucket came from no recorded session. The bucket's file rows place
    the whole bucket here (`decide_bucket`), so they are read and a defaulted
    rekey moves them. The line states that and asks the user to do nothing.
    It is logged at WARNING only so the CLI shows it: the CLI configures no
    handler, and `logging.lastResort` prints WARNING and above. Its key is
    its own, so a bucket that turns from `included_unverified` to
    `verified` in one process still gets this line after the warning."""
    if _LEGACY_NOTICES_QUIET.get():
        return
    key = (store, candidate, "verified_unattributed")
    if key in _UNPROVEN_WARNED:
        return
    _UNPROVEN_WARNED.add(key)
    logger.warning(
        "legacy project bucket %r is in this read scope because its file rows "
        "place it here (%d under this repository, none elsewhere); %d of its "
        "memories came from no recorded session and are read, and moved by "
        "its rekey, with it",
        candidate,
        counts["contained_rows"],
        counts["unattributed"],
    )


def _may_be_earlier_name(bucket: str, scope: str) -> bool:
    """Whether canonical `bucket` may name the repository canonical `scope`
    names, renamed or transferred: the same host, and the same owner (its
    path before the repository name) or the same repository name."""
    if not (is_canonical(bucket) and is_canonical(scope)):
        return False
    theirs, ours = bucket.split("/"), scope.split("/")
    if len(theirs) < 3 or len(ours) < 3 or theirs[0] != ours[0]:
        return False
    return theirs[1:-1] == ours[1:-1] or theirs[-1] == ours[-1]


def _note_case_variant_id(store: str, bucket: str, scope: str, memories: int) -> None:
    """Name, once per process, a populated canonical bucket whose id differs
    from this checkout's only by letter case
    (`PACTMemory._case_variant_ids`). It is not read and gets no command:
    only a github.com remote's path is lower-cased in the id, so on any other
    host the two spellings may be two repositories."""
    if _LEGACY_NOTICES_QUIET.get():
        return
    key = ("canonical_case", store, bucket, scope)
    if key in _CASE_VARIANT_WARNED:
        return
    _CASE_VARIANT_WARNED.add(key)
    logger.warning(
        "project bucket %r holds %d memor%s and differs from this checkout's "
        "id %r only by letter case, so it is NOT in this read scope: ids are "
        "compared exactly and only a github.com remote's path is lower-cased, "
        "so on another host the two spellings may be two repositories. If "
        "they are one repository, give every checkout one id "
        "by writing it to `<git-common-dir>/pact-project-id` in each (a pin). "
        "No rekey command is offered: moving the bucket takes "
        "`--from-another-repository`, only with the user's approval that the "
        "rows are this repository's.",
        bucket,
        memories,
        "y" if memories == 1 else "ies",
        scope,
    )


def _note_earlier_canonical(
    store: str, bucket: str, scope: str, memories: int, linked: int,
    command: Optional[str], in_submodules: int = 0, by_sessions: int = 0,
    unattributed: int = 0, origin_named: bool = False, pinned_over: bool = False,
    causes: Tuple[str, ...] = (), past_ledger_tail: int = 0,
) -> None:
    """Name, once per process, a canonical bucket that may be this repository
    under an earlier id (`PACTMemory._earlier_canonical_buckets`), with the
    command that moves it into this checkout's id. `memories` is the
    bucket's memory count, `linked` those linked to a file in this checkout
    outside its submodules, `in_submodules` its file rows inside one; such a
    bucket gets no command. `by_sessions`, for a bucket named by sessions
    alone (`_may_be_earlier_name`), counts its memories written by sessions
    recorded at this checkout, `unattributed` those no recorded session
    wrote, and `past_ledger_tail` those from sessions found in no session
    record while a prune ledger is cut.
    `origin_named` is for the bucket this checkout's own origin names while
    a pin gives the checkout another id and nothing places its rows here: it
    is named with no command. `pinned_over` is for that same origin-named
    bucket when file rows or sessions do place it here: it is named as the id
    the pin overrides, never as an earlier name. `causes`, for a bucket with
    no command, is why (`_EARLIER_NO_COMMAND_CAUSE`); the notice names each
    that holds. A bucket with no memories is not named."""
    if _LEGACY_NOTICES_QUIET.get() or not memories:
        return
    key = (store, bucket, scope)
    if key in _EARLIER_CANONICAL_WARNED:
        return
    _EARLIER_CANONICAL_WARNED.add(key)
    if origin_named:
        logger.warning(
            "project bucket %r holds %d memor%s and is the id this checkout's "
            "own origin names. The pin gives this checkout the id %r instead, "
            "so that bucket is NOT in this read scope. No file row and no "
            "session recorded at this checkout places its rows here, and "
            "another clone of the same origin may be using it, so no rekey "
            "command is offered: moving it takes `--from-another-repository`, "
            "only with the user's approval that the rows are this repository's.",
            bucket,
            memories,
            "y" if memories == 1 else "ies",
            scope,
        )
        return
    # WHAT THE BUCKET IS TO THIS CHECKOUT: the id its own origin names, which
    # the pin overrides, or else a possible earlier id.
    pinned = (
        f"It is the id this checkout's own origin names, and the pin gives "
        f"this checkout the id {scope!r} instead"
    )
    if in_submodules:
        logger.warning(
            "project bucket %r holds %d memor%s, %d linked to files in this "
            "checkout outside its submodules (at least one saved after this "
            "checkout was cloned). %d of its file rows %s in a submodule of "
            "this checkout, so it may be that submodule's bucket, and a "
            "whole-bucket rekey would move those rows too, so no rekey command "
            "is offered. %s, so it is NOT in this read scope.%s",
            bucket,
            memories,
            "y" if memories == 1 else "ies",
            linked,
            in_submodules,
            "lies" if in_submodules == 1 else "lie",
            pinned if pinned_over else (
                "It may be this repository under an earlier id, but it is not "
                f"this checkout's id {scope!r}"
            ),
            " Also," + _LEDGER_GATE_REASON if "ledger_cut" in causes else "",
        )
        return
    if by_sessions and not linked:
        logger.warning(
            "project bucket %r holds %d memor%s, %d written by sessions recorded "
            "at this checkout and none by sessions recorded at another%s%s, so "
            "it is NOT in this read scope.%s",
            bucket,
            memories,
            "y" if memories == 1 else "ies",
            by_sessions,
            (
                f"; {unattributed} of its memories came from no recorded session, "
                "so nothing shows they are this repository's"
                if unattributed else ""
            )
            + (
                f"; {past_ledger_tail} of its memories came from sessions found "
                "in no session record while a prune ledger is longer than the "
                "part read or has lost lines, so they may have been recorded "
                "at another folder"
                if past_ledger_tail else ""
            ),
            ". " + pinned if pinned_over else (
                ", and its name shares this checkout's host and its owner or "
                "repository name. It may be an earlier name of this repository "
                f"(a rename or transfer), but it is not this checkout's id {scope!r}"
            ),
            _preview_clause(
                "If its rows are this repository's, preview the move with:",
                bucket, scope, command,
            ) if command is not None else _no_command_clause(causes),
        )
        return
    logger.warning(
        "project bucket %r holds %d memor%s, %d linked to files in this "
        "checkout (at least one saved after this checkout was cloned), and "
        "none of its file rows names an existing file outside it. %s, so it "
        "is NOT in this read scope.%s",
        bucket,
        memories,
        "y" if memories == 1 else "ies",
        linked,
        pinned if pinned_over else (
            "It may be this repository under an earlier id, but it is not "
            f"this checkout's id {scope!r}"
        ),
        _preview_clause(
            "If its rows are this repository's, preview the move with:",
            bucket, scope, command,
        ) if command is not None else _no_command_clause(causes),
    )


def _no_command_clause(causes: Tuple[str, ...]) -> str:
    """How an earlier-id notice ends when no command is offered: each cause
    in `causes` that a notice states here (sessions alone, a cut ledger), or,
    with neither, that the id fails the write rule (`runnable_rekey_command`)."""
    text = (
        " No rekey command is offered: sessions alone cannot tell a "
        "rename from a save into another repository, so moving it "
        "takes `--from-another-repository`, only with the user's "
        "approval that the rows are this repository's."
        if "sessions_alone" in causes else ""
    )
    if "ledger_cut" in causes:
        text += (" Also," if text else " No rekey command is offered:") + _LEDGER_GATE_REASON
    return text or (
        " No rekey command is offered: its id fails the check every project id "
        "written to the store passes, so a rekey of it cannot run."
    )


def _warn_case_variant(
    store: str, legacy: str, variants: list, target: str, gated: frozenset = frozenset()
) -> None:
    """DISCLOSE a suppressed case-variant candidate, once per process.

    A fold suppression that is not reported is silent loss: the operator's
    own pre-upgrade bucket can be visible in `project-id show`'s census and
    absent from every read with no explanation. Naming the bucket and the
    literal rekey command is the difference between a deliberate non-binding
    and a lost bucket. The bucket is NEVER read here.
    """
    if _LEGACY_NOTICES_QUIET.get():
        return
    key = (store, tuple(variants))
    if key in _CASE_VARIANT_WARNED:
        return
    # A RUN THAT IS ALREADY ONE VARIANT'S PREVIEW does not print that
    # preview again (`_preview_clause`), and it does not spend the notice:
    # the next read still owes that variant's command.
    previewing = _REKEY_PREVIEW.get()
    listed = [variant for variant in variants if previewing != (variant, target)]
    if len(listed) == len(variants):
        _CASE_VARIANT_WARNED.add(key)
    # A VARIANT `gated` NAMES (rows a cut ledger may have placed elsewhere)
    # is offered no command, as a gated legacy bucket is offered no whole move.
    held = [variant for variant in listed if variant in gated]
    listed = [variant for variant in listed if variant not in gated]
    logger.warning(
        "the legacy project basename %r matches stored bucket(s) %s only by "
        "case, and this filesystem distinguishes case, so none is in this "
        "read scope: on a case-sensitive filesystem those are different "
        "projects, not one project spelled differently.%s%s",
        legacy,
        ", ".join(repr(variant) for variant in variants),
        (
            " If a bucket belongs to this project, preview the move with: "
            + _printed_rekey_remedy(
                [runnable_rekey_command(variant, target, db_path=store) for variant in listed]
            )
        ) if listed else "",
        (
            " No rekey command is offered for "
            + ", ".join(repr(variant) for variant in held)
            + ":" + _LEDGER_GATE_REASON
        ) if held else "",
    )


_DECLINE_CAUSES = {
    "gitfile_redirect": (
        "git does not confirm this checkout as a worktree of the repository "
        "git reports for it"
    ),
    "origin_unreadable": "git could not read the repository's origin remote",
    "origin_unrepresentable": (
        "no single project id can be read from the repository's origin"
    ),
    "broken_git_marker": (
        "the directory is at or below a `.git` marker git could not answer for"
    ),
    "no_working_tree": "git gives no working tree for the repository",
    "submodule_checkout": (
        "the checkout is a submodule, so its folder name is chosen by the "
        "superproject's .gitmodules"
    ),
    "declaration_unresolved": "the declared directory could not be resolved",
}

# THE REMEDY FOR A DECLINE NO PIN CAN FIX. A pin is offered only when the
# decline names the override file that would fix it; every other cause names
# its own remedy, so an unworkable `<git-common-dir>` pin is never printed.
_UNPINNABLE_REMEDIES = {
    "origin_unreadable": (
        "Check that git can read the repository's config here: "
        "`git config --get remote.origin.url` run here prints git's own reason."
    ),
    "broken_git_marker": (
        "Check that git is installed and can read the repository here: "
        "`git rev-parse --git-dir` run here prints git's own reason."
    ),
    "no_working_tree": (
        "Run from a checkout with a working tree; a bare repository has none. "
        "Otherwise, `git rev-parse --show-toplevel` run in the declined "
        "directory prints git's own reason."
    ),
    "declaration_unresolved": (
        "Set CLAUDE_PROJECT_DIR to an existing project root."
    ),
}

# THE REDIRECT'S REMEDY IS THE MARKER, AND IT NAMES NO PIN PATH. The common
# dir a redirect could name belongs to the repository the `.git` file points
# AT, and a forged pointer looks exactly like a user's own
# `--separate-git-dir` layout, so no reader of this text can judge whether a
# pin there is safe. Pinning one's own layout is the USER's decision,
# described in the memory skill.
# No removal advice: a worktree the user moved and a separate-git-dir layout
# are git's own layouts that refuse here too.
_REDIRECT_REMEDY = (
    "Check that git can answer for this checkout (`git rev-parse --git-dir`, "
    "`git worktree list`), or run from the repository the `.git` points at. "
    "A `git init --separate-git-dir` layout of your own is a user decision: "
    "see the pact-memory skill."
)

# The repair sentence prints only when git's listing shows the move
# (REDIRECT_MOVED): `git worktree repair` run in a COPY of a worktree, or in
# a forged pointer at a live one, re-registers that directory and
# unregisters the honest checkout.
_REDIRECT_MOVED_REMEDY = (
    _REDIRECT_REMEDY + " A linked worktree you moved is re-registered by "
    "running `git worktree repair` in it; the user runs that, not an agent."
)

# A working tree named elsewhere is the repository's own setting, so the
# remedy names the setting and not the marker.
_REDIRECT_WORK_TREE_REMEDY = (
    "The repository's `core.worktree` setting names that other folder. The "
    "user can unset it (`git config --unset core.worktree`, run here) so "
    "this folder is the working tree again, or work from the folder it names, "
    "which is read as whatever repository holds that folder; an agent does "
    "not change the setting."
)


def _folded_payload_project(payload_id: Any) -> Any:
    """A caller's `project_id` through `database.folded_github_id`, the fold
    a rekey target takes too. Raises PayloadIdRefusedError for a value it
    refuses (see its docstring), and for a url typed as an id
    (`validate_project_id_for_write`). Both are refused here, before the
    folder-name bucket guard, so a url is bad input in every checkout and
    never reads as a refused write into a folder-name bucket."""
    try:
        folded = folded_github_id(payload_id, "project_id")
    except ValueError as exc:
        raise PayloadIdRefusedError(f"{exc} Nothing was written.") from None
    if isinstance(folded, str):
        try:
            validate_project_id_for_write(folded)
        except ValueError as exc:
            raise PayloadIdRefusedError(str(exc)) from None
    return folded


def _decline_cause(token: Optional[str], cause_detail: Optional[str]) -> Optional[str]:
    """The cause a decline prints: its reason's sentence (`_DECLINE_CAUSES`)
    with the decline's own detail appended, or None for no known reason.
    A folder-name id declined because git could not read `core.bare` is an
    `origin_unreadable` decline whose origin was never the problem, so its
    detail is the whole cause."""
    if cause_detail == project_identity.BARE_UNREAD_DETAIL:
        return cause_detail
    cause = _DECLINE_CAUSES.get(token) if token else None
    if cause is not None and cause_detail:
        cause = f"{cause}; {cause_detail}"
    return cause


# The remedy of a `core.bare` read that failed (`_decline_cause`), when no
# override file is named.
_BARE_UNREAD_REMEDY = (
    "Check that git can read the repository's config here: "
    "`git config --local --get core.bare` run here prints git's own reason."
)


def _decline_remedy(
    record: Optional[dict], cause_detail: Optional[str] = None
) -> Optional[str]:
    """The remedy a decline cause prints, or None when the cause has none:
    one cause, one remedy, on every verb and route that reports it.

    A redirect names its marker (`_REDIRECT_REMEDY`), and adds the repair
    sentence only when its detail is the moved worktree's
    (`_REDIRECT_MOVED_REMEDY`); a working tree named elsewhere names the
    setting (`_REDIRECT_WORK_TREE_REMEDY`); a decline that names the override file that
    would fix it offers that file; any other cause takes its own
    `_UNPINNABLE_REMEDIES` entry.
    """
    token = (record or {}).get("reason")
    if isinstance(cause_detail, _OwnershipDetail):
        # The detail names the fix itself.
        return None
    if token == "gitfile_redirect":
        if cause_detail == _REDIRECT_CAUSE_DETAILS[REDIRECT_MOVED]:
            return _REDIRECT_MOVED_REMEDY
        if cause_detail == _REDIRECT_CAUSE_DETAILS[REDIRECT_WORK_TREE_ELSEWHERE]:
            return _REDIRECT_WORK_TREE_REMEDY
        return _REDIRECT_REMEDY
    override_path = (record or {}).get("override_path")
    if cause_detail == project_identity.BARE_UNREAD_DETAIL:
        # The core.bare read is the cause's own remedy from every checkout;
        # a pin, where one would fix it, follows as the alternative.
        if override_path is None:
            return _BARE_UNREAD_REMEDY
        return f"{_BARE_UNREAD_REMEDY} {_pin_remedy(override_path)}"
    if override_path is not None:
        return _pin_remedy(override_path)
    return _UNPINNABLE_REMEDIES.get(token)


def _pin_remedy(override_path: Any) -> str:
    """The remedy that has the user write a canonical id to `override_path`."""
    return f"Ask the user to write a canonical id to {str(override_path)!r}."


def _warn_declined(
    record: Optional[dict],
    root: Any = None,
    detail: Optional[str] = None,
    cause_detail: Optional[str] = None,
) -> None:
    """Log ONE decline warning with its real cause, never a generic origin claim.

    The generic sentence ("an origin remote that could not be read or
    represented") is WRONG for a forged `.git` marker or a broken repository,
    and sent the operator to inspect a remote that was not the problem. The
    structured token knows the cause, so the message uses it and falls back
    to the generic sentence only when no reason was recorded. `detail` names
    the rung's own facts (which declaration, which path); `cause_detail` is
    the decline's own fixed sentence, appended to the cause.
    """
    token = (record or {}).get("reason")
    cause = _decline_cause(token, cause_detail)
    if cause is None:
        cause = (
            "the repository at %r has an origin remote that could not be "
            "read or represented as a project id" % (str(root),)
        )
    if detail:
        cause = f"{cause} ({detail})"
    remedy = _decline_remedy(record, cause_detail)
    # A declaration that names no directory ends that rung only.
    following = (
        " The working directory is asked next."
        if token == "declaration_unresolved"
        else ""
    )
    logger.warning(
        "%s, so no project id was derived.%s%s%s",
        cause,
        f" {remedy}" if remedy else "",
        _show_remedy(" Run the `project-id show` verb to inspect the detected identity."),
        following,
        extra={"pact_identity_decline": True, **_IDENTITY_RECORD},
    )


# Marks a warning the identity RESOLUTION logs (a decline, a HOME landing, an
# ignored override, a remote-helper folder name, an unresolved declaration),
# as against one a store read logs: `is_identity_record` tells them apart.
_IDENTITY_RECORD = {"pact_identity": True}


def is_identity_record(record: logging.LogRecord) -> bool:
    """Whether `record` is an identity-resolution warning (`_IDENTITY_RECORD`).
    A caller that does not use the canonical id can hold those apart from the
    store's own warnings, which it should still show."""
    return getattr(record, "pact_identity", False) is True


def is_decline_record(record: logging.LogRecord) -> bool:
    """Whether `record` is an identity decline warning (`_warn_declined`).
    A caller that does not use the canonical id holds that warning apart
    from every other one by it. The attribute name is spelled here and in
    `_warn_declined` only."""
    return getattr(record, "pact_identity_decline", False) is True


def _decline(
    source: str,
    reason: str,
    *,
    label: Optional[str] = None,
    override_path: Optional[str] = None,
    root: Optional[Path] = None,
    legacy: Optional[str] = None,
    pre_change_name: Optional[str] = None,
    override_ignored: Optional[dict] = None,
    detail: Optional[str] = None,
    cause_detail: Optional[str] = None,
    broken_marker: Optional[Path] = None,
) -> "_DetectedIdentity":
    """THE ONE PLACE a resolver decline is built and reported.

    `source` is the rung token recorded in `decline_reason`; `label` is the
    `source` the result discloses, `"unresolved"` unless the rung keeps its
    own label (the declared rungs do). Logs exactly one warning.
    `broken_marker` is the `.git` a `broken_git_marker` decline rests on:
    when git refuses that repository for its owner, the decline says so and
    names the fix (`_dubious_ownership_detail`).
    """
    if cause_detail is None and _owner_refused(reason, broken_marker):
        cause_detail = _dubious_ownership_detail(marker_folder(broken_marker))
    record = decline_record(reason, override_path, source)
    _warn_declined(record, root, detail, cause_detail)
    return _DetectedIdentity(
        project_id=None,
        source=label or "unresolved",
        legacy_basename=legacy,
        override_ignored=override_ignored,
        identity_root=root,
        decline_reason=record,
        pre_change_name=pre_change_name,
        decline_detail=cause_detail,
    )


def _decline_detected(
    identity: "RootIdentity",
    source: str,
    *,
    label: Optional[str] = None,
    root: Optional[Path] = None,
    legacy: Optional[str] = None,
    pre_change_name: Optional[str] = None,
) -> "_DetectedIdentity":
    """`_decline` for a decline `detect_id_for_root` already named.

    That layer does not know which rung called it, so its record carries no
    `source`; the rung supplies it here.
    """
    reason = identity.decline_reason or {}
    return _decline(
        source,
        reason.get("reason") or "origin_unrepresentable",
        label=label,
        override_path=reason.get("override_path"),
        root=root,
        legacy=legacy,
        pre_change_name=pre_change_name,
        override_ignored=identity.override_ignored,
        cause_detail=getattr(identity, "detail", None),
    )


# Where the `.git` marker a decline rests on is, the marker's path following:
# it may sit in a parent of the declined directory, so the decline names it.
_MARKER_CLAUSE = "the `.git` marker is "

# `_root_guard`'s default for `toplevel`: the caller holds no answer, so the
# guard asks git itself.
_TOPLEVEL_UNASKED: Any = object()

# The default for `listing` in `main_repo_root`, `root_check_refusal` and
# the redirect check: the caller holds no worktree listing, so the check
# asks git itself.
_LISTING_UNASKED: Any = project_identity.LISTING_UNASKED


def _root_guard(
    asked_root: Optional[Path],
    common_dir: Optional[Path],
    source: str,
    *,
    label: Optional[str] = None,
    root: Optional[Path] = None,
    toplevel: Any = _TOPLEVEL_UNASKED,
    no_working_tree_detail: Optional[str] = None,
    git_dir: Any = None,
) -> "Optional[_DetectedIdentity]":
    """The repository guards every rung runs before it derives an id.

    1. No common dir, but a `.git` marker git could not answer for: a broken
       repository, not an umbrella folder -> `broken_git_marker`.
    2. A linked-worktree shape that `git worktree list` does not back (a
       forged `.git` file naming another repository's worktree admin dir),
       or one git gave no evidence for (`_worktree_redirect_cause`)
       -> `gitfile_redirect`, with the detail of that one cause.
    3. A common dir git answers for, but git gives no toplevel for the root
       -> `no_working_tree`. Every rung reaches this shape (the cwd-marker
       rung through a `GIT_CEILING_DIRECTORIES` entry at the checkout root),
       so it is checked here, not per rung.

    `toplevel` is the caller's `--show-toplevel` answer for `asked_root`,
    when it holds one (None: git gave none); left out, the guard asks git
    once, which only the rungs that reach the guard with a common dir pay.
    `no_working_tree_detail` keeps a rung's own wording for arm 3.

    Returns the decline, or None when the root passes. The arm is chosen by
    `_root_guard_arm`, which `root_check_refusal` asks too.
    """
    arm = _root_guard_arm(asked_root, common_dir, toplevel=toplevel, git_dir=git_dir)
    if arm is None:
        return None
    cause_detail = _REDIRECT_CAUSE_DETAILS[arm[1]] if arm[1] is not None else None
    # No override path for a redirect: the common dir is the TARGET
    # repository's.
    return _decline(
        source,
        arm[0],
        label=label,
        root=root,
        detail=(
            no_working_tree_detail or (
                f"{source}: {str(asked_root)!r} is a bare repository, or git "
                "cannot describe its working tree"
            )
            if arm[0] == "no_working_tree"
            else f"{source}: {str(asked_root)!r}; {_MARKER_CLAUSE}{str(arm[2])!r}"
            if arm[2] is not None
            else f"{source}: {str(asked_root)!r}"
        ),
        cause_detail=cause_detail,
        broken_marker=arm[2] if arm[0] == "broken_git_marker" else None,
    )


# GIT REFUSES A REPOSITORY ANOTHER USER OWNS ("dubious ownership") until it is
# listed in safe.directory; the generic "can git read it" remedy hides that.
class _OwnershipDetail(str):
    """A decline detail that names its own remedy (dubious ownership). The
    type, not the wording, tells `_decline_remedy` to add no generic one."""


def _dubious_ownership_detail(repository: Path) -> str:
    """The cause and fix for a repository git refuses for its owner. The fix
    is the user's to run: safe.directory is git's guard against acting on a
    repository another user owns. A path holding a control character is
    not printed (`_starts_a_log_line`); the command names it instead."""
    path = str(repository)
    target = (
        "<this repository's path>` (the path holds a control character, so it "
        "is not printed in this line)"
        if _starts_a_log_line(path)
        else f"{shlex.quote(path)}`"
    )
    return _OwnershipDetail(
        "git refuses it as owned by another user (dubious ownership); if the "
        "user trusts this repository, the user, not an agent, runs "
        f"`git config --global --add safe.directory {target}"
    )


def _root_guard_arm(
    asked_root: Optional[Path],
    common_dir: Optional[Path],
    *,
    toplevel: Any = _TOPLEVEL_UNASKED,
    listing: Any = _LISTING_UNASKED,
    git_dir: Any = None,
) -> Optional[Tuple[str, Optional[str], Optional[Path]]]:
    """THE ONE PLACE the root guard's arm is chosen, in the order
    `_root_guard` lists them, for `_root_guard` and `root_check_refusal`
    alike: (reason,
    redirect cause, `.git` marker) for the arm that declines `asked_root`,
    or None when the root passes.

    The redirect cause is `_worktree_redirect_cause`'s answer, None for the
    other arms. The marker is the `.git` git's discovery reaches from
    `asked_root` (`find_git_marker`), at or above it, for the two arms that
    rest on one (a broken marker and a redirect), else None. `toplevel` and
    `listing` are the caller's answers when it holds them, as in
    `_root_guard` and `_worktree_redirect_cause`; so is `git_dir`, git's
    git dir for `asked_root`, which is asked only when no other cause was
    found."""
    if common_dir is None:
        marker = _unanswerable_repository(asked_root) if asked_root is not None else None
        if marker is None:
            return None
        return "broken_git_marker", None, marker
    # ONE TOPLEVEL QUESTION per guard: arm 2 needs it for a linked-worktree
    # shape and arm 3 needs it always, so it is asked here once and shared.
    if toplevel is _TOPLEVEL_UNASKED:
        toplevel = (
            _git_rev_parse(str(asked_root), "--show-toplevel")
            if asked_root is not None
            else None
        )
    cause = (
        _worktree_redirect_cause(
            asked_root, common_dir,
            toplevel=Path(toplevel) if toplevel else None, listing=listing,
        )
        if asked_root is not None
        else None
    )
    if cause is None and asked_root is not None:
        # The root finder gives no top level for this shape, so git is asked.
        named = toplevel or _git_rev_parse(str(asked_root), "--show-toplevel")
        if named and _work_tree_elsewhere(git_dir or _git_dir_asked_at(asked_root), named):
            cause = REDIRECT_WORK_TREE_ELSEWHERE
    if cause is not None:
        return "gitfile_redirect", cause, find_git_marker(asked_root)
    if toplevel is None:
        return "no_working_tree", None, None
    return None


def _owner_refused(reason: str, marker: Optional[Path]) -> bool:
    """Whether a `broken_git_marker` decline rests on a repository git refuses
    for its owner, so the decline names the safe.directory fix
    (`_dubious_ownership_detail`). THE ONE RULE `_decline` and
    `root_check_refusal` share."""
    return (
        reason == "broken_git_marker"
        and marker is not None
        and project_identity.git_refuses_ownership(marker_folder(marker))
    )


def root_check_refusal(
    asked_root: Path, common_dir: Optional[Path], *, listing: Any = _LISTING_UNASKED,
) -> Optional[Tuple[str, Optional[str]]]:
    """The cause and the remedy `_root_guard` gives when it declines
    `asked_root`, as one sentence each, or None when the root passes. The
    arm is `_root_guard_arm`'s, as for `_root_guard`; nothing is logged.

    `listing` is the caller's `project_identity.worktree_records` answer for `--git-dir
    <common_dir>`, when it holds one, for the redirect check; left out, the
    check asks git."""
    arm = _root_guard_arm(asked_root, common_dir, listing=listing)
    if arm is None:
        return None
    cause_detail = _REDIRECT_CAUSE_DETAILS[arm[1]] if arm[1] is not None else None
    # A repository git refuses for its owner: the cause names the fix, and
    # there is no other remedy (`_decline_remedy` of an ownership detail).
    owner = cause_detail is None and _owner_refused(arm[0], arm[2])
    shown = _dubious_ownership_detail(marker_folder(arm[2])) if owner else cause_detail
    cause = _DECLINE_CAUSES[arm[0]]
    if shown:
        cause = f"{cause}; {shown}"
    if arm[2] is not None:
        cause = f"{cause} ({_MARKER_CLAUSE}{str(arm[2])!r})"
    if owner:
        return cause, None
    return cause, _decline_remedy(decline_record(arm[0], None, None), cause_detail)


def _is_live_decline(detected: "_DetectedIdentity") -> bool:
    """Whether a declared rung declined for a cause OTHER than a gone path.

    Only `declaration_unresolved` means "the declared directory is gone", the
    one case the git root is designed to answer for. Every other cause names
    a LIVE repository that refused (an unrepresentable origin, a submodule, a
    redirected `.git`): falling through to the process's own repository would
    file the declared session's memories under another project.
    """
    reason = (detected.decline_reason or {}).get("reason")
    return detected.project_id is None and reason not in (None, "declaration_unresolved")


def _is_home(root: Path) -> bool:
    """Whether `root` is the user's home directory."""
    try:
        home = _resolved(Path.home())
    except (OSError, RuntimeError):
        return False
    return os.path.normcase(str(root)) == os.path.normcase(str(home))


def _git_skips_marker(root: Path, common: Optional[Path], git_dir: Optional[str]) -> bool:
    """Whether git looked past the `.git` directory at `root`: git, asked at
    `root`, answered with a git dir that is not `root/.git`. A git dir that
    IS `root/.git` means git used it, whatever its common dir and work tree
    name. A `.git` file is never looked past (git refuses a bad gitfile).
    Inside a repository, git looks past a `.git` it cannot use, an
    unreadable one included, and answers for the repository above, a bare
    one included. With no repository above, git gives no answer, and no
    answer is no evidence: the `.git` stays a marker git cannot answer for."""
    dot_git = root / ".git"
    if common is None or not git_dir or not dot_git.is_dir():
        return False
    return os.path.realpath(git_dir) != os.path.realpath(dot_git)


def _home_checkout(
    root: Path, asked_root: Optional[Path], toplevel: Optional[str]
) -> Optional[Path]:
    """HOME, when the checkout the session is in is HOME, else None: the
    directory of the nearest `.git` marker above `asked_root`, or git's
    worktree toplevel for it, or, with neither, the identity root. A marker
    whose directory will not resolve is tested as it is spelled."""
    candidates = []
    marker = find_git_marker(asked_root) if asked_root is not None else None
    if marker is not None:
        try:
            candidates.append(_resolved(marker_folder(marker)))
        except (OSError, RuntimeError):
            candidates.append(Path(os.path.abspath(marker_folder(marker))))
    if toplevel:
        candidates.append(Path(toplevel))
    for candidate in candidates or [root]:
        if _is_home(candidate):
            return candidate
    return None


def _warn_home_landing(root: Path) -> None:
    """The HOME-landing warning, shared by every rung that can land there."""
    logger.warning(
        "project_id resolved to the HOME directory (%r); memories "
        "will be scoped to user scope %r, not a project. Run from "
        "the project directory or set CLAUDE_PROJECT_DIR. A checkout whose "
        "root is the HOME directory itself takes no repository id.",
        str(root),
        root.name,
        extra=_IDENTITY_RECORD,
    )


def _suppression_record() -> dict:
    """The record for a SUPPRESSED legacy candidate. Not a decline.

    The identity still resolves; only the pre-upgrade bucket derived from a
    submodule admin dir is kept out of the read scope, so this record never
    goes through `_decline` and its reason is not a decline token.
    `override_path` is None because the remedy is an explicit rekey, not a
    pin.
    """
    return {
        "source": "submodule_admin_dir",
        "reason": "repository_chosen_name",
        "override_path": None,
    }


def _pre_change_declared_name(
    declared_dir: str, declared_root: Optional[Path], common_dir: Optional[Path]
) -> Optional[str]:
    """What the PRE-change resolver named a LIVE declared directory.

    It compared the common dir's PARENT (not the worktree- and
    submodule-aware root) with the resolved declared path: when they differ
    it named the parent, otherwise the declared path itself. A path that
    does not exist is the gone arm, which the caller names separately.
    """
    old_main = common_dir.parent if common_dir is not None else None
    if (
        old_main is not None
        and declared_root is not None
        and os.path.normcase(str(old_main)) != os.path.normcase(str(declared_root))
    ):
        return old_main.name
    return (declared_root or Path(declared_dir)).name or None


def _legacy_suppression(
    identity_root: Optional[Path],
    common_dir: Optional[Path] = None,
) -> "tuple[Optional[dict], Optional[str]]":
    """The structured disclosure for a SUPPRESSED legacy candidate.

    A submodule admin dir supplies a REPOSITORY-CHOSEN bucket name, so the
    pre-upgrade candidate derived from it is never admitted to the read
    scope. Returning no name is not enough: the operator must be able to see
    what was suppressed and why, on the same envelope as every other
    read-scope field. Returns `(record, derived_name)` or `(None, None)`.
    """
    if identity_root is None:
        return None, None
    if common_dir is None:
        # No rung recorded the identity's common dir (a home landing, a
        # basename): git is asked at the root, which is then the folder
        # that holds the repository it names.
        common_dir = main_repo_common_dir(str(identity_root))
    if common_dir is None or not _submodule_admin_dir(common_dir):
        return None, None
    return _suppression_record(), common_dir_parent_name(common_dir)


def _disclosed_source(identity: "RootIdentity", rung_label: str) -> str:
    """The source token to disclose when a declared rung won.

    When an operator pin decided the value, the disclosure must say
    `override file`, not the declaration label: a reader who sees
    `CLAUDE_PROJECT_DIR` believes the environment chose the id, and the
    whole point of the pin is that a human chose it.
    """
    if identity.source == "override file":
        return "override file"
    if identity.detail == project_identity.REMOTE_HELPER_DETAIL:
        # The folder-name id of a remote-helper origin: disclosed as such.
        return "remote helper"
    if identity.detail == project_identity.UNUSABLE_ORIGIN_DETAIL:
        return "unusable origin"
    if identity.detail == project_identity.LOOPBACK_ORIGIN_DETAIL:
        return "loopback origin"
    return rung_label


def _declared_origin_disclosed(detected: "_DetectedIdentity", label: str) -> "_DetectedIdentity":
    """A declared rung's id read from the origin is disclosed as `origin
    remote`, as the git rung's is, so `project-id show` gives its origin's
    note; a pin, a folder name or a note-bearing origin keeps its label."""
    if detected.source == label and is_canonical(detected.project_id):
        return detected._replace(source="origin remote", declared_rung=label)
    return detected


def runnable_rekey_command(
    from_id: str, to_id: str, db_path: Any = None, only_placed: bool = False
) -> Optional[str]:
    """`render_rekey_command`, or None when rekey would refuse `from_id`.

    A printed remedy must run as printed. `project-id rekey` binds `--from`
    through the write-ingress rule, so an id that rule refuses (a control
    character, a lone surrogate, an over-long id) has no runnable command,
    and printing one would be a remedy that fails.
    """
    try:
        validate_identifier_for_write(from_id)
    except ValueError:
        return None
    return render_rekey_command(from_id, to_id, db_path=db_path, only_placed=only_placed)


def _is_default_store(db_path: Any) -> bool:
    """Whether `db_path` is the home default store, the one a command finds
    with no `--db-path` (`home_default_db_path`, which sets the store scope
    aside: inside a `--db-path` run `resolve_db_path` answers the passed
    path). Never raises: an unresolvable default is not it."""
    try:
        default = home_default_db_path()
        return default is not None and os.path.abspath(str(db_path)) == os.path.abspath(str(default))
    except Exception:  # noqa: BLE001 — a rendering helper never fails the caller
        return False


def render_rekey_command(
    from_id: str, to_id: str, db_path: Any = None, prog: Any = None,
    only_placed: bool = False, example_prog: bool = False,
) -> str:
    """The literal, SHELL-QUOTED AND RUNNABLE rekey command for one bucket.

    ONE HELPER FOR EVERY RENDER SURFACE, because a bucket id is
    STORE-INFLUENCED and this string is presented as something a user pastes
    into a shell. An unquoted id containing a space, `;`, `$` or a quote is a
    copy-paste command-injection surface.

    THE TARGET IS REQUIRED. A command that leaves `--to` to its default
    moves the bucket into whatever id the session that RUNS it resolves,
    which is another repository's id when the command is pasted elsewhere.

    EVERY VALUE IS ONE `--flag=value` ARGUMENT, so an id that begins with `-`
    (a legal folder name) is a value to argparse, never an option.

    INTERPRETER-PREFIXED, because there is no `pact-memory` executable: the
    skill's documented invocation is `python3 <skill>/scripts/cli.py`.

    `db_path` IS CARRIED WHEN IT IS NOT THE DEFAULT STORE. Without it the
    printed remedy runs against the DEFAULT store, so a bucket reported from
    `--db-path X` is "moved" in some other file and reports success. The
    default store is left out (`_is_default_store`): `--db-path` is hidden
    from `--help`, and the command finds that store without it.

    NO `--apply`: the printed command is a DRY RUN that previews the move,
    and every message printing it says so (`_APPLY_CLAUSE`), leaving the
    apply to the user.

    `example_prog` is for the --help example alone: its script path is
    double-quoted as the other examples write it, which does not protect a
    `$` or a backtick, so only the arguments after it are shell-quoted.
    """
    argv = [
        "python3",
        str(prog) if prog is not None else str(Path(__file__).parent / "cli.py"),
        "project-id",
        "rekey",
        "--from=" + from_id,
        "--to=" + to_id,
    ]
    if only_placed:
        # The move of only the memories placed in this checkout
        # (`database.placed_memory_split`), for a bucket whose whole move
        # would take another checkout's rows.
        argv.append("--only-placed-here")
    if db_path is not None and not _is_default_store(db_path):
        argv.append("--db-path=" + str(db_path))
    if example_prog:
        # A --help example: the script path is double-quoted as every other
        # example of the CLI writes it (not shell-quoted: a `$` or backtick
        # in it is not protected); the rest stays shell-quoted.
        return f'python3 "{argv[1]}" ' + shlex.join(argv[2:])
    return shlex.join(argv)


def project_candidate_rows(
    buckets: Dict[str, int],
    *,
    current_id: Optional[str],
    legacy_state: Optional[Dict[str, Any]],
    earlier: Optional[Dict[str, Optional[str]]] = None,
    declined_legacy: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """THE ONE CENSUS BUILDER: every non-empty bucket, its relation and remedy.

    A command is rendered only for a bucket this session can defend moving
    into its own id: its own legacy candidate (unless the gate excluded it,
    whose rows lie in another repository), a case variant of it, and an
    earlier canonical id of this repository (`earlier`, relation
    `earlier_id`: its file rows place it in this checkout). The session's
    own bucket and every other bucket get none, because a printed command is
    read as advice to run it.
    """
    earlier = earlier or {}
    state = legacy_state or {}
    candidate = state.get("candidate")
    variants = list(state.get("case_variant") or [])
    variant_commands = list(state.get("case_variant_rekey") or [])
    rows = []
    for bucket_id, count in sorted(buckets.items(), key=lambda item: (-item[1], item[0])):
        if bucket_id == current_id:
            relation, rekey = "current", None
        elif candidate is not None and bucket_id == candidate:
            relation, rekey = "legacy_candidate", state.get("rekey")
        elif bucket_id in variants:
            index = variants.index(bucket_id)
            relation = "case_variant"
            rekey = variant_commands[index] if index < len(variant_commands) else None
        elif bucket_id in earlier:
            relation, rekey = "earlier_id", earlier[bucket_id]
        elif bucket_id == declined_legacy:
            # This checkout's own folder-name bucket while its identity
            # declined: no id resolves to move it into, so no command.
            relation, rekey = "legacy_candidate", None
        else:
            relation, rekey = "other", None
        rows.append({
            "id": bucket_id,
            "memory_count": count,
            "relation": relation,
            "rekey": rekey,
        })
    return rows


def _store_stat_key(store: str):
    """`(main, wal)` change stamps for the store, or None when it is absent.

    NOT `_store_stamp`: this key asks "did any row possibly change?" for the
    scope and verdict caches, so it follows the `-wal` file's own stamp;
    `_store_stamp` asks "may an immutable read have seen a moving file?",
    so it carries the inode and only whether a journal exists.

    The `-wal` leg is load-bearing: under WAL another process's commit can
    land only in the journal, leaving the main file's stamp unchanged, and a
    cache keyed on the main file alone would keep serving a stale legacy
    membership. `-shm` is deliberately not included — shared-memory churn
    would recompute on every call without any row having changed.

    THE `-wal` LEG IS ITS `(mtime_ns, size)` WHENEVER THE FILE EXISTS, empty
    or not. A writer's last close checkpoints the journal and deletes it, and
    a TRUNCATE checkpoint empties it, so the journal appearing, disappearing
    or being emptied is a change signal even when the main file's stamp did
    not move (a write inside one timestamp tick that kept the file's size).

    An absent `-wal` is the leg None. A read-only open of a store with no
    `-wal` is immutable (`_read_only_connection`) and creates none, so the
    read the key is taken for leaves the key unchanged.

    THE STAMP'S LIMIT: a change is missed only when it leaves both legs'
    `(mtime_ns, size)` unchanged, for example a `-wal` deleted and recreated
    at its old size within one timestamp tick while the main file's stamp is
    unchanged too. Every stamp-keyed read shares that limit. Because a read
    of a store with no `-wal` creates none, one case of it is named: two
    scope reads in one command, with another process's commit and close
    between them, inside one timestamp tick and with no change in the main
    file's size. The second read is served the scope decided before that
    commit.
    """
    try:
        main = os.stat(store)
    except OSError:
        return None
    # SQLite keeps the journal beside the store's REAL file, so a store
    # reached through a symlink has its `-wal` next to the link's target.
    wal_path = os.path.realpath(store) + "-wal"
    try:
        wal = os.stat(wal_path)
        wal_key = (wal.st_mtime_ns, wal.st_size)
    except OSError:
        wal_key = None
    return ((main.st_mtime_ns, main.st_size), wal_key)


def _held_answers() -> tuple:
    """Every module table that holds an answer a read took from the store.
    An in-process write and the end of a detection pass both drop exactly
    these (`_drop_held_answers`), and a retried read drops one store's part
    of each (`_drop_held_answers_of`), so a table added here is dropped by
    all three."""
    return (
        _LEGACY_SCOPE_CACHE, _EARLIER_CANONICAL, _UNPLACED_ORIGIN,
        _EARLIER_NO_COMMAND_CAUSE, _BUCKET_CENSUS_CACHE, _CASE_VARIANT_IDS,
    )


def _drop_held_answers() -> None:
    for table in _held_answers():
        table.clear()


def _drop_held_answers_of(store: str) -> None:
    """Drop the held answers of ONE store from every table of
    `_held_answers`. Each table keys an answer by the store as its first
    part, or as its second after a kind word (`("verdict", store, ...)`,
    `("earlier", store, ...)`); a key naming no store (the recorded-dirs
    set) is kept. A table added to `_held_answers` must key the same way."""
    for table in _held_answers():
        for key in [key for key in table if store in key[:2]]:
            del table[key]


def _invalidate_legacy_scope_cache() -> None:
    """Drop every cached read scope and earlier-id answer after an
    in-process write."""
    _drop_held_answers()


# Set while a read that found the store changing under an immutable open is
# repeated with SQLite's locking (`_stable_read_only`).
_LOCKED_READS_ONLY: "contextvars.ContextVar[bool]" = contextvars.ContextVar(
    "_LOCKED_READS_ONLY", default=False
)


# Set while `_stable_read_only` runs a read, so a reader that wraps itself
# does not wrap again.
_STABLE_READ_ACTIVE: "contextvars.ContextVar[bool]" = contextvars.ContextVar(
    "_STABLE_READ_ACTIVE", default=False
)


def _journal_present(real: str) -> bool:
    """Whether a `-wal` or a rollback `-journal` sits beside the store's
    REAL file. Either means the file alone is not the whole database: a
    `-wal` holds commits not yet checkpointed, and a hot `-journal` left by a
    crashed DELETE-mode writer holds pages SQLite must roll back first. An
    immutable open would skip both."""
    return os.path.lexists(real + "-wal") or os.path.lexists(real + "-journal")


def _read_only_connection(store: str):
    """Open `store` READ-ONLY; raises sqlite3.OperationalError on failure.

    A PURE READ MUST NOT CREATE OR MIGRATE THE STORE. `db_connection` opens
    read-write, and every counter it runs calls `ensure_initialized`, so a
    `project-id show` against a 0-byte store used to CREATE the full schema —
    contradicting the verb's own "creates none" contract. The URI form with
    `mode=ro` refuses those writes instead.

    NO SIDECARS ON A SETTLED STORE. When no `-wal` and no `-journal` exist
    beside the store's real file (a symlinked store's journal is beside its target) the open is
    also `immutable=1`, so SQLite takes no lock and creates no `-wal` or
    `-shm`. Immutable means SQLite trusts the file not to change, and a
    writer in another process can change it during the read (measured: an
    immutable reader beside a committing, checkpointing writer raised
    "database disk image is malformed" and also returned wrong row counts),
    so every caller reads through `_stable_read_only`, which repeats the
    read with locking when the store moved. With a `-wal` present, or while
    that repeat runs, the open is `mode=ro` alone, which may leave the empty
    `-wal`/`-shm` sidecars; they carry no schema and no rows. The store file
    itself is never written.
    """
    real = Path(store).resolve()
    uri = real.as_uri() + "?mode=ro"
    # The `-wal` SQLite reads sits beside the real file, not beside a
    # symlink naming it.
    if not _LOCKED_READS_ONLY.get() and not _journal_present(str(real)):
        uri += "&immutable=1"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _store_stamp(store: str):
    """What an immutable read relies on staying put: the store's inode,
    size and mtime, and whether a `-wal` or `-journal` exists
    (`_journal_present`). None when unreadable. The caches' change key is
    `_store_stat_key`, which answers a different question (see there)."""
    try:
        main = os.stat(store)
    except OSError:
        return None
    return (
        main.st_ino, main.st_size, main.st_mtime_ns,
        _journal_present(os.path.realpath(store)),
    )


# THE NOTICES OF A READ THE RETRY MAY THROW AWAY ARE HELD (`_stable_read_only`):
# while this is a list, every record this module's logger emits in this
# context is appended to it instead of printed.
_HELD_NOTICES: contextvars.ContextVar = contextvars.ContextVar(
    "pact_held_notices", default=None
)


class _HoldNotices(logging.Filter):
    """Holds this module's records while `_HELD_NOTICES` is a list."""

    def filter(self, record: logging.LogRecord) -> bool:
        held = _HELD_NOTICES.get()
        if held is None:
            return True
        held.append(record)
        return False


logger.addFilter(_HoldNotices())


def _notice_registries() -> tuple:
    """Every once-per-process notice registry a read adds to."""
    return (
        _EXCLUSION_WARNED, _REMOTE_HELPER_WARNED, _EARLIER_CANONICAL_WARNED,
        _CASE_VARIANT_WARNED, _SUBMODULE_SUPPRESSED, _UNPROVEN_WARNED,
        _DECLINED_BUCKET_WARNED, _SETTING_HIDDEN_WARNED,
    )


def _held_attempt(read: Callable[[], Any]) -> tuple:
    """Run `read()` with its notices held: `(answer, exception, held records,
    the registries as they were before)`."""
    before = [set(registry) for registry in _notice_registries()]
    held: list = []
    token = _HELD_NOTICES.set(held)
    try:
        answer = read()
    except sqlite3.DatabaseError as exc:
        _HELD_NOTICES.reset(token)
        return None, exc, held, before
    except BaseException:
        # Any other failure is not retried: its notices are printed with it.
        _HELD_NOTICES.reset(token)
        _release(held)
        raise
    _HELD_NOTICES.reset(token)
    return answer, None, held, before


def _release(held: list) -> None:
    """Print the notices of the attempt the retry keeps (an outer held read
    holds them in turn)."""
    for record in held:
        logger.handle(record)


def _stable_read_only(store: str, read: Callable[[], Any]) -> Any:
    """Run `read()`, whose connections `_read_only_connection` opens, and
    repeat it once with SQLite's locking when the store moved under it.

    A read counts as moved when the store's stamp (`_store_stamp`) differs
    before and after it, whether it answered or raised a
    `sqlite3.DatabaseError`. The repeat's own answer or error stands, so an
    empty answer is never served for a store that was being written. A read
    that RAISED while the stamp stayed put met a fault of the settled store
    itself, which a repeat would only meet again: the error is raised at
    once, because the locked repeat's `mode=ro` open of a WAL store creates
    `-wal` and `-shm` that a read-only connection cannot remove.
    """
    active = _STABLE_READ_ACTIVE.set(True)
    try:
        if _LOCKED_READS_ONLY.get():
            return read()
        before = _store_stamp(store)
        if before is None:
            return read()
        if before[3]:
            # A JOURNAL AT THE STAMP: the read is locked whatever the open
            # then finds. A writer that closes between this stamp and the
            # open removes the journal, and the open would be immutable with
            # no repeat to cover it.
            locked = _LOCKED_READS_ONLY.set(True)
            try:
                return read()
            finally:
                _LOCKED_READS_ONLY.reset(locked)
        # THE FIRST ATTEMPT'S NOTICES ARE HELD until it is kept: a read the
        # store moved under is thrown away, and so are the verdicts it would
        # have printed and the once-per-process marks it set, so one command
        # never states the torn read's verdict beside the repeat's.
        answer, failure, held, registries = _held_attempt(read)
        if _store_stamp(store) == before:
            _release(held)
            if failure is not None:
                raise failure
            return answer
        for registry, kept in zip(_notice_registries(), registries):
            registry.intersection_update(kept)
        # THE REPEAT RE-DECIDES: every answer the moved read took from this
        # store is dropped, so the locked repeat counts again and a stamp that
        # coincides cannot serve the torn read's verdict, scope, earlier-id,
        # census or case-variant answer.
        _drop_held_answers_of(store)
        locked = _LOCKED_READS_ONLY.set(True)
        try:
            return read()
        finally:
            _LOCKED_READS_ONLY.reset(locked)
    finally:
        _STABLE_READ_ACTIVE.reset(active)


def _store_schema_present(store: str) -> bool:
    """Whether an EXISTING store carries the `memories` table.

    A READ MUST NOT INITIALISE AN EXISTING STORE IT IS ONLY REPORTING ON, and
    the guard has to run BEFORE any read-write connection: opening one is
    already a write, because `get_connection` pre-creates the file and the WAL
    switch writes the header. So this uses the same read-only URI the identity
    probe uses and answers False for a store without a schema, creating
    nothing.

    AN ABSENT STORE IS NOT DECIDED HERE. `_schema_present` treats absence
    according to the store's ORIGIN: a derived location bootstraps on first
    use (pre-existing production contract), while a caller-named store must
    already exist. This function only inspects a store that is present.
    """
    try:
        if not _store_present(store):
            return False
        def read() -> bool:
            with closing(_read_only_connection(store)) as connection:
                return _connection_has_memories_table(connection)

        return _stable_read_only(store, read)
    except sqlite3.DatabaseError as exc:
        if _read_only_store_unavailable(exc, store):
            return False
        raise


def _store_present(store: Any) -> bool:
    """Whether the store's path exists. A path this process cannot look at (a
    parent directory it may not search) is a fault with its remedy
    (`StoreFaultError`), never an absent store.

    JUDGED BY THE OS ERROR, NOT BY `Path.exists`: Python 3.14 made that
    answer False where 3.12 and 3.13 raise, which would read an unsearchable
    folder's store as absent. The errors 3.12's `Path.exists` reads as
    absent stay absent."""
    try:
        os.stat(store)
        return True
    except ValueError:
        # An embedded NUL names no file, as `Path.exists` answered.
        return False
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP):
            return False
        raise StoreFaultError(
            f"the store at {str(store)!r} cannot be reached ({exc}). Check that "
            "this process can traverse its parent directory; no memory was read "
            "or written."
        ) from exc


def _connection_has_memories_table(conn: Any) -> bool:
    """Whether an OPEN connection's store carries the `memories` table.

    `sqlite_master` answers on an empty database without creating anything,
    so this is safe on a connection whose store is 0 bytes. A corrupt store
    raises, which is the non-transient direction.
    """
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memories'"
    ).fetchone() is not None


class StoreFaultError(sqlite3.OperationalError):
    """A store fault whose message IS the remedy `present_store_fault` built.

    Still an OperationalError, so every existing handler and exit code
    applies. Its own class so a wrapper that meets it again passes the
    message through instead of naming the remedy a second time.
    """


def _sqlite_base_errorname(exc: BaseException) -> str:
    """The name of the PRIMARY sqlite result code an error carries, or "".

    The standard-library driver names the EXTENDED code
    (`SQLITE_READONLY_ROLLBACK`, `SQLITE_CANTOPEN_ISDIR`,
    `SQLITE_CORRUPT_INDEX`), so an exact comparison with the primary name
    misses it and the fault loses its remedy. A driver that names no code
    answers "", and the caller falls back to the message text.
    """
    name = getattr(exc, "sqlite_errorname", "") or ""
    for base in ("SQLITE_READONLY", "SQLITE_CANTOPEN", "SQLITE_CORRUPT", "SQLITE_NOTADB"):
        if name == base or name.startswith(base + "_"):
            return base
    return name


def present_store_fault(exc: Exception, store: str) -> Optional[str]:
    """The remedy for a store that EXISTS and cannot serve a read, or None.

    Two causes, each with its own check: the file cannot be opened
    (SQLITE_CANTOPEN: permissions or a parent directory that cannot be
    traversed), or it opens but is not a usable SQLite database
    (SQLITE_NOTADB, SQLITE_CORRUPT). None for an absent path and for every
    other failure, which the caller reports as it would have. A
    `StoreFaultError` already carries the remedy and is returned as it is.
    """
    if isinstance(exc, StoreFaultError):
        return str(exc)
    if not _store_present(store):
        return None
    errorname = _sqlite_base_errorname(exc)
    text = str(exc).lower()
    if errorname == "SQLITE_CANTOPEN" or (
        not errorname and "unable to open database file" in text
    ):
        check = "that this process can read the file and traverse its parent directory"
        if os.path.lexists(str(store) + "-wal"):
            # A `-wal` beside the store makes even a read create `-shm`.
            check += (
                ", and write to that directory: a `-wal` file sits beside the "
                "store, and SQLite must create its `-shm` file there to read it"
            )
    elif errorname in ("SQLITE_NOTADB", "SQLITE_CORRUPT") or (
        not errorname
        and ("file is not a database" in text or "disk image is malformed" in text)
    ):
        # THE FLAG IS NOT NAMED. A fault raised inside a read does not know
        # whether the path came from --db-path or from the default, and the
        # message already names the path itself.
        check = "that the file is a PACT memory store, or restore it from a backup"
    else:
        return None
    return (
        f"the store at {store!r} exists but cannot be opened ({exc}). Check "
        f"{check}; no memory was written to it."
    )


def _hot_journal_fault(store: str, journal: str) -> str:
    """The remedy for a store whose interrupted write left a rollback journal
    that a read-only open cannot roll back."""
    return (
        f"the store at {store!r} has an interrupted write beside it "
        f"({journal!r}) that a read cannot roll back. A command that writes to "
        "the store (a `save`) rolls it back; no memory was read."
    )


def _read_only_store_unavailable(
    exc: "sqlite3.DatabaseError", store: str
) -> bool:
    """Whether a read-only probe failure is the DEGRADED state, not a fault.

    ONE sqlite condition is the fail-soft the architecture record promises:
    the store EXISTS but has no schema yet, so the DDL is refused read-only
    (SQLITE_READONLY) and the caller narrows to the canonical scope.

    SQLITE_CANTOPEN IS DEGRADED ONLY WHEN THE PATH IS ABSENT — a race after
    the presence check. A store that EXISTS and cannot be opened, or is not
    a database, is a FAULT: reporting "no memories" for it is a loud-to-silent
    regression, so this RAISES `present_store_fault`'s remedy. Any other
    failure raises unchanged.
    """
    errorname = _sqlite_base_errorname(exc)
    text = str(exc).lower()
    readonly = errorname == "SQLITE_READONLY" or (
        not errorname and "readonly" in text and "database" in text
    )
    if readonly:
        # A HOT ROLLBACK JOURNAL also refuses a read-only open, and that store
        # holds rows: answering "no schema yet" would read it as empty.
        journal = os.path.realpath(store) + "-journal"
        if os.path.lexists(journal):
            raise StoreFaultError(_hot_journal_fault(store, journal)) from exc
        return True
    remedy = present_store_fault(exc, store)
    if remedy is not None:
        raise StoreFaultError(remedy) from exc
    cantopen = errorname == "SQLITE_CANTOPEN" or (
        not errorname and "unable to open database file" in text
    )
    return cantopen


@contextmanager
def _legacy_probe_context(store: str, conn):
    """Yield `(connection, degraded_reason)` for the legacy-scope probe.

    A caller's live connection (the save path) is used UNCHANGED: it is
    already initialized, and its writes belong to the caller. Otherwise the
    store is opened READ-ONLY, because this path is reached by PURE READS and
    must not bring a store, or a schema, into existence.

    When the open or its initialization check is refused for one of the two
    degraded conditions, yield `(None, reason)` so the caller narrows to the
    canonical scope and discloses it. Every other failure raises.

    THE `try` WRAPS THE PROBE ONLY, never the yielded connection: an
    exception raised by the CALLER's body must propagate, not be re-caught
    here (a generator cannot yield a second time after an exception is
    thrown into it).
    """
    if conn is not None:
        yield conn, None
        return
    degraded: Optional[str] = None
    connection = None
    try:
        connection = _read_only_connection(store)
        # A SCHEMA CHECK, NOT THE INITIALISER: a read never runs migrations
        # or the vector-table CREATE. A store with no schema degrades BEFORE
        # any of the body's work.
        if not _connection_has_memories_table(connection):
            connection.close()
            degraded = "no schema"
    except BaseException as exc:
        # A connection opened before the failure is closed here, whether the
        # failure degrades or propagates.
        if connection is not None:
            connection.close()
        if not isinstance(exc, sqlite3.DatabaseError) or not _read_only_store_unavailable(exc, store):
            raise
        degraded = str(exc)
    # EVERY YIELD SITS OUTSIDE THE `try`: an exception the caller's body
    # raises is thrown in at the yield, and inside the `try` the
    # OperationalError arm would catch it and yield a second time.
    if degraded is not None:
        yield None, degraded
        return
    with closing(connection), read_only_scope():
        yield connection, None


def read_project_bucket_census(store: str) -> Dict[str, int]:
    """Every NON-EMPTY project bucket in `store`, read READ-ONLY.

    The `project-id show` / `rekey --candidates` census. An ABSENT or
    SCHEMA-LESS store answers `{}`: a report must not create a store or its
    schema. A store that is PRESENT but cannot be opened, or is not a
    readable SQLite database, RAISES with the remedy named
    (`present_store_fault`), which the CLI reports as exit 3: "no buckets"
    for an unreadable store would hide its rows.
    """
    if not _store_present(store):
        return {}
    from .database import project_bucket_counts

    def read() -> Dict[str, int]:
        with closing(_read_only_connection(store)) as connection:
            # NO SCHEMA, NO BUCKETS. `project_bucket_counts` requires the
            # schema and never creates it, so the census checks first.
            if not _connection_has_memories_table(connection):
                return {}
            return project_bucket_counts(connection)

    try:
        return _stable_read_only(store, read)
    except sqlite3.DatabaseError as exc:
        if not _read_only_store_unavailable(exc, store):
            raise
        return {}


def _match_legacy_candidate(
    legacy: str, buckets: Dict[str, int], allow_fold: bool = False
) -> "tuple[Optional[str], list]":
    """The stored bucket spelling that matches `legacy`, or None.

    Exact case first. A folded fallback is used ONLY when `allow_fold` is
    True — the caller's statement that the filesystem holding the identity
    root PROVABLY cannot distinguish the two spellings (see
    `project_identity.filesystem_case_insensitive`). On a case-sensitive
    filesystem `ForeignProj` and `foreignproj` are two different projects, so
    folding them is a cross-project disclosure; when the filesystem cannot be
    determined the answer is False and no fold happens.

    A folded-first lookup passes on a case-insensitive filesystem and misses
    on a case-sensitive one; two folded matches are two different projects on
    such a filesystem, so guessing would merge them.

    Returns `(candidate, ambiguous)`. `ambiguous` is the sorted list of folded
    matches when more than one bucket differs only by case; it is carried into
    the disclosure so the operator can choose, rather than being dropped
    silently.

    THE FOLDED MATCH IS NOT REQUIRED TO BE `verified`, AND MUST NOT BE. The
    live legacy bucket's file rows are all relative, so the plausibility gate
    can only ever call it `unverified`; requiring `verified` here would hide a
    bucket holding thousands of memories on a case-folding path mismatch —
    silent loss, which is the defect this change exists to remove. The guards
    that keep a fold from merging two projects are the FILESYSTEM CAPABILITY
    gate and UNIQUENESS (exactly one folded match). The matched bucket then
    passes the same admission as an exact match: read when verified, or when
    unverified with session evidence (disclosed `included_unverified`), and
    otherwise `unproven` and not read.

    THE RETURNED VALUE IS THE STORED SPELLING, BYTE FOR BYTE. Folding finds a
    candidate; it never produces one.

    `allow_fold` DEFAULTS TO FALSE, THE FAIL-CLOSED DIRECTION. A security gate
    with a permissive default is a footgun for the next call site: a new
    caller that forgets the argument must lose a fold, never gain one. The
    production call site passes
    `project_identity.filesystem_case_insensitive(root)` explicitly, and the
    pure-string surrogate arms pass True because they exercise the matcher,
    not the gate.
    """
    if legacy in buckets:
        return legacy, []
    if not allow_fold:
        return None, []
    folded = [bucket for bucket in buckets if bucket.casefold() == legacy.casefold()]
    if len(folded) == 1:
        return folded[0], []
    if len(folded) > 1:
        # Once per process, and never under quiet notices, as every legacy notice.
        key = ("ambiguous_fold", legacy, tuple(sorted(folded)))
        if not _LEGACY_NOTICES_QUIET.get() and key not in _CASE_VARIANT_WARNED:
            _CASE_VARIANT_WARNED.add(key)
            logger.warning(
                "legacy project basename %r matches %d stored buckets by case "
                "(%s); none is used, because a fold cannot tell them apart.",
                legacy,
                len(folded),
                ", ".join(sorted(folded)),
            )
        return None, sorted(folded)
    return None, []


def _content_fields_changed(
    before: Dict[str, Any],
    after: Dict[str, Any],
    keys: List[str],
) -> bool:
    """Return True if any of ``keys`` differs between ``before`` and ``after``.

    Used by ``PACTMemory.update`` to skip embedding
    regeneration when an additive merge produces no actual change. Values are
    compared via canonical JSON serialization so that dict/list ordering and
    non-JSON-native types (e.g. datetimes) compare deterministically.
    """
    for k in keys:
        if json.dumps(before.get(k), sort_keys=True, default=str) != \
           json.dumps(after.get(k), sort_keys=True, default=str):
            return True
    return False


def _ensure_ready() -> None:
    """
    Ensure the memory system is initialized before database operations.

    This wrapper exists as:
    - A single injection point for all API methods (centralized initialization)
    - A testing seam (can be mocked to skip initialization in tests)
    - An abstraction layer if initialization logic needs to change

    Handles lazily on first use:
    - Dependency installation
    - Embedding migration
    - Pending embedding catch-up

    The initialization only runs once per session.
    """
    ensure_memory_ready()


def _with_store_scope(method):
    """Bind this instance's store for the WHOLE call.

    A DECORATOR RATHER THAN A `with` BLOCK INSIDE EACH METHOD, because an
    omission is then visible. Eight repeated blocks hide a missing one, and a
    method that quietly resolves the default store returns plausible results
    from the wrong file rather than failing.

    IT COVERS MORE THAN THE CONNECTION, AND THAT IS THE POINT. Passing the path
    to `db_connection` reached the connection only. The side paths accept no
    path and cannot be given one: `_ensure_ready` takes no parameter, and not
    one function in the search, graph, catch-up or init layers accepts a
    `db_path`. Those layers open their own connection with no argument, so
    before this scope a caller store was read for the main query and the DEFAULT
    store was read for the search, with nothing raised. Binding the store for
    the whole call is what reaches them, and it needs no signature change in
    any of them.

    A `_db_path` of None INHERITS an enclosing scope. So the module singleton,
    which holds no path, stays scopable by its caller.
    """
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        depth = getattr(self, "_store_call_depth", 0)
        self._store_call_depth = depth + 1
        try:
            with store_scope(self._db_path):
                return method(self, *args, **kwargs)
        finally:
            self._store_call_depth = depth
            if depth == 0:
                # A read verb's prepared scope (`_ensure_ready_for_read`) never
                # outlives its call: a verb that did not take it leaves none.
                self._ready_read_scope = None
    return wrapper


# ONE DETECTION PASS'S git common-dir answers, keyed by the resolved start.
# Set only by `detection_pass` (a fresh dict per pass: one backlog command,
# one memory CLI command, or one `PACTMemory` construction outside any pass),
# and handed by a construction to its FIRST legacy read, which asks the same
# question about the same directory. Only that hand-off outlives the pass:
# the instance keeps the answers until its first legacy read takes them, so
# a construction and that read ask git each question once even when the read
# runs after the construction's pass ended; every later read asks git or the
# pass then open. A ContextVar, so concurrent passes never share one.
_DETECTION_COMMON_DIRS: "contextvars.ContextVar[Optional[Dict[str, Optional[Path]]]]" = (
    contextvars.ContextVar("_DETECTION_COMMON_DIRS", default=None)
)

# THE PASS'S OTHER GIT ANSWERS AND ITS WORKTREE LISTINGS live in
# `project_identity` (`DETECTION_ANSWERS`, `DETECTION_LISTINGS`) beside its
# git-dir memo, because its worktree listing reader fills them; this module
# opens and closes them in `detection_pass`.


@contextmanager
def detection_pass():
    """One detection pass, the only setup of the pass memos: inside it every
    git question (`--git-common-dir`, `--git-dir`, the other `rev-parse`
    answers, worktree listings) is asked once and its answer is reused, so
    every check in the pass reads the same answers. An outermost pass starts
    empty and ends with the block; the read-scope cache
    (`_LEGACY_SCOPE_CACHE`), consulted only while a pass is open, is emptied
    when the outermost pass ends. Yields the pass's own memos by name
    (`common_dirs`, `git_dirs`, `answers`, `listings`), so a caller can
    keep what the pass filled; a `PACTMemory` construction keeps its common
    dirs and listings for its first legacy read. The pass also opens
    `git_helpers.git_results_pass`, so readers outside this module (the
    project-memory root and CLAUDE.md resolvers in `shared.project_scope`)
    share each git command with the readers here. A pass opened inside
    another (a `PACTMemory` construction during a backlog command or a memory
    CLI command) joins it: it yields the outer pass's memos, sets nothing and
    resets nothing, so one command asks each question once and every check in
    it reads one answer."""
    from shared.git_helpers import git_results_pass

    if project_identity.DETECTION_ANSWERS.get() is not None:
        yield {
            "common_dirs": _DETECTION_COMMON_DIRS.get(),
            "git_dirs": project_identity.DETECTION_GIT_DIRS.get(),
            "answers": project_identity.DETECTION_ANSWERS.get(),
            "listings": project_identity.DETECTION_LISTINGS.get(),
        }
        return
    memos = {"common_dirs": {}, "git_dirs": {}, "answers": {}, "listings": {}}
    tokens = (
        (_DETECTION_COMMON_DIRS, _DETECTION_COMMON_DIRS.set(memos["common_dirs"])),
        (project_identity.DETECTION_GIT_DIRS, project_identity.DETECTION_GIT_DIRS.set(memos["git_dirs"])),
        (project_identity.DETECTION_ANSWERS, project_identity.DETECTION_ANSWERS.set(memos["answers"])),
        (project_identity.DETECTION_LISTINGS, project_identity.DETECTION_LISTINGS.set(memos["listings"])),
    )
    try:
        with git_results_pass():
            yield memos
    finally:
        for var, token in reversed(tokens):
            var.reset(token)
        _drop_held_answers()


def _held_listing_current(common_dir: str, records: Any) -> bool:
    """Whether the worktree listing `records` of `common_dir` still names
    the linked worktrees its admin folders record now: each one's path as
    `<common>/worktrees/<name>/gitdir` names it. Read when the listing is
    used, so a worktree added, removed or moved at any time after git listed
    them is seen. False when anything cannot be read or the two differ, so
    the caller lists again. Raises only on a programming error."""
    try:
        admin = Path(common_dir) / "worktrees"
        try:
            names = os.listdir(admin)
        except FileNotFoundError:
            names = []
        recorded = set()
        for name in names:
            # THE SAFE READER: a FIFO or other non-regular record is never
            # opened, so it cannot stall the read; it is "not current".
            text = project_identity.read_git_file(admin / name / "gitdir")
            if text is None:
                return False
            back = Path(project_identity.worktree_admin_gitdir(text))
            # A RELATIVE RECORD (worktree.useRelativePaths) is relative to its
            # admin folder, as `verified_worktree_roots` resolves it.
            recorded.add(project_identity.loopfree_resolve(admin / name / back).parent)
        listed = {
            project_identity.loopfree_resolve(Path(record[0][len("worktree "):]))
            for record in records[1:]
            if record and record[0].startswith("worktree ")
        }
        return recorded == listed
    except (OSError, RuntimeError, ValueError):
        # What the reads raise: `os.listdir`, `read_git_file`'s stat and open,
        # `loopfree_resolve` (a link loop), and an embedded NUL in a path.
        return False


def main_repo_common_dir(start: Optional[str] = None) -> Optional[Path]:
    """Resolve the repository's GIT COMMON DIR via `git rev-parse`.

    Split out of `main_repo_root` because two callers need different things
    from the same answer: the identity resolver needs the common dir itself
    (the repository override file lives at `<common_dir>/pact-project-id`, and
    that path is NOT necessarily `<root>/.git` — `git init
    --separate-git-dir` and bare repositories both break the literal join),
    while every existing caller wants its parent.

    Args:
        start: Directory git resolves from, passed as `-C`. When None, git
            runs in the current working directory.

    Returns:
        The resolved common dir, or None when git is absent, times out, exits
        non-zero, or the path is not inside a repository.
    """
    # INSIDE ONE DETECTION PASS, ONE ANSWER PER DIRECTORY (see
    # `_DETECTION_COMMON_DIRS`): a second call for the same resolved
    # directory returns the first answer instead of running the identical
    # git command again. Outside a pass every call runs git.
    memo = _DETECTION_COMMON_DIRS.get()
    if memo is not None:
        try:
            key = os.path.realpath(start if start is not None else os.getcwd())
        except (OSError, ValueError):
            key = None
        if key is not None:
            if key not in memo:
                outside_pass = _DETECTION_COMMON_DIRS.set(None)
                try:
                    answer, unkept = project_identity.unkept_ask(lambda: main_repo_common_dir(start))
                finally:
                    _DETECTION_COMMON_DIRS.reset(outside_pass)
                # A TIMED-OUT ANSWER IS NOT KEPT: the next asker runs git again.
                if unkept:
                    return answer
                memo[key] = answer
            return memo[key]

    command = ["git"]
    if start is not None:
        command += ["-C", str(start)]
    command += ["rev-parse", "--git-common-dir"]
    # Function-level: the shared package is importable once pact_session's
    # sys.path bootstrap has run, which this module's import of it does.
    from shared.git_helpers import answered_once
    from shared.project_scope import git_env_without_location

    try:
        result = answered_once(
            command,
            lambda: subprocess.run(
                command,
                capture_output=True,
                text=False,
                timeout=5,
                env=git_env_without_location(),
            ),
            text=False,
            env=git_env_without_location(),
        )
        # os.fsdecode (in `one_git_answer`), never subprocess's locale
        # decoding: a path may contain bytes invalid in the locale, and
        # UnicodeDecodeError would escape this reader.
        answer = project_identity.one_git_answer(result)
        # A git older than 2.5 prints `--git-common-dir` back as an
        # argument: that is no answer, not a path relative to `start`.
        if answer is None or answer == "--git-common-dir":
            return None
        common = Path(answer)
        if not common.is_absolute():
            # git returns this path RELATIVE TO THE DIRECTORY IT RAN IN, at any
            # depth — measured in the main checkout: ".git" at the root,
            # "../.git" one level down, "../../../.git" three levels down. Not
            # only the bare ".git" at a root, and CLAUDE_PROJECT_DIR is known to
            # reach subdirectories in real launch modes, so this branch is
            # exercised rather than an edge case.
            # The base therefore tracks `start`: resolving unconditionally
            # against the cwd returns the WRONG ROOT for any caller whose
            # `start` differs from the cwd.
            # Measured, and stated because the obvious example is the wrong one:
            # a LINKED WORKTREE returns an ABSOLUTE path at every depth, so this
            # branch never runs there. The case it protects is the main
            # checkout, not the worktree.
            base = Path(start) if start is not None else Path.cwd()
            common = base / common
        return common.resolve()
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, ValueError) as exc:
        if isinstance(exc, subprocess.TimeoutExpired):
            # Noted for the pass, so the ownership question does not wait
            # again; the pass's first timed-out answer is not kept, so the
            # next asker of the common dir runs git again, once.
            project_identity.note_unkept_answer()
        # git not installed, not a repo, command timed out, a subprocess-level
        # refusal (ValueError: e.g. an embedded NUL), or the path could not be
        # resolved. NOT an undecodable answer: stdout is bytes and decoded by
        # os.fsdecode, which cannot raise.
        return None



# `_worktree_redirect_cause`'s answers when the check refuses.
REDIRECT_UNLISTED = "unlisted"
REDIRECT_NO_GIT_DIR = "no_git_dir"
REDIRECT_UNRESOLVABLE = "unresolvable"
REDIRECT_UNLISTABLE = "unlistable"
REDIRECT_UNREADABLE_LISTING = "unreadable_listing"
REDIRECT_EMPTY_LISTING = "empty_listing"
REDIRECT_MOVED = "moved"
REDIRECT_WORK_TREE_ELSEWHERE = "work_tree_elsewhere"

# Each cause's `cause_detail`: what was observed, and nothing more.
_REDIRECT_CAUSE_DETAILS = {
    REDIRECT_UNLISTED: (
        "git reports a git directory for it other than the repository's "
        "common directory, and that repository's worktree list does not hold it"
    ),
    REDIRECT_NO_GIT_DIR: "git gave no git directory for it",
    REDIRECT_UNRESOLVABLE: "a path git gave for it would not resolve",
    REDIRECT_UNLISTABLE: "git could not list that repository's worktrees",
    REDIRECT_UNREADABLE_LISTING: (
        "git listed that repository's worktrees, but the listing's records are "
        "not git's fields in git's order"
    ),
    REDIRECT_EMPTY_LISTING: (
        "git listed that repository's worktrees, but the listing holds no "
        "record, or an empty one"
    ),
    REDIRECT_MOVED: (
        "git lists the worktree entry its `.git` names at another path, which "
        "git marks prunable, and not at this checkout"
    ),
    REDIRECT_WORK_TREE_ELSEWHERE: (
        "git names a working tree for it that is not the folder holding its "
        "`.git` (the repository's core.worktree names another folder)"
    ),
}


def _work_tree_elsewhere(git_dir: Any, toplevel: Any) -> bool:
    """Whether git's top level is a folder whose own `.git` does not lead to
    `git_dir`, the git dir git reported for the same start.

    A `core.worktree` in a repository's own config can name any directory,
    another repository's checkout included, and every judgment keyed on the
    identity root (which old bucket is this checkout's, which rekey needs an
    approval flag) would then be made about that directory. In every layout
    git itself writes, the top level holds the `.git` that leads to the git
    dir: a directory, a symlink to one, or a gitfile naming it. No top level,
    or a git dir that is no directory on disk, is not this shape; a
    comparison that cannot be made refuses."""
    if not git_dir or not toplevel:
        return False
    try:
        if not os.path.isdir(git_dir):
            return False
        top = Path(os.fsdecode(toplevel))
        marker = top / ".git"
        if marker.is_dir():
            return not os.path.samefile(marker, git_dir)
        text = project_identity.read_git_file(marker) if marker.is_file() else None
        target = project_identity.gitfile_target(text) if text is not None else None
        if target is None:
            return True
        return not os.path.samefile(top / target, git_dir)
    except (OSError, ValueError):
        return True


def _git_dir_asked_at(asked_root: Any) -> Optional[Path]:
    """git's `--git-dir` for `asked_root` as a path from it, or None."""
    raw = _git_rev_parse(str(asked_root), "--git-dir")
    if raw is None:
        return None
    return Path(asked_root) / raw


def _worktree_redirect(
    asked_root, common_dir, *, git_dir: Optional[Path] = None,
    toplevel: Optional[Path] = None, listing: Any = _LISTING_UNASKED,
) -> bool:
    """Whether the check refuses the shape (`_worktree_redirect_cause`)."""
    return _worktree_redirect_cause(
        asked_root, common_dir, git_dir=git_dir, toplevel=toplevel, listing=listing
    ) is not None


def _worktree_redirect_cause(
    asked_root, common_dir, *, git_dir: Optional[Path] = None,
    toplevel: Optional[Path] = None, listing: Any = _LISTING_UNASKED,
) -> Optional[str]:
    """Why the linked-worktree shape is NOT backed by git's listing, or None
    when it is (or is not a linked-worktree shape).

    A `.git` FILE naming another repository's WORKTREE ADMIN dir makes every
    git answer agree — `--git-dir`, `--git-common-dir` and `--show-toplevel`
    all describe that other repository — while `asked_root` is not a checkout
    of it at all (the forged-pointer shape `shared/project_scope.py` names).
    A genuine linked
    worktree IS listed by `git worktree list`, so the listing test separates
    them.

    APPLIED ONLY WHEN THE GIT DIR DIFFERS FROM THE COMMON DIR. A submodule and
    a `--separate-git-dir` checkout report the same directory as both, and
    `worktree list` there reports the GIT DIR rather than the checkout — they
    would fail this test (measured). They never reach it.

    `git_dir` and `toplevel`, when the caller already holds git's answers
    for `asked_root`, are used instead of asking git again. So is `listing`,
    the caller's `project_identity.worktree_records` answer for `--git-dir <common_dir>`
    (any answer it gave, None included).

    MISSING EVIDENCE REFUSES, and the cause names what was missing:
    `REDIRECT_UNLISTED` (git's listing does not hold the checkout),
    `REDIRECT_NO_GIT_DIR` (git gave no git dir), `REDIRECT_UNRESOLVABLE` (a
    path would not resolve), `REDIRECT_UNLISTABLE` (no listing:
    `project_identity.listed_worktree_records` is None), `REDIRECT_EMPTY_LISTING` (git
    printed a listing with no record or an empty one: `EMPTY_LISTING`) or
    `REDIRECT_UNREADABLE_LISTING` (git printed records that are not git's
    fields in git's order: `UNREADABLE_LISTING`). An unlisted
    checkout whose worktree entry the same listing holds at another path
    marked prunable is `REDIRECT_MOVED` instead (`_entry_listed_as_moved`),
    the one cause whose remedy names `git worktree repair`. A git that does
    not answer with a toplevel is not refused here: that shape has no working
    tree, and `_root_guard` declines it `no_working_tree`.
    `REDIRECT_WORK_TREE_ELSEWHERE` is not an answer of this check: the root guard
    gives it when git's top level is not the folder holding the `.git`
    (`_work_tree_elsewhere`).
    """
    if asked_root is None or common_dir is None:
        return None
    try:
        if git_dir is None:
            git_dir_raw = _git_rev_parse(str(asked_root), "--git-dir")
            if git_dir_raw is None:
                return REDIRECT_NO_GIT_DIR
            git_dir = Path(git_dir_raw)
            if not git_dir.is_absolute():
                git_dir = Path(asked_root) / git_dir
        git_dir = _resolved(Path(git_dir))
        common_path = _resolved(Path(common_dir))
    except (OSError, RuntimeError, ValueError):
        return REDIRECT_UNRESOLVABLE
    if git_dir == common_path:
        return None
    # LISTED BY THE REPOSITORY THE COMMON DIR BELONGS TO: a submodule's
    # admin dir sits inside the superproject's `.git`, so a listing run from
    # a directory would report the SUPERPROJECT's worktrees.
    records = (
        project_identity.listed_worktree_records(None, git_dir=common_path)
        if listing is _LISTING_UNASKED else listing
    )
    if records is None and not project_identity._valid_head(common_path / "HEAD"):
        # git refuses `--git-dir` at a common dir with no valid HEAD of its
        # own (a main checkout whose HEAD is gone or garbage) while it still takes the linked
        # worktree, so the worktree is asked for the same listing.
        records = project_identity.listed_worktree_records(Path(asked_root))
    if records is None:
        return REDIRECT_UNLISTABLE
    if records == EMPTY_LISTING:
        return REDIRECT_EMPTY_LISTING
    if records == UNREADABLE_LISTING:
        return REDIRECT_UNREADABLE_LISTING
    if toplevel is None:
        toplevel_raw = _git_rev_parse(str(asked_root), "--show-toplevel")
        if toplevel_raw is None:
            return None
        toplevel = Path(toplevel_raw)
    try:
        toplevel = _resolved(Path(toplevel))
    except (OSError, RuntimeError, ValueError):
        return REDIRECT_UNRESOLVABLE
    if toplevel in project_identity.worktree_toplevels(records):
        return None
    return REDIRECT_MOVED if _entry_listed_as_moved(git_dir, records) else REDIRECT_UNLISTED


def _entry_listed_as_moved(git_dir: Path, records: List[List[str]]) -> bool:
    """Whether `records`, git's listing of the repository, mark `prunable`
    the path that the worktree entry at `git_dir` records: git lists a
    worktree moved with `mv` at its old path and marks it prunable.

    Evidence git does not give shows no move: a git before 2.31, which
    prints no `prunable` line, and an entry whose `gitdir` file cannot be
    read or whose path will not resolve answer False, so the repair
    sentence is not printed. A listing read without `-z` keeps a record
    whose folder is gone, so git 2.31 to 2.35, which rejects `-z` but
    prints `prunable`, answers True as later git does.
    """
    try:
        text = project_identity.read_git_file(Path(git_dir) / "gitdir")
        if text is None:
            return False
        # A relative `gitdir` is relative to the entry; joining an absolute
        # one leaves it as it is.
        recorded = _resolved((Path(git_dir) / project_identity.worktree_admin_gitdir(text)).parent)
        return any(
            _resolved(Path(record[0][len("worktree "):])) == recorded
            and any(field.startswith("prunable ") for field in record)
            for record in records
        )
    except (OSError, RuntimeError, ValueError):
        return False


def _git_dir_start(start: Optional[Path]) -> Optional[Path]:
    """The checkout a start inside a git dir belongs to
    (`project_scope.git_dir_checkout`), or None when `start` is not inside
    one or its git dir has no checkout to name; the caller then asks from
    `start` itself. Callers ask it only of a start git gives a common dir
    but no top level for, as it gives a start inside a git dir."""
    if start is None:
        return None
    from shared.project_scope import git_dir_checkout

    return git_dir_checkout(start)[1]


def _start_and_toplevel(
    start: Optional[str], common: Optional[Path]
) -> "tuple[Optional[str], Optional[str]]":
    """(the start to ask git from, its `--show-toplevel` answer).

    `start` (None: the process cwd) and git's top level for it, unless git
    gives a common dir but no top level, as for a start inside a git dir:
    then the start is the checkout that git dir belongs to
    (`_git_dir_start`), and the top level is asked again from there. With
    no common dir nothing is asked, and the top level is None.
    """
    if common is None:
        return start, None
    toplevel = _git_rev_parse(start, "--show-toplevel")
    if toplevel is None:
        checkout = _git_dir_start(Path(start) if start is not None else cwd_or_none())
        if checkout is not None:
            start = str(checkout)
            toplevel = _git_rev_parse(start, "--show-toplevel")
    return start, toplevel


def cwd_or_none() -> Optional[Path]:
    """`Path.cwd()`, or None when the process cwd no longer exists.

    `Path.cwd()` RAISES FileNotFoundError once the directory is deleted, so it
    must never be called inline on a path that resolves identity: a deleted
    cwd is an ordinary state for a long-lived process and the resolver's job
    is to decline, not to crash.
    """
    try:
        return Path.cwd()
    except (OSError, RuntimeError):
        return None


def _unanswerable_repository(start) -> Optional[Path]:
    """The `.git` marker proving `start` sits in a repository git could not answer for.

    Returns the marker path, or None when no marker is reachable. ONE WALK,
    `project_identity.find_git_marker`, with git's own boundaries, so a
    directory git would not treat as inside a repository is never declined
    for that reason:

    - a `.git` FILE counts (a submodule and a linked worktree both use one),
      tested with `lexists` so a broken marker still marks a repository;
    - the START directory is always examined, even when it is a
      `GIT_CEILING_DIRECTORIES` entry (git uses it); a PARENT that is a
      ceiling stops the walk before it is examined (git will not move up
      into one);
    - it stops when the device changes, unless
      `GIT_DISCOVERY_ACROSS_FILESYSTEM` is truthy, and at the filesystem root.

    Never raises: an unreadable path or environment answers None.
    """
    return find_git_marker(start)


def _git_rev_parse(start: Optional[str], *args: str) -> Optional[str]:
    """One `git rev-parse` answer, decoded, or None.

    Bytes are decoded with `os.fsdecode` (never locale decoding), so a path
    holding bytes invalid in the locale answers rather than raising.
    """
    if args == ("--git-dir",):
        # One answer per directory inside a detection pass, shared with the
        # identity layer's submodule check (`git_dir_answer`).
        return project_identity.git_dir_answer(start)
    return project_identity.detection_answer(
        ("rev-parse", project_identity.question_dir(start), args), lambda: _ask_rev_parse(start, args)
    )


def _git_dir_and_toplevel(start: Optional[str]) -> "tuple[Optional[str], Optional[str]]":
    """(absolute git dir, top level) from ONE `git rev-parse
    --absolute-git-dir --show-toplevel`, either None when git gave no
    answer. A bare repository answers its git dir and then exits non-zero
    on the top level, so the git dir is kept and the top level is None."""
    return project_identity.detection_answer(
        ("rev-parse", project_identity.question_dir(start), ("--absolute-git-dir", "--show-toplevel")),
        lambda: _ask_git_dir_and_toplevel(start),
    )


def _ask_git_dir_and_toplevel(start: Optional[str]) -> "tuple[Optional[str], Optional[str]]":
    command = ["git"]
    if start is not None:
        command += ["-C", str(start)]
    command += ["rev-parse", "--absolute-git-dir", "--show-toplevel"]
    from shared.git_helpers import answered_once
    from shared.project_scope import git_env_without_location

    try:
        result = answered_once(
            command,
            lambda: subprocess.run(
                command,
                capture_output=True,
                text=False,
                timeout=5,
                env=git_env_without_location(),
            ),
            text=False,
            env=git_env_without_location(),
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, ValueError) as exc:
        if isinstance(exc, subprocess.TimeoutExpired):
            # The pass's first timeout is not kept, so the next asker runs
            # git again once (`note_unkept_answer`).
            project_identity.note_unkept_answer()
        return None, None
    git_dir, toplevel = _parse_git_dir_and_toplevel(result.stdout, result.returncode, start)
    # Both paths are ones git prints absolute. A git dir that is not, such
    # as `--absolute-git-dir` printed back by a git older than 2.13, is no
    # answer at all; a top level that is not is no top level.
    if git_dir is not None and not os.path.isabs(git_dir):
        return None, None
    return git_dir, toplevel if toplevel is None or os.path.isabs(toplevel) else None


def _parse_git_dir_and_toplevel(
    out: bytes, returncode: int, start: Optional[str]
) -> "tuple[Optional[str], Optional[str]]":
    """(git dir, top level) from the bytes of `rev-parse --absolute-git-dir
    --show-toplevel` asked at `start`. Git ends each answer with `\\n`, and
    either path can hold a `\\n` or any other line separator, so the answer
    is never split at a line separator. In order:

    - no answer ending in `\\n`: (None, None);
    - a non-zero exit (a bare repository): git printed only the git dir, so
      the git dir is the answer minus its final `\\n`, and the top level is
      None;
    - the answer starts with `<realpath start>/.git` and `\\n`: that is the
      git dir, and the top level is the rest minus its final `\\n`;
    - the answer holds exactly one other `\\n`: neither path holds one, so
      the git dir and the top level are the text either side of it;
    - otherwise the top level is the longest of `realpath start` and its
      ancestors that the answer ends with, after a `\\n`, and the git dir is
      the text before that `\\n`;
    - otherwise the git dir is the whole answer, which is not the `.git` at
      `start`, and the top level is None.
    """
    if not out.endswith(b"\n"):
        return None, None
    body = out[:-1]
    if returncode != 0:
        return os.fsdecode(body) or None, None
    root = os.path.realpath(start if start is not None else os.curdir)
    own = os.fsencode(os.path.join(root, ".git")) + b"\n"
    if out.startswith(own):
        return os.fsdecode(own[:-1]), os.fsdecode(out[len(own):-1]) or None
    if body.count(b"\n") == 1:
        git_dir, toplevel = body.split(b"\n")
        return os.fsdecode(git_dir) or None, os.fsdecode(toplevel) or None
    candidate = root
    while True:
        ending = b"\n" + os.fsencode(candidate)
        if body.endswith(ending) and len(body) > len(ending):
            return os.fsdecode(body[: -len(ending)]), candidate
        parent = os.path.dirname(candidate)
        if parent == candidate:
            return os.fsdecode(body) or None, None
        candidate = parent


def _ask_rev_parse(start: Optional[str], args: tuple) -> Optional[str]:
    command = ["git"]
    if start is not None:
        command += ["-C", str(start)]
    command += ["rev-parse", *args]
    from shared.git_helpers import answered_once
    from shared.project_scope import git_env_without_location

    try:
        result = answered_once(
            command,
            lambda: subprocess.run(
                command,
                capture_output=True,
                text=False,
                timeout=5,
                env=git_env_without_location(),
            ),
            text=False,
            env=git_env_without_location(),
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, ValueError) as exc:
        if isinstance(exc, subprocess.TimeoutExpired):
            # The pass's first timeout is not kept, so the next asker runs
            # git again once (`note_unkept_answer`).
            project_identity.note_unkept_answer()
        return None
    answer = project_identity.one_git_answer(result)
    # Every path this asks for is one git prints absolute; anything else,
    # such as the option itself printed back by a git that predates it, is
    # no answer.
    return answer if answer is not None and os.path.isabs(answer) else None


def main_repo_root(
    start: Optional[str] = None,
    common: Optional[Path] = None,
    toplevel: Any = _TOPLEVEL_UNASKED,
    listing: Any = _LISTING_UNASKED,
) -> Optional[Path]:
    """The repository's identity ROOT — the working tree, or the main checkout.

    `common.parent` IS NOT ALWAYS THE ROOT. It is right only when the common
    dir is literally `<root>/.git`. Measured counter-examples:

    - SUBMODULE: common is `<super>/.git/modules/vendor/sub`, so
      `common.parent` is `.../modules/vendor` -- a path with no origin, which
      filed the submodule under the basename `vendor`.
    - `git init --separate-git-dir=<ext>/sep.git`: common is external, so
      `common.parent` is `<ext>` -- again not the working tree.

    The rule: `git rev-parse --show-toplevel` IS the identity root, EXCEPT for
    a LINKED WORKTREE, where `git_dir` is per-worktree (`.../.git/worktrees/x`)
    while `common` is the main repository's `.git`; there the main checkout is
    the identity, so `common.parent` is returned. The discriminator is
    `git_dir != common` AND `realpath(common.parent/.git) == common`: a
    submodule's git dir EQUALS its common dir, and an external
    `--separate-git-dir` has no `.git` at `common.parent`, so neither can be
    mistaken for a linked worktree.

    A BARE repository has no toplevel, so it DECLINES (None): there is no
    working tree to name, and guessing one would be the misfile this change
    exists to prevent.

    Args:
        start: Directory git resolves from, passed as `-C`. When None, git
            runs in the current working directory.
        common: The already-resolved common dir, when the caller has it. Saves
            a duplicate `rev-parse`; `None` resolves it here.
        toplevel: The caller's `--show-toplevel` answer for `start` (None: git
            gave none), when it holds one; left out, it is asked here.
        listing: The caller's `project_identity.worktree_records` answer for
            `--git-dir <common>`, when it holds one, for the redirect check a
            linked worktree runs; left out, the check asks git.

    Returns:
        The identity root, or None when git is absent, times out, exits
        non-zero, the path is not inside a repository, or the repository is
        bare.
    """
    if common is None:
        common = main_repo_common_dir(start)
    if common is None:
        return None
    if toplevel is _TOPLEVEL_UNASKED:
        # A start inside a git dir is asked from its checkout.
        start, toplevel = _start_and_toplevel(start, common)
    if toplevel is None:
        # No working tree: a bare repository, or a repository git cannot
        # describe. There is no root to name.
        return None
    # NO ROOT WITHOUT THE GIT DIR. The git dir decides whether the forged-
    # worktree check runs at all, so a git dir git did not give, or one that
    # will not resolve, declines here; the caller's guard names the cause
    # (`gitfile_redirect`), as for every other refusal of that check.
    git_dir_raw = _git_rev_parse(start, "--git-dir")
    if git_dir_raw is None:
        return None
    try:
        git_dir = Path(git_dir_raw)
        if not git_dir.is_absolute():
            base = Path(start) if start is not None else Path.cwd()
            git_dir = base / git_dir
        git_dir = _resolved(git_dir)
        common_path = _resolved(common)
        root = _resolved(Path(toplevel))
    except (OSError, RuntimeError, ValueError):
        return None
    # NO ROOT GIT'S CONFIG ALONE CHOSE: the caller's guard names the cause
    # (`REDIRECT_WORK_TREE_ELSEWHERE`).
    if _work_tree_elsewhere(git_dir, toplevel):
        return None
    if git_dir != common_path:
        # `<common parent>/.git` matters only to a linked worktree, so only
        # here may a loop there decline the root.
        try:
            main_git = _resolved(common_path.parent / ".git")
        except (OSError, RuntimeError, ValueError):
            return None
        # ANY LINKED WORKTREE IS VERIFIED, of a main checkout or of a
        # submodule: a forged `.git` FILE naming another repository's
        # worktree admin dir makes every git answer agree, and a genuine
        # linked worktree is listed. The caller reports the refusal: every
        # resolver rung names it as `gitfile_redirect` through its own guard,
        # so a warning here would log the one cause twice.
        asked = Path(start) if start is not None else cwd_or_none()
        if asked is None:
            return None
        if _worktree_redirect(asked, common_path, git_dir=git_dir, toplevel=root, listing=listing):
            return None
        if main_git == common_path:
            # LINKED WORKTREE of a main checkout: the main checkout is the
            # identity.
            return common_path.parent
    return root


def _declared_path_exists(declared_dir: str) -> bool:
    """Whether a DECLARED project directory is still present on disk.

    The predicate that separates the live arm from the declined one. It is
    deliberately `exists()` (following symlinks), NOT `is_dir()` and NOT
    `lexists()`:

    - an existing non-directory keeps today's basename behaviour, so the live
      arm stays byte-identical;
    - a broken symlink is not a usable declaration: `exists()` follows the
      link and reports False, so it takes the declined arm. (This predicate
      makes no claim about what `record_resolution` would conclude; the
      decline is decided here, before the record is consulted.)

    Never raises: an unreadable or invalid path is "does not exist", which
    routes to the record lookup and then to the decline, never to a crash.
    """
    try:
        return Path(declared_dir).exists()
    except (OSError, RuntimeError, ValueError):
        # ValueError is listed for a contract reason, not a measured one:
        # `Path.exists()` happens to swallow it on Python 3.12, so this arm is
        # unreachable today. The "Never raises" guarantee above belongs to
        # THIS function and must not depend on a library's internal exception
        # policy, so the type is named here rather than left implicit.
        return False


class LegacyBucketWriteRefusedError(ValueError):
    """A repository session's write into a folder-name bucket was refused
    (`PACTMemory._refuse_legacy_write`). Caller input the session may not
    write, so a ValueError, but not a field-validation error: the CLI reports
    it as `LEGACY_BUCKET_WRITE_REFUSED`, a refusal (exit 1), with no field
    list."""


class PayloadIdRefusedError(ValueError):
    """A save or update payload's `project_id` that the payload fold refuses
    (`_folded_payload_project`; `database.folded_github_id` lists what it
    refuses). Invalid input: the CLI reports it as `INVALID_INPUT`, exit 2, with
    no field list, and the message names the rule, never the value."""


class HiddenBucketMoveRefusedError(LegacyBucketWriteRefusedError):
    """An update's `project_id` change on a row whose bucket this session's
    read hides (`hidden_legacy_buckets`: an excluded or unproven legacy
    candidate, a case variant, an ambiguous match or a suppressed name) was
    refused. Moving such a bucket is `project-id rekey`'s job, which judges
    the whole bucket; the CLI reports it as `LEGACY_BUCKET_WRITE_REFUSED`."""


class ProjectIdentityUnresolvedError(ProjectScopeDisagreementError):
    """A WRITE was refused because no project identity could be resolved.

    Distinct from the base class, whose cause is an env/record disagreement.
    Subclassed rather than replacing it so the existing
    `except ProjectScopeDisagreementError` sites keep catching this refusal,
    while the message names the real cause.

    Raised by `save()` only: every other write path either writes by
    `memory_id`, already refuses a None id, or funnels through `save()`.
    """


class PACTMemory:
    """
    High-level interface for PACT Memory operations.

    Provides a clean API for saving, searching, and managing memories
    with automatic project/session detection and file tracking.

    One instance serves one thread: a read keeps its per-call state on the
    instance.

    Usage:
        memory = PACTMemory()

        # Save a memory
        memory_id = memory.save({
            "context": "Working on authentication",
            "goal": "Add JWT refresh tokens",
            "lessons_learned": ["Redis INCR is atomic"],
            "decisions": [{"decision": "Use Redis", "rationale": "Fast TTL"}]
        })

        # Search memories
        results = memory.search("authentication tokens")

        # List recent memories
        recent = memory.list(limit=10)
    """

    def __init__(
        self,
        project_id: Optional[str] = None,
        session_id: Optional[str] = None,
        db_path: Optional[Path] = None
    ):
        """
        Initialize the PACTMemory API.

        Args:
            project_id: Project identifier. If not provided, it is the
                        repository identity of the first rung that resolves:
                        CLAUDE_PROJECT_DIR, the session record's project_dir,
                        the git root, then a repository the working
                        directory's marker walk finds (each reading its
                        repository's override file, then its origin), then
                        the user-scope setting (only
                        with no declaration and no repository found; a home
                        directory the marker walk reaches is not asked, so
                        it counts as none), then the working directory's
                        folder name (home scope warns).
            session_id: Session identifier. Auto-detected from context file if not provided.
            db_path: Custom database path. Uses default if not provided.

        Raises:
            ValueError: If a SUPPLIED `project_id` or `session_id` is not a
                non-empty string free of control characters and lone
                surrogates, or a supplied `project_id` is one the payload
                fold refuses (`database.folded_github_id` lists what it
                refuses, `github.com/Acme` among them). A supplied github.com id is
                folded as a pin is (`github.com/Acme/Widget` becomes
                `github.com/acme/widget`). A falsy supplied value still means "auto-detect"
                — the guard sits INSIDE the truthy branch, so
                `project_id=""` keeps its documented detection meaning
                instead of becoming a refusal. A value is refused here
                rather than at its first use because a SUPPLIED identifier
                is caller input that will reach a utf-8 TEXT binding, where
                it would otherwise fail as an unhandled UnicodeEncodeError.
                A DETECTED project id or session id is deliberately NOT
                validated here: by-id and read-only commands construct this
                object without binding it, so the paths that DO bind it
                refuse at their own ingress (see the `project_id` and
                `session_id` properties).
        """
        if project_id:
            # A caller-supplied project_id short-circuits detection entirely —
            # measured end to end, not inferred. It is also invisible to the
            # env/record scope guard, which takes no arguments and never sees
            # a payload, so "supplied" is the least-checked source of the six
            # and is exactly the one worth naming in the disclosure.
            #
            # THE GUARD SITS INSIDE THIS BRANCH, NOT IN FRONT OF IT. In front,
            # a falsy-but-present id would be refused, and `PACTMemory("")`
            # flips from "auto-detect" (documented, and the route the save
            # guard's remedy text names) to an error. The rule here is about
            # values a caller actually supplied; omission and falsy stay the
            # detection signal they have always been.
            if _unusable_identifier(project_id):
                raise ValueError(
                    "project_id, when supplied, must be a non-empty string "
                    "without control characters (U+0000-U+001F, "
                    "U+007F-U+009F) or lone surrogates (U+D800-U+DFFF); "
                    "pass nothing to auto-detect the project."
                )
            # The fold a payload id takes: a github.com id as a pin spells
            # it, and no id whose path holds a `;`.
            project_id = folded_github_id(project_id, "project_id")
            self._project_id: Optional[str] = project_id
            self._project_id_source = "supplied"
            # A SUPPLIED value names its own destination: past the payload fold
            # above it is not classified as canonical or as a folder name, so
            # the disclosure says so rather than guessing.
            self._project_id_shape = "caller"
            self._legacy_project_basename = None
            self._override_ignored = None
            # A SUPPLIED id does not widen: there is no legacy candidate and
            # therefore no gate root to carry. PINNED, not coded around.
            self._project_identity_root = None
            self._project_common_dir = None
            self._project_home_landing = False
            self._git_rung_root = None
            self._decline_reason = None
            self._decline_detail = None
            self._legacy_suppressed = None
            self._legacy_suppressed_name = None
        else:
            joined = project_identity.DETECTION_ANSWERS.get() is not None
            with detection_pass() as memos:
                detected = self._detect_project_identity_with_legacy()
                # THE SUPPRESSION DISCLOSURE ASKS INSIDE THE SAME PASS: its
                # common-dir question is the one detection just answered for
                # the identity root.
                suppression = (
                    _legacy_suppression(detected.identity_root, detected.identity_common_dir)
                    if detected.legacy_basename is None
                    else (None, None)
                )
            # The pass's own memos, not copies: the first legacy read asks
            # the same questions of the same directories. A joined pass's
            # memos are the outer caller's, and that read pops what it takes,
            # so it takes from copies and the caller keeps its answers.
            self._detection_common_dirs = dict(memos["common_dirs"]) if joined else memos["common_dirs"]
            self._detection_listings = dict(memos["listings"]) if joined else memos["listings"]
            self._project_id = detected.project_id
            self._project_id_source = detected.source
            # The name the PRE-change resolver produced for this location.
            # The read-scope union needs it to find rows filed under the old
            # key; it is carried from the detection pass, never re-derived.
            self._legacy_project_basename = detected.legacy_basename
            self._override_ignored = detected.override_ignored
            # THE ROOT THE WINNING RUNG RESOLVED. The plausibility gate and
            # the override read use this, not the process's cwd repository:
            # in a declared-repo session those differ, and gating on the cwd
            # would exclude the declared repo's own legacy bucket.
            self._project_identity_root = detected.identity_root
            self._project_common_dir = detected.identity_common_dir
            self._project_home_landing = detected.home_landing
            # THE GIT RUNG RESOLVED FROM THE PROCESS'S OWN LOCATION, so its
            # identity root IS the working directory's repository root: the
            # divergence check reuses it instead of asking git again.
            self._git_rung_root = (
                detected.identity_root
                if detected.source in ("origin remote", "git root") and detected.declared_rung is None
                else None
            )
            # STRUCTURED DECLINE DISCLOSURE, carried from the same pass. None
            # on every resolution that produced an id; otherwise
            # `{source, reason, override_path}` from `decline_record`, for
            # whichever rung declined and why.
            self._decline_reason = detected.decline_reason
            self._decline_detail = detected.decline_detail
            # STRUCTURED SUPPRESSION DISCLOSURE. A submodule admin dir yields
            # no legacy candidate; carry WHY and WHICH name, once, so every
            # later read can report it without another git call.
            self._legacy_suppressed, self._legacy_suppressed_name = suppression
            self._project_id_shape = (
                "canonical"
                if self._project_id is not None and is_canonical(self._project_id)
                else "basename"
                if self._project_id is not None
                else None
            )
            # THE DETECTED ID IS ADOPTED AS FOUND, NOT VALIDATED HERE — the
            # same rule as the detected session id below, for the same
            # reason. A by-id command (`get`/`update`/`delete` with a full
            # 32-character id) never binds this value, so refusing at
            # construction would gate the identity-independent by-id
            # capability on a value those calls do not use, and the CLI would
            # surface it as SYSTEM_ERROR. The public `project_id` property
            # may therefore expose an unusable value; every path that WOULD
            # bind it goes through `_project_scope()` (reads treat it as
            # unresolvable) or `_project_id_for_write()` (writes refuse with
            # the remedy text). Do not re-add the constructor check.
        if session_id:
            # Same branch placement and the same reason as project_id above.
            if _unusable_identifier(session_id):
                raise ValueError(
                    "session_id, when supplied, must be a non-empty string "
                    "without control characters (U+0000-U+001F, "
                    "U+007F-U+009F) or lone surrogates (U+D800-U+DFFF); "
                    "pass nothing to auto-detect the session."
                )
            self._session_id: Optional[str] = session_id
        else:
            # THE DETECTED ID IS ADOPTED AS FOUND, NOT VALIDATED HERE. It is
            # read from the session context file — a value this process did
            # not type — but a malformed one must not gate a READ: `search`,
            # `list`, `get`, `status` and `sync` construct this object and do
            # not bind the session id, so refusing at construction turns a
            # listing or diagnostics command into a crash over a value it
            # never uses. The public `session_id` property may therefore
            # expose an unusable value; every path that WOULD bind it guards
            # at its own ingress: save() validates the adopted value before
            # defaulting it into the row, update() validates any
            # payload-supplied session id, and list(session_only=True)
            # treats an unusable value as "no records from this session"
            # rather than binding it. Do not re-add the constructor check —
            # it is exactly what made reads gate on a write value.
            self._session_id = self._detect_session_id()
        self._db_path = db_path

        # Cache for the cwd's main repo root and its canonical identity, read
        # by the location-divergence check on every save. `False` means "not
        # yet resolved"; None is a real answer (not in a repo). BOTH ARE
        # KEYED ON `_cwd_cache_dir`, the working directory they were derived
        # for: a process that changes directory after construction gets them
        # derived again (`_refresh_cwd_cache`), so a save from another
        # repository still warns. While the directory is unchanged the seed
        # and the cached answers stand, and no git call repeats.
        self._cwd_cache_dir: Optional[Path] = cwd_or_none()
        self._cwd_repo_root: Any = (
            self._git_rung_root if self._git_rung_root is not None else False
        )
        self._cwd_repo_id: Any = False
        # Set by `_read_project_scopes` when it decides whether a populated
        # legacy bucket joins this read. Process state, not a store write.
        self._legacy_scope_state: Optional[dict] = None

        # Session file tracking (populated by hooks)
        self._session_files: List[str] = []

        # Reason code from the most recent save() or update(), or None when the
        # last write had nothing to report. save() returns a bare memory_id, so
        # this is how a caller reaches the embedding outcome without changing
        # that signature.
        self._last_embedding_status: Optional[str] = None
        # File links the most recent update() left on their old project
        # because their recorded path could not be re-tracked. See
        # _cascade_rekey: a quarantined link is reported, never fatal.
        self._last_cascade_skipped: int = 0

        # Outcome of the most recent save()'s CLAUDE.md sync, or None before
        # any save has run. Unlike the embedding status above, this is set on
        # EVERY save, success included -- see `last_sync_status` for why the
        # two neighbours differ.
        self._last_sync_status: Optional[str] = None

        # Scope disclosure for the most recent COMPLETED save. It is NOT total
        # and does not belong beside `last_sync_status`, which is: that one is
        # set on every branch, refusal included, so its absence has one
        # meaning. This one is assigned only AFTER the store write verifies, so
        # its ABSENCE MEANS THIS PROCESS DID NOT CONFIRM A FILING — no save ran
        # on this instance, or a save ran and exited before its write was
        # verified.
        #
        # ABSENT IS NOT "NOT FILED", AND THE DIFFERENCE IS OBSERVED RATHER THAN
        # THEORETICAL. A save can raise AFTER `create_memory` returned an id
        # and before the read-back succeeds; the row is then IN THE STORE with
        # this field absent. The store write completing and the call still
        # failing is the ordinary shape here, not a corner case — a live hang
        # downstream of the write, in the embedding step, leaves a complete
        # record behind a call that never returned. So absence licenses "I did
        # not confirm a filing" and NOTHING STRONGER. Do not read it as a
        # filing, and do not read it as the absence of one.
        #
        # THE ASYMMETRY IS DELIBERATE AND IT IS THE POINT. Assigning it early
        # would make absence single-valued, at the price of making PRESENCE
        # two-valued: a save that raised at the store write would leave a
        # populated dict byte-identical to a successful one, and a reader could
        # not tell a completed filing from one that never landed. Between a
        # wide honest absence and a narrow lying presence, this field takes the
        # absence — absence sends a reader to look, a false presence answers
        # them.
        #
        # What absence NEVER means, in either state, is "the scope was fine".
        # It reports rather than judges, so it has no false-positive rate by
        # construction.
        self._last_project_scope: Optional[Dict[str, Any]] = None

        logger.debug(
            f"PACTMemory initialized: project={self._project_id}, session={self._session_id}"
        )

    @staticmethod
    def _find_project_root(start: Path, skipped_git: frozenset = frozenset()) -> Path:
        """
        Walk UP from `start` looking for a project marker; return the first
        marker-containing directory.

        Markers (any of):
        - `.git` (file or dir — submodules use a file)
        - `.claude/` directory
        - `CLAUDE.md` at either supported location (./ or .claude/)

        If no marker is found walking to the filesystem root, returns `start`
        unchanged (fallback to original CWD-basename behavior).

        Args:
            start: Path to begin the walk from (typically Path.cwd()).
            skipped_git: resolved directories whose `.git` is not a marker
                (the cwd-marker rung passes the ones git looked past).

        Returns:
            First ancestor (inclusive of `start`) containing a project marker,
            or `start` if none found.
        """
        try:
            current = _resolved(start)
        except (OSError, RuntimeError):
            return start
        for parent in [current] + list(current.parents):
            if parent not in skipped_git and (parent / ".git").exists():
                return parent
            if (parent / ".claude").is_dir():
                return parent
            if (parent / "CLAUDE.md").exists():
                return parent
            if (parent / ".claude" / "CLAUDE.md").exists():
                return parent
        return start  # fallback: use original

    @staticmethod
    def _legacy_project_name(
        common_dir: Optional[Path], root: Optional[Path]
    ) -> Optional[str]:
        """The PRE-change resolver's output for this location.

        It is `common_dir.resolve().parent.name`, which is what the old
        resolver returned, NOT the new identity root's name. The two differ
        exactly where this matters: a submodule's common dir is
        `<super>/.git/modules/vendor/sub`, so the old bucket is `vendor` while
        the new identity root is `sub`; an external `--separate-git-dir` puts
        the common dir outside the working tree. Unioning on the NEW name
        would look for a bucket that never existed and report no candidate at
        all — silent loss of every pre-upgrade row.

        A SUBMODULE ADMIN DIR YIELDS NO CANDIDATE AT ALL. The name there is
        chosen by the superproject's tracked `.gitmodules` (`modules`,
        `vendor`, `checks` — whatever path the superproject writes), so it is
        a REPOSITORY-CHOSEN BUCKET NAME and admitting it to the union would
        let a checkout read another project's memories. An ordinary
        `--separate-git-dir` checkout is NOT suppressed: its common dir is an
        arbitrary external path, not `<...>/.git/modules/<name>`, and it
        keeps its pre-upgrade name. The suppression is disclosed by the read
        scope when the bucket holds rows (`_suppressed_bucket_rows`).
        """
        if common_dir is not None:
            # A submodule admin dir gives None, disclosed by the read scope
            # only when the bucket holds rows (`_suppressed_bucket_rows`). One
            # rule with the file-reading twin (`pre_change_name_of_common`).
            return pre_change_name_of_common(common_dir)
        if root is not None:
            return Path(root).name
        return None

    @staticmethod
    def _warn_override_ignored(identity: "RootIdentity") -> None:
        """Report an unusable override once, at the rung that read it."""
        ignored = identity.override_ignored
        if not ignored:
            return
        if ignored.get("path") is None:
            # THE PATH IS WITHHELD, NOT THE REPORT: the checkout's `.git` is
            # a redirect, or points at an outside git directory that is no
            # linked worktree's or submodule's admin dir.
            logger.warning(
                "ignoring an unusable project override (%s) in the git "
                "directory this checkout's `.git` points at; resolution "
                "continues without it. Pinning that directory is a user "
                "decision: see the pact-memory skill.",
                ignored.get("reason"),
                extra=_IDENTITY_RECORD,
            )
            return
        logger.warning(
            "ignoring the project override at %r (%s); resolution continues "
            "without it.",
            ignored.get("path"),
            ignored.get("reason"),
            extra=_IDENTITY_RECORD,
        )

    @staticmethod
    def _declared_dir_identity(declared_dir: str, source: str) -> "_DetectedIdentity":
        """The identity a DECLARED directory belongs to, as one record.

        Shared by Strategy 1 (CLAUDE_PROJECT_DIR) and Strategy 1.5 (the
        session record). The identity root is the repository root of the
        declared directory — a worktree main root, a recorded checkout, or the
        declared path itself — and it is carried so the plausibility gate and
        the override read use the SAME root the identity came from.

        The legacy basename is `common_dir.resolve().parent.name` whenever a
        common dir exists, because that is what the PRE-change resolver
        produced; see `_legacy_project_name`.

        A declared directory that no longer exists declines. A declaration
        whose repository has a remote that could not be read or represented also
        declines: never a basename for a real but unrepresentable remote,
        because a basename there is a silently different bucket. A decline
        keeps the declaration's own label as `source`.

        A declared directory inside a git dir stands for the checkout that git
        dir belongs to (`_git_dir_start`).
        """
        declared_common_dir = main_repo_common_dir(declared_dir)
        # The toplevel is asked once and handed to the root lookup and to the
        # home check, which both need it.
        mapped_dir, declared_toplevel = _start_and_toplevel(declared_dir, declared_common_dir)
        declared_dir = cast(str, mapped_dir)
        try:
            declared_root = _resolved(Path(declared_dir))
        except (OSError, RuntimeError, ValueError):
            # ValueError: a NUL byte (or another embedded invalid value) in a
            # session record must read as "cannot resolve", not crash the
            # resolver.
            declared_root = None
        declared_main_root = main_repo_root(
            declared_dir, declared_common_dir, toplevel=declared_toplevel
        )
        # WHAT THE PRE-CHANGE RESOLVER NAMED THIS DECLARATION, carried on every
        # result below that the pre-change resolver would also have named.
        pre_change = _pre_change_declared_name(
            declared_dir, declared_root, declared_common_dir
        )

        def done(detected: "_DetectedIdentity") -> "_DetectedIdentity":
            return detected._replace(pre_change_name=pre_change)

        # Compare via normcase so a case-insensitive filesystem does not fire
        # the rewrite for paths that differ only in case.
        if (
            declared_main_root is not None
            and declared_root is not None
            and os.path.normcase(str(declared_main_root))
            != os.path.normcase(str(declared_root))
        ):
            return done(PACTMemory._identity_at_root(
                declared_main_root,
                declared_common_dir,
                asked_root=declared_root or Path(declared_dir),
                source=source,
                label=source,
                toplevel=declared_toplevel,
            ))
        # A FORGED WORKTREE-ADMIN POINTER DECLINES HERE. `main_repo_root`
        # correctly refuses the redirect and returns None, but the fall-through
        # below would then hand `detect_id_for_root` the DECLARED directory
        # paired with the VICTIM's common dir, and the origin read binds the
        # victim. The asked-root predicate cannot see this shape: the target's
        # basename is the worktree's name, not `.git`, and it is not under
        # `.git/modules/`. Measured: both the declared root and a declared
        # subdirectory bound `github.com/victim/secret-lib`.
        #
        # A BARE repository also has `main_repo_root() is None`, but its git
        # dir EQUALS its common dir, so `_worktree_redirect` answers False; the
        # guard declines it `no_working_tree`, exactly as on every rung.
        live_root = declared_main_root or declared_root or Path(declared_dir)
        if declared_main_root is None and declared_root is not None:
            # A `.git`-MARKED BUT UNANSWERABLE declared directory declines for
            # the same reason as the git rung; a non-git declared path has no
            # marker and keeps the designed basename. `toplevel=None`:
            # `main_repo_root` found no root, so git gave none.
            guarded = _root_guard(
                declared_root, declared_common_dir, source, label=source,
                root=live_root if declared_common_dir is None else None,
                toplevel=None,
                no_working_tree_detail=(
                    f"declared via {source}: {declared_dir!r} is a bare repository, "
                    "or git cannot describe its working tree"
                ),
            )
            if guarded is not None:
                return done(guarded)

        # GONE-DECLARATION ARM. Reached only when the live rewrite could not
        # fire AND the declared path does not resolve to an existing target.
        if not _declared_path_exists(declared_dir):
            # Function-level: the shared package is importable only after
            # pact_session's sys.path bootstrap has run at module import.
            from shared.project_scope import recorded_main_root

            # AN INVALID DECLARATION MUST NOT CRASH THE RESOLVER. A corrupt
            # session record can carry a NUL byte, which `os.path.realpath`
            # rejects with ValueError. Catch it HERE, at the boundary this
            # module owns.
            try:
                recorded_root = recorded_main_root(
                    Path(declared_dir),
                    get_worktree_identity_from_session_record(),
                )
            except (OSError, RuntimeError, ValueError):
                recorded_root = None
            if recorded_root is None:
                return _decline(
                    source,
                    "declaration_unresolved",
                    label=source,
                    detail=(
                        f"declared via {source}: {declared_dir!r} does not exist "
                        "and no verified worktree identity record names it; no "
                        "name was derived from the path"
                    ),
                )
            recorded_label = "worktree identity record"
            # The pre-change resolver named a recorded declaration by the
            # recorded checkout itself.
            pre_change = recorded_root.name
            recorded_common_dir = main_repo_common_dir(str(recorded_root))
            recorded_toplevel = (
                _git_rev_parse(str(recorded_root), "--show-toplevel")
                if recorded_common_dir is not None
                else None
            )
            # The same guards as every other rung, on the recorded checkout.
            guarded = _root_guard(
                recorded_root, recorded_common_dir, recorded_label,
                label=recorded_label, root=recorded_root, toplevel=recorded_toplevel,
            )
            if guarded is not None:
                return done(guarded)
            # The record's own label is disclosed; a decline's record names the
            # rung that asked, as it always has. The identity read asks about
            # the recorded checkout, the root the guard just judged: the
            # declared directory is gone, so a `.git` predicate evaluated on
            # it sees no marker and passes whatever the recorded root holds.
            return done(PACTMemory._identity_at_root(
                recorded_root,
                recorded_common_dir,
                asked_root=recorded_root,
                source=source,
                label=recorded_label,
                toplevel=recorded_toplevel,
            ))
        return done(PACTMemory._identity_at_root(
            live_root, declared_common_dir, asked_root=Path(declared_dir),
            source=source, label=source, toplevel=declared_toplevel,
        ))

    @staticmethod
    def _identity_at_root(
        root: Path,
        common_dir: Optional[Path],
        *,
        asked_root: Optional[Path],
        source: str,
        label: str,
        decline_label: Optional[str] = None,
        toplevel: Optional[str] = None,
    ) -> "_DetectedIdentity":
        """Detect the identity of one established root and wrap it as a record.

        `label` is the disclosed source when an id is found (an override pin
        discloses `override file` instead); `decline_label` is the disclosed
        source when the root declines (defaults to `label`).

        A CHECKOUT THAT IS THE USER'S HOME IS A HOME LANDING on every rung
        that reaches it, declared or discovered, repository or not: it warns
        and keeps the folder name, and is never canonicalised. A dotfiles home
        would otherwise give every directory under it that repository's id.
        The checkout tested is the one the session is in, not the identity
        root, and it is a landing when EITHER of the two answers naming it is
        HOME: the directory holding the nearest `.git` marker above
        `asked_root`, and git's worktree toplevel for `asked_root`
        (`toplevel`, the answer the rung already holds). They differ where
        git skips a `.git` that is not a git directory (an empty or partial
        directory, a dangling symlink): the marker names the folder holding
        it, git the repository around it. So a home that is a linked worktree
        of a repository stored elsewhere is a landing, a main checkout at home
        is not one for a session in its worktree outside home, and a stray
        `.git` under a home repository does not move the landing off it.
        """
        legacy_name = PACTMemory._legacy_project_name(common_dir, root)
        landing = _home_checkout(root, asked_root, toplevel)
        if landing is not None:
            _warn_home_landing(landing)
            return _DetectedIdentity(
                project_id=landing.name,
                source=label,
                legacy_basename=legacy_name,
                override_ignored=None,
                identity_root=landing,
                home_landing=True,
            )
        # One pass reads a root's identity (override and origin) once.
        identity = project_identity.detection_answer(
            ("identity", project_identity.question_dir(root), str(common_dir), str(asked_root)),
            lambda: detect_id_for_root(root, common_dir, asked_root=asked_root),
        )
        PACTMemory._warn_override_ignored(identity)
        if (
            identity.project_id is not None
            and identity.detail in (
                project_identity.REMOTE_HELPER_DETAIL,
                project_identity.UNUSABLE_ORIGIN_DETAIL,
                project_identity.LOOPBACK_ORIGIN_DETAIL,
            )
            and str(root) not in _REMOTE_HELPER_WARNED
        ):
            # ONCE PER ROOT, AND NEVER THE URL: a helper address can carry an
            # account id or a token.
            _REMOTE_HELPER_WARNED.add(str(root))
            logger.warning(
                "project_id for %r is its folder-name id %r: %s.",
                str(root), identity.project_id, identity.detail,
                extra=_IDENTITY_RECORD,
            )
        if identity.project_id is not None:
            logger.debug(
                "project_id detected from %s: %s", source, identity.project_id
            )
            return _DetectedIdentity(
                project_id=identity.project_id,
                source=_disclosed_source(identity, label),
                legacy_basename=legacy_name,
                override_ignored=identity.override_ignored,
                identity_root=root,
                identity_common_dir=common_dir,
            )
        return _decline_detected(
            identity,
            source,
            label=decline_label or label,
            root=root,
            legacy=legacy_name,
        )

    @staticmethod
    def _detect_project_identity_with_legacy() -> "_DetectedIdentity":
        """Detect the project identity, its provenance, and the legacy name.

        The precedence is `supplied` (handled by the constructor, never here)
        -> CLAUDE_PROJECT_DIR -> session record -> git root -> a repository
        the cwd marker finds -> user setting -> the cwd marker's folder name.
        The repository override is NOT a rung of its own: it
        follows the identity root, so each root rung reads its own
        `<git-common-dir>/pact-project-id`. That is what stops a cwd pin from
        retargeting a declared session, and what stops a declared repo's pin
        from being silently ignored.

        A declaration that is PRESENT but cannot be honoured DECLINES before
        the user-scope setting is consulted: a stale declaration must not be
        silently absorbed by a user setting. The setting answers only when no
        declaration was present at all and no repository was found, so a
        repository pin outranks it wherever one is read. No rung reads a pin
        when the checkout the session is in is the HOME directory, a linked
        worktree included (inside a repository, a stray `.git` that git looks
        past does not make its folder a checkout): the git-root, declared and recorded rungs land
        there on its folder name, and the cwd-marker rung, whose HOME landing
        never asks git, binds the user setting there when one exists. A
        session in a worktree outside HOME reads its repository's pin even
        when the main checkout is HOME.
        """
        # A DECLARATION THAT WAS PRESENT BUT NAMED NO PROJECT. Local only: no
        # instance, module or thread state.
        declined_declaration = False
        # The STRUCTURED reason from the highest-priority declaration that
        # declined, so `project-id show` can name it when no later rung
        # answers. First non-None wins: the env declaration outranks the
        # session record.
        declined_reason: Optional[dict] = None
        # THE ROOT A DECLINED DECLARATION NAMED, carried so the folder-name
        # fallback derives from the winning rung's location rather than the
        # process cwd. First non-None wins for the same reason.
        declined_root: Optional[Path] = None

        # Strategy 1: Environment variable (original behavior)
        project_dir = os.environ.get("CLAUDE_PROJECT_DIR")
        if project_dir:
            detected = PACTMemory._declared_dir_identity(project_dir, "CLAUDE_PROJECT_DIR")
            if detected.project_id:
                return _declared_origin_disclosed(detected, "CLAUDE_PROJECT_DIR")
            if _is_live_decline(detected):
                # A LIVE declaration that declines ENDS resolution.
                return detected._replace(source="unresolved")
            declined_reason = declined_reason or detected.decline_reason
            declined_root = declined_root or detected.identity_root
            declined_declaration = True

        # Strategy 1.5: session record (inert under pytest: the discovery
        # refuses test processes).
        record_dir = get_project_dir_from_session_record()
        if record_dir:
            detected = PACTMemory._declared_dir_identity(record_dir, "session record")
            if detected.project_id:
                return _declared_origin_disclosed(detected, "session record")
            if _is_live_decline(detected):
                # A LIVE declaration that declines ENDS resolution.
                return detected._replace(source="unresolved")
            declined_reason = declined_reason or detected.decline_reason
            declined_root = declined_root or detected.identity_root
            declined_declaration = True

        # Strategy 2: Git repository root (worktree-safe). A process inside
        # a git dir (git gives a common dir but no top level) asks from the
        # checkout that git dir belongs to; one with no such checkout (a bare
        # repository, a separate-git-dir store) asks from where it is. A
        # submodule's git dir gets its top level from git and is asked as is.
        start_arg: Optional[str] = None
        asked_start = cwd_or_none()
        cwd_common_dir = main_repo_common_dir()
        if cwd_common_dir is not None:
            # The pre-change resolver named every repository it reached here,
            # bare and redirected included, by its common dir's parent.
            git_pre_change = common_dir_parent_name(cwd_common_dir) or None
            start_arg, cwd_toplevel = _start_and_toplevel(None, cwd_common_dir)
            if start_arg is not None:
                asked_start = Path(start_arg)
            repo_root = main_repo_root(common=cwd_common_dir, toplevel=cwd_toplevel, start=start_arg)
            if repo_root is None:
                # NO ROOT: a forged worktree pointer, a missing toplevel (a
                # bare repository gives none), or a git dir git did not give
                # or that would not resolve. The guard reports a redirect as a
                # redirect, a missing git dir by its own arm, and every other
                # cause as having no working tree. With a common dir and
                # `toplevel=None` the guard always declines, so the result is
                # never None here.
                guarded = cast("_DetectedIdentity", _root_guard(
                    asked_start, cwd_common_dir, "git root",
                    toplevel=None,
                    no_working_tree_detail=(
                        "the process's repository is bare, or git cannot "
                        "describe its working tree"
                    ),
                ))
                return guarded._replace(pre_change_name=git_pre_change)
            detected = PACTMemory._identity_at_root(
                repo_root,
                cwd_common_dir,
                asked_root=asked_start,
                source="git root",
                label="git root",
                decline_label="unresolved",
                toplevel=cwd_toplevel,
            )._replace(pre_change_name=git_pre_change)
            # THE DISCLOSURE DECISION LIVES IN ONE PLACE: a canonical id
            # discloses its remote, a pin discloses the override file,
            # and anything else is the git root's folder name.
            if detected.source == "git root" and is_canonical(detected.project_id):
                return detected._replace(source="origin remote")
            # AN ID OR A DECLINE, RETURNED AS IT IS. A decline here is a REAL
            # remote that cannot be represented: falling through to a
            # basename would file this project under a different bucket from
            # the one its remote names, which is the defect this change
            # exists to remove.
            return detected
        # A `.git`-MARKED DIRECTORY WHERE GIT CANNOT ANSWER DECLINES. Falling
        # through to a folder name here files the project in a silently
        # different bucket. git absent from PATH, a corrupted or partial
        # `.git`, or a timeout all take this arm; a genuinely non-git umbrella
        # has no marker and keeps its designed basename fallback.
        broken_start = cwd_or_none()
        broken_marker = _unanswerable_repository(broken_start)
        if broken_marker is not None:
            # With no declaration the pre-change resolver fell through to the
            # cwd marker and named it; with one, it refused.
            return _decline(
                "git root",
                "broken_git_marker",
                pre_change_name=(
                    PACTMemory._find_project_root(broken_start).name or None
                    if not declined_declaration and broken_start is not None
                    else None
                ),
                detail=(
                    "the working directory is inside that work tree; "
                    f"{_MARKER_CLAUSE}{str(broken_marker)!r}"
                ),
                broken_marker=broken_marker,
            )
        # git not installed, not a repo, or command timed out
        logger.debug("Git detection failed, falling back to cwd")

        # A PRESENT DECLARATION THAT COULD NOT BE HONOURED DECLINES HERE, and
        # BEFORE the user setting: absorbing a stale declaration into a
        # user-scope pin hides the failure instead of reporting it. Strategy 3
        # is skipped for the same reason it always was — it names the PROCESS,
        # not the session.
        if declined_declaration:
            logger.warning(
                "project_id unresolved: the git root did not answer either, "
                "so Strategy 3 is skipped and no project scope was derived.",
                extra=_IDENTITY_RECORD,
            )
            return _DetectedIdentity(
                project_id=None,
                source="unresolved",
                legacy_basename=None,
                override_ignored=None,
                identity_root=declined_root,
                decline_reason=declined_reason,
            )

        # Strategy 3: Current working directory — walk UP to nearest project
        # marker. A walk that lands on HOME WARNS and never canonicalises.
        unresolved = _DetectedIdentity(
            project_id=None, source="unresolved", legacy_basename=None,
            override_ignored=None, identity_root=None,
        )
        ignored_setting: Optional[dict] = None
        try:
            cwd_start = cwd_or_none()
            cwd_root = None
            cwd_common_dir = None
            marker_toplevel = None
            # A `.git` GIT LOOKED PAST IS NO MARKER: when git, asked at the
            # walk's root, answers with a git dir other than that root's
            # `.git` (`_git_skips_marker`),
            # the walk runs again without that `.git`, so the root is where
            # the same folder with no `.git` would land. The answers asked at
            # a root are kept, so no root is asked twice.
            skipped: set = set()
            asked: dict = {}
            while cwd_start is not None:
                cwd_root = PACTMemory._find_project_root(cwd_start, frozenset(skipped))
                cwd_common_dir = marker_git_dir = marker_toplevel = None
                if not cwd_root.name or _is_home(cwd_root):
                    break
                key = Path(os.path.realpath(cwd_root))
                if key not in asked:
                    common = main_repo_common_dir(str(cwd_root))
                    asked[key] = (common, *(
                        _git_dir_and_toplevel(str(cwd_root)) if common is not None else (None, None)
                    ))
                cwd_common_dir, marker_git_dir, marker_toplevel = asked[key]
                if key in skipped or not _git_skips_marker(cwd_root, cwd_common_dir, marker_git_dir):
                    break
                skipped.add(key)
            if cwd_root is not None and cwd_root.name and not _is_home(cwd_root):
                # A REPOSITORY THE WALK FINDS DECIDES BEFORE THE USER SETTING,
                # exactly as on the git-root rung: it binds its pin or its
                # origin, or declines, and the setting is never read. The same
                # guards as the declared rungs: a marker without a git answer,
                # the forged worktree-admin shape, and a repository with no
                # working tree (`main_repo_root` is not called on this rung, so
                # the guard asks git). This rung meets a `.git` marker when git
                # cannot see the checkout from the cwd: a
                # `GIT_CEILING_DIRECTORIES` entry above the cwd hid it from git
                # and from `find_git_marker`, but `_find_project_root` does not
                # stop at a ceiling, and `git -C <root>` examines the root
                # itself.
                if cwd_common_dir is not None and marker_git_dir is None:
                    # git answered with a common dir but gave no git dir for
                    # the marker (it failed, or printed back an option it
                    # predates): a marker git could not answer for, not one
                    # without a working tree.
                    cwd_marker = find_git_marker(cwd_root)
                    return _decline(
                        "cwd",
                        "broken_git_marker",
                        root=cwd_root,
                        pre_change_name=cwd_root.name,
                        detail=(
                            f"cwd: {str(cwd_root)!r} gave no git dir; {_MARKER_CLAUSE}{str(cwd_marker)!r}"
                            if cwd_marker is not None
                            else f"cwd: {str(cwd_root)!r} gave no git dir"
                        ),
                        broken_marker=cwd_marker,
                    )
                guarded = _root_guard(
                    cwd_root, cwd_common_dir, "cwd", root=cwd_root, toplevel=marker_toplevel,
                    git_dir=marker_git_dir,
                )
                if guarded is not None:
                    return guarded._replace(pre_change_name=cwd_root.name)
            if cwd_common_dir is None:
                # Strategy 3.5: the USER-SCOPE setting. Reached only when NO
                # declaration was present, no repository answered from the cwd,
                # and the cwd marker found no repository: a repository found on
                # any route has decided by now, so a repo-scoped override and
                # this setting never disagree within one resolution — that is
                # why there is no disagreement warning to emit. The one
                # repository it outranks is a checkout that is the HOME
                # directory (a linked worktree included), on this route only:
                # the walk's HOME landing never asks git (the git-root rung
                # reaches such a home and lands there instead).
                user_config = get_user_memory_dir() / "config.json"
                setting_ignored: list = []
                user_setting = read_user_setting(user_config, setting_ignored)
                if setting_ignored:
                    # Disclosed as an ignored pin is: resolution continues as
                    # if no setting were present.
                    ignored_setting = setting_ignored[0]
                    unresolved = _DetectedIdentity(
                        project_id=None, source="unresolved", legacy_basename=None,
                        override_ignored=ignored_setting, identity_root=None,
                    )
                if user_setting is not None:
                    # THE PRE-CHANGE VALUE IS STILL COMPUTABLE, so it is
                    # carried. It names the rows filed under the folder name:
                    # a canonical setting judges that bucket as its legacy
                    # candidate, and a folder-name setting other than the
                    # folder's own name leaves it out of every read and names
                    # it once with its row count
                    # (`_setting_hidden_bucket`). Dropping it would also make
                    # `detect_project_basename()` return None, which makes the
                    # backlog writer refuse to write at all.
                    # `_find_project_root` falls back to the cwd itself, which
                    # is exactly the value the pre-change resolver produced for
                    # this location. A DELETED CWD leaves `cwd_root` None and
                    # must not crash construction: the setting still answers.
                    setting_name = cwd_root.name if cwd_root is not None else None
                    return _DetectedIdentity(
                        project_id=user_setting,
                        source="user setting",
                        legacy_basename=setting_name,
                        override_ignored=None,
                        identity_root=cwd_root,
                        pre_change_name=setting_name,
                    )
                if cwd_root is None or not cwd_root.name:
                    return unresolved
            # A repository or a folder, HOME included: `_identity_at_root`
            # lands a HOME checkout on its folder name and warns.
            cwd_root = cast(Path, cwd_root)
            disclosure = {"override_ignored": ignored_setting} if ignored_setting is not None else {}
            detected = PACTMemory._identity_at_root(
                cwd_root,
                cwd_common_dir,
                asked_root=cwd_root,
                source="cwd",
                label="cwd",
                decline_label="unresolved",
                toplevel=marker_toplevel,
            )._replace(pre_change_name=cwd_root.name, **disclosure)
            # A canonical id discloses its remote, as on the git-root rung.
            if detected.source == "cwd" and is_canonical(detected.project_id):
                return detected._replace(source="origin remote")
            return detected
        except OSError:
            logger.debug("Failed to detect project_id from cwd")
        return unresolved

    @staticmethod
    def _detect_project_id() -> Optional[str]:
        """Project id only — the long-standing signature, kept verbatim.

        Callers outside this module (and the precedence pins in
        test_project_dir_resolution.py) expect a bare string, so the richer
        variant is added BESIDE this rather than by changing this return type.
        """
        return PACTMemory._detect_project_id_with_source()[0]

    @staticmethod
    def detect_project_basename() -> Optional[str]:
        """The FOLDER-NAME id the PRE-change resolver produced here, or None.

        For callers that use the id as a FILE NAME. A canonical id contains
        `/`, so using one as a path component silently nests the file and
        orphans every existing `<basename>.json` — the backlog does exactly
        that, so it asks for this shape explicitly.

        It returns the pre-change value AND NOTHING ELSE: where the pre-change
        resolver refused, this refuses too, so the backlog writer refuses in
        exactly the states it always did. No walk of the cwd or of the
        identity root stands in for a missing value.
        """
        return PACTMemory._detect_project_identity_with_legacy().pre_change_name

    @staticmethod
    def _detect_project_id_with_source() -> "tuple[Optional[str], str]":
        """Detect the identity and name the rung that decided it.

        Detection order:
        1. CLAUDE_PROJECT_DIR environment variable (original behavior)
        1.5. Session record — the project_dir session_init persisted at
           SessionStart. BELOW env (a present declaration wins) and ABOVE git:
           in a multi-repo workspace the cwd's git root can be the WRONG
           scope, so the session's own recorded identity outranks it.
        2. Git repository root (worktree-safe)
        3. A repository the cwd marker finds, then the user-scope setting,
           then the cwd marker's folder name.

        A declaration that is present but cannot be honoured declines. `source`
        is one of `supplied`, `override file`, `CLAUDE_PROJECT_DIR`,
        `session record`, `worktree identity record`, `origin remote`,
        `git root`, `remote helper`, `unusable origin`, `loopback origin`,
        `user setting`, `cwd`, `unresolved`.
        """
        detected = PACTMemory._detect_project_identity_with_legacy()
        return detected.project_id, detected.source


    @staticmethod
    def _detect_session_id() -> Optional[str]:
        """Detect session ID from PACT context file."""
        return get_session_id_from_context_file() or None

    @property
    def project_id(self) -> Optional[str]:
        """Get the current project ID.

        A DETECTED value is exposed AS FOUND and may be unusable (a control
        character, a lone surrogate); a SUPPLIED constructor value was
        validated and is always usable. This asymmetry is deliberate: by-id
        commands (`get`/`update`/`delete` with a full 32-character id) and
        most reads construct a PACTMemory without binding the project id, so
        the constructor must not refuse a value those calls never use. Every
        path that WOULD bind the value goes through `_project_scope()` (reads
        treat it as unresolvable) or `_project_id_for_write()` (writes refuse
        with remedy text).
        """
        return self._project_id

    def _detected_project_id_is_unusable(self) -> bool:
        """Whether the ADOPTED project id cannot bind to a utf-8 TEXT column.

        A SUPPLIED value is validated in the constructor, so this can only be
        true for a DETECTED one: a control character or lone surrogate from
        an environment, git or cwd-derived basename, which
        `_unusable_identifier` is the single rule for.
        """
        return (
            self._project_id is not None
            and _unusable_identifier(self._project_id)
        )

    def _project_scope(self) -> Optional[str]:
        """The project id a READ may bind, or None when identity is unusable.

        "Unusable" covers BOTH no detected identity and a detected value that
        cannot be bound. Callers treat None as no records — never as "every
        project" — so a malformed directory name degrades a project-scoped
        read to the empty answer instead of raising from the TEXT binding.
        """
        if self._detected_project_id_is_unusable():
            return None
        return self._project_id

    def _schema_present(self) -> bool:
        """Whether this READ may proceed against the store.

        "Zero CREATE" is SCOPED TO AN EXISTING STORE (the accepted ruling).
        An existing store without a schema (0 bytes, a truncated file) answers
        the empty result and is never initialised by a read. An ABSENT store
        is decided by ORIGIN: on the DERIVED route the first memory operation
        bootstraps directory + file + schema — the pre-existing initialisation
        path, a separately asserted exception the security change did not take
        on — while a store the caller NAMED answers empty and is not created.
        """
        from .database import get_db_path

        try:
            # `get_db_path` performs the derived DIRECTORY creation as a path
            # side effect; the store file/schema decision is separate.
            store = get_db_path()
        except (OSError, RuntimeError, ValueError):
            store = self._db_path or resolve_db_path()
        if not _store_present(store):
            return store_path_origin() in DERIVED_STORE_ORIGINS
        return _store_schema_present(str(store))

    def _ensure_ready_for_read(self, judge_scope: bool = True) -> None:
        """Run `_ensure_ready()` for a READ verb.

        `judge_scope` False is for a read that never uses the read scope (a
        by-id `get` of a full id): the scope is not computed, so no git call,
        census or legacy warning runs, and the catch-up embeds nothing.

        A store that exists is only read, so the initialization runs inside
        the read scope: no schema DDL, no column migration and no embedding
        migration. The only writes it may make are the embedding catch-up's
        three, each for the projects this read covers and only into a vector
        table that already exists at the current dimension: it adds vector
        rows for memories not yet embedded, moves a vector a rekey left under
        its memory's old project id to the new one, and removes vectors whose
        memory is gone. Otherwise the catch-up is postponed to the first call
        outside the scope. An absent
        store reaches a read verb only on
        the derived route (see `_schema_present`), where the first memory
        operation creates the store and its schema, so that call runs outside
        the scope.
        """
        from .database import get_db_path

        try:
            store = get_db_path()
        except (OSError, RuntimeError, ValueError):
            store = self._db_path or resolve_db_path()
        present = _store_present(store)
        if present and not judge_scope:
            with read_only_scope(), catchup_projects(()):
                _ensure_ready()
        elif present:
            with read_only_scope():
                # The catch-up embeds only the rows this read covers.
                try:
                    scope = self._read_project_scopes()
                except Exception:
                    scope = None
                with catchup_projects(scope or ()):
                    _ensure_ready()
                if scope is not None:
                    # The read verb takes this scope instead of judging again.
                    self._ready_read_scope = scope
        else:
            _ensure_ready()
            # THE SCHEMA IS CREATED HERE, not left to `_ensure_ready()`: only
            # its embedding catch-up opens a connection that initializes, and
            # a catch-up skipped for this session (its marker spent) would
            # leave the read a store with no tables.
            with db_connection() as connection:
                ensure_initialized(connection)

    def _bucket_verdict(
        self, connection: Any, store: str, bucket: str
    ) -> BucketVerdict:
        """`decide_bucket`'s verdict for `bucket`, from this repository's gate
        roots, computed ONCE PER COMMAND.

        The evidence is counted on `connection` (`bucket_evidence`), and the
        session census runs only when no file row already shows another owner,
        so it runs at most once per bucket per command. The verdict is cached
        while a detection pass is open, keyed on the store, its change stamp
        (`_store_stat_key`, as the scope cache is), the identity root and the
        bucket, so a folder-name save and the reads around it share one
        answer while the store is unchanged; every in-process write clears it
        (`_invalidate_legacy_scope_cache`), and a write by another process
        during the command moves the stamp and re-decides.
        """
        from .database import bucket_evidence

        repo_root = self._project_identity_root
        # KEYED ON THE STORE'S STAMP, as the scope cache is: another process's
        # write during this command must re-decide the include/exclude
        # answer. The cost: a save that opens the store read-write between its
        # guard and its scope read can move the stamp with no row changed and
        # count the bucket once more.
        key = ("verdict", store, _store_stat_key(store), str(repo_root), bucket)
        in_pass = project_identity.DETECTION_ANSWERS.get() is not None
        cached = _LEGACY_SCOPE_CACHE.get(key) if in_pass else None
        # The gate the verdict was decided on, for the caller's placed-here
        # split; None when the verdict came from the cache.
        self._verdict_gate = None
        if cached is not None:
            self._verdict_here = (bucket, cached[1])
            return cached[0]
        memo = getattr(self, "_read_gate_roots", None)
        self._read_gate_roots = None
        if memo is not None and memo[0] == str(repo_root):
            roots, common = memo[1]
        else:
            roots, common = self._legacy_gate_roots(repo_root)
        self._verdict_gate = (roots, common)
        own = self._own_identity(common)
        evidence = bucket_evidence(
            connection, bucket, roots or None, root_common=common,
            recorded_dirs=_recorded_project_dirs,
            same_owner=(
                functools.partial(checkout_is_same_owner, own_id=own[0], own_url=own[1])
                if own else None
            ),
        )
        # The sessions the census counts `here` are kept with the verdict, so
        # a caller that needs them (the placed-only move) does not count again.
        here: set = set()
        sessions = (
            None
            if census_is_skipped(evidence)
            else _legacy_session_census(connection, bucket, roots, common, own, here_sessions=here)
        )
        # NO COMMON DIR means git names no repository for the identity root:
        # the count words the notices for a folder (`_unproven_cause`). A
        # repository git fails to answer for does not reach here: detection
        # declines at its `.git` marker, so there is no id and no candidate.
        # The count is in no stdout record (`_evidence_part` and
        # `_census_part` pick keys).
        evidence["no_repository"] = int(common is None)
        verdict = decide_bucket(evidence, sessions)
        self._verdict_here = (bucket, frozenset(here))
        if in_pass:
            # The key carries the store's stat, so each write leaves the old
            # verdict behind: drop it, as the scope keys are dropped.
            for stale in [
                old for old in _LEGACY_SCOPE_CACHE
                if old != key and old[:2] == key[:2] and old[3:] == key[3:]
            ]:
                _LEGACY_SCOPE_CACHE.pop(stale, None)
            _LEGACY_SCOPE_CACHE[key] = (verdict, frozenset(here))
        return verdict

    @_with_store_scope
    def case_variant_buckets(self) -> List[Dict[str, Any]]:
        """`[{"id", "memory_count"}]` for each populated canonical bucket
        whose id differs from this checkout's only by letter case, as the
        last read found them; [] when there is none. None is read and none
        has a rekey command."""
        found = getattr(self, "_case_variants", None) or {}
        return [{"id": bucket, "memory_count": found[bucket]} for bucket in sorted(found)]

    def _case_variant_ids(self, scope: str, named: Any, conn: Any = None) -> Dict[str, int]:
        """{bucket: memory count} for each populated canonical bucket that
        equals `scope` when case is ignored and is not `scope`, each named
        once per process (`_note_case_variant_id`). `named` holds the
        buckets another notice of this read already names. An absent store
        and one with no schema answer {}; a store fault with a remedy
        (`StoreFaultError`) is raised, and any other failure to read answers
        {}. A read creates nothing. The host's id range is scanned once per
        detection pass while the store's stamp holds (`_CASE_VARIANT_IDS`);
        outside a pass every call scans."""
        host = scope.split("/", 1)[0]
        store = str(self._db_path or resolve_db_path())
        stat_key = _store_stat_key(store)
        if conn is None and stat_key is None:
            return {}
        key = (store, stat_key, scope)
        in_pass = project_identity.DETECTION_ANSWERS.get() is not None
        matches = _CASE_VARIANT_IDS.get(key) if in_pass else None
        if matches is None:
            matches = {}
            try:
                with _legacy_probe_context(store, conn) as (connection, _reason):
                    if connection is None:
                        return {}
                    # ONE HOST'S IDS, a range the project index serves: the host
                    # is lower-cased in every id, so a case variant shares it.
                    for bucket, count in connection.execute(
                        "SELECT project_id, COUNT(*) FROM memories "
                        "WHERE project_id >= ? AND project_id < ? AND project_id != ? "
                        "GROUP BY project_id",
                        (host + "/", host + "0", scope),
                    ):
                        if is_canonical(bucket) and bucket.casefold() == scope.casefold():
                            matches[bucket] = count
            except StoreFaultError:
                raise
            except (sqlite3.Error, OSError):
                return {}
            if in_pass:
                _CASE_VARIANT_IDS[key] = matches
        found = {bucket: count for bucket, count in matches.items() if bucket not in named}
        for bucket in sorted(found):
            _note_case_variant_id(store, bucket, scope, found[bucket])
        return found

    @_with_store_scope
    def unplaced_origin_bucket(self) -> Optional[Dict[str, Any]]:
        """`{"id", "memory_count"}` for the bucket this checkout's own origin
        names while a pin gives the checkout another id and nothing places
        the bucket's rows here, as the last read judged it; else None. That
        bucket is not read and has no rekey command."""
        unplaced = getattr(self, "_unplaced_origin", None)
        if not unplaced or not unplaced[1]:
            return None
        return {"id": unplaced[0], "memory_count": unplaced[1]}

    @_with_store_scope
    def setting_hidden_folder_bucket(self) -> Optional[Dict[str, Any]]:
        """`{"id", "memory_count"}` for this folder's own folder-name bucket
        when the user-scope `project_id` setting gives the folder another
        folder-name id, as the last read found it (`_setting_hidden_bucket`);
        else None. That bucket is not read and has no rekey command."""
        hidden = getattr(self, "_setting_hidden_folder", None)
        if not hidden:
            return None
        return {"id": hidden[0], "memory_count": hidden[1]}

    def _setting_hidden_bucket(self, legacy: str, scope: str) -> Optional[Tuple[str, int]]:
        """`(bucket, memory count)` for `legacy`, this folder's own
        folder-name bucket, when it holds memories, else None; the caller
        asks only when the user-scope `project_id` setting gives the folder
        the different folder-name id `scope`. The bucket is not judged and
        never read (`_folder_name_gated`), so it is named once per process
        with its count and with no rekey command. An absent store answers
        None; a store that is present and cannot be read raises
        `StoreFaultError`; any other failure answers None."""
        store = str(self._db_path or resolve_db_path())
        if _store_stat_key(store) is None:
            return None
        try:
            census = _pass_bucket_census(store)
        except StoreFaultError:
            # A store that is present and unreadable is a fault, not "no bucket".
            raise
        except Exception:  # noqa: BLE001 — a disclosure never fails the read
            return None
        count = census.get(legacy, 0)
        if not count:
            return None
        key = (store, legacy, scope)
        if key not in _SETTING_HIDDEN_WARNED and not _LEGACY_NOTICES_QUIET.get():
            _SETTING_HIDDEN_WARNED.add(key)
            logger.warning(
                "this folder's own folder-name bucket %r holds %d memor%s, but "
                "the user-scope `project_id` setting gives this folder the id "
                "%r instead, so that bucket is NOT in this read scope. No rekey "
                "command is offered: a folder-name bucket is shared by every "
                "folder of that name, and a read under this setting does not "
                "judge which folder its rows belong to.",
                legacy,
                count,
                "y" if count == 1 else "ies",
                scope,
            )
        return legacy, count

    @_with_store_scope
    def identity_decline_report(self) -> Optional[Dict[str, Any]]:
        """Why this session's reads return nothing, for a caller's stdout:
        None when a project id resolved, else `{decline_reason, folder_bucket,
        memory_count}`: the structured decline (None when none was recorded),
        this checkout's folder-name bucket that no read sees (None when it is
        empty or no pin would bring it back) and its row count. Raises
        `StoreFaultError` for a store that is present and cannot be read."""
        if self._project_scope() is not None:
            return None
        bucket, census = self._declined_bucket_census()
        return {
            "decline_reason": copy.deepcopy(self._decline_reason),
            "folder_bucket": bucket,
            "memory_count": census.get(bucket, 0) if bucket else 0,
        }

    def _declined_folder_bucket(self) -> Optional[str]:
        """`_declined_bucket_census`'s bucket."""
        return self._declined_bucket_census()[0]

    def _declined_bucket_census(self) -> Tuple[Optional[str], Dict[str, int]]:
        """This checkout's folder-name bucket when its identity declined for a
        cause a pin remedies and the bucket holds memories, else None, with
        the store's bucket census it was read from. No read
        sees that bucket while no id resolves, so it is disclosed once per
        process with the pin that brings it back into judgment. A store that
        is present and cannot be read raises `StoreFaultError`; any other
        failure answers (None, {})."""
        legacy = self._legacy_project_basename
        override = (self._decline_reason or {}).get("override_path")
        if not legacy or override is None:
            return None, {}
        store = str(self._db_path or resolve_db_path())
        try:
            census = _pass_bucket_census(store)
        except StoreFaultError:
            # A store that is present and unreadable is a fault, not "no bucket".
            raise
        except Exception:  # noqa: BLE001 — a disclosure never fails the read
            return None, {}
        count = census.get(legacy, 0)
        if not count:
            return None, census
        key = (store, legacy)
        if key not in _DECLINED_BUCKET_WARNED and not _LEGACY_NOTICES_QUIET.get():
            _DECLINED_BUCKET_WARNED.add(key)
            logger.warning(
                "this checkout's folder-name bucket %r holds %d memor%s, which no "
                "read sees while no project id resolves. Writing the canonical id "
                "that names this repository to %r gives this checkout an id. Its "
                "reads then include that bucket when its file rows or the "
                "sessions recorded here place it in this repository. Otherwise "
                "they leave it out and say why: a bucket nothing places gets the "
                "`project-id rekey` command that moves it, one shared with "
                "another checkout gets the move of only the memories placed "
                "here when it has any, and one whose rows are all another checkout's gets no "
                "move.",
                legacy,
                count,
                "y" if count == 1 else "ies",
                str(override),
            )
        return legacy, census

    def _earlier_canonical_buckets(self, scope: str, conn: Any = None) -> Dict[str, Optional[str]]:
        """{bucket: rekey command} for each CANONICAL bucket other than
        `scope` that has a file row in this checkout linked by a memory saved
        after its clone (`bucket_evidence` with `dated_only`), and whose
        every existing absolute file row lies in this checkout (none foreign
        or outside). Such a bucket may be this repository's under an earlier
        id. It is not read; one notice per process names it with the command
        that moves it into `scope`. Two more buckets are named the same
        way: one sessions recorded at this checkout alone wrote
        (`_may_be_earlier_name`), and the one this checkout's own origin names
        while a pin gives it another id (named as the id the pin overrides,
        not as an earlier one), each unless
        an existing file row outside this checkout rules it out. Every other
        bucket stays silent. A store that
        cannot be read (`sqlite3.Error`, `OSError`, `StoreFaultError`) answers
        {}; any other exception propagates. The origin-named bucket nothing
        places here is kept for `unplaced_origin_bucket`."""
        found, self._unplaced_origin, self._earlier_no_command_cause = (
            self._earlier_canonical_scan(scope, conn)
        )
        return found

    def _earlier_canonical_scan(self, scope: str, conn: Any = None) -> tuple:
        """The scan behind `_earlier_canonical_buckets`: its answer,
        `(bucket, memory count)` for the origin-named bucket nothing places
        here (else None), and the causes of each bucket named with no command
        (`_EARLIER_NO_COMMAND_CAUSE`).

        COST, ACCEPTED: one indexed query finds the buckets with a file row
        under the identity root; each of those pays one existence check per
        file row, and a bucket with recorded sessions pays the session
        census. A detection pass holds the answer, so a CLI command pays it
        once; a save, and a read outside a pass, pay it on every call."""
        from .database import (
            _linked_after_description,
            bucket_evidence,
            count_project_memories,
        )

        store = str(self._db_path or resolve_db_path())
        root = self._project_identity_root
        stat_key = _store_stat_key(store)
        if root is None or stat_key is None:
            return {}, None, {}
        key = ("earlier", store, stat_key, str(root), scope)
        # HELD FOR ONE DETECTION PASS, as `_LEGACY_SCOPE_CACHE` is: the answer
        # depends on worktree listings, session records and `description`,
        # which the store stamp does not cover.
        in_pass = project_identity.DETECTION_ANSWERS.get() is not None
        if in_pass and key in _EARLIER_CANONICAL:
            return (
                _EARLIER_CANONICAL[key], _UNPLACED_ORIGIN.get(key),
                _EARLIER_NO_COMMAND_CAUSE.get(key, {}),
            )
        found: Dict[str, Optional[str]] = {}
        causes: Dict[str, Tuple[str, ...]] = {}
        # Per bucket: its memories, those linked to files in this checkout
        # outside its submodules, and its file rows inside one.
        counts: Dict[str, Tuple[int, int, int]] = {}
        # Per sessions-alone bucket: memories by sessions recorded here, by no
        # recorded session, and by sessions a cut prune ledger may have placed
        # elsewhere.
        by_sessions: Dict[str, Tuple[int, int, int]] = {}
        origin_named: Optional[Tuple[str, int]] = None
        # The id this checkout's own origin names while a pin overrides it.
        overridden: Optional[str] = None
        try:
            with _legacy_probe_context(store, conn) as (connection, _reason):
                if connection is not None:
                    # ONLY A BUCKET WITH A FILE ROW UNDER THE IDENTITY ROOT CAN
                    # BE PLACED, so the SQL keeps those alone and the gate roots
                    # (a `git worktree list`) are asked for only when one is
                    # canonical: a shared store whose other buckets live
                    # elsewhere adds no git call and no evidence walk.
                    prefixes = sorted({str(root), os.path.realpath(str(root))})
                    clauses, params = [], [scope]
                    for prefix in prefixes:
                        # A RANGE, which the (path, project_id) index serves:
                        # every path under the root sorts from `root/` up to
                        # the character after the separator.
                        base = prefix.rstrip(os.sep)
                        clauses.append("path = ? OR (path >= ? AND path < ?)")
                        params += [prefix, base + os.sep, base + chr(ord(os.sep) + 1)]
                    with_files = [
                        row[0] for row in connection.execute(
                            "SELECT DISTINCT project_id FROM files "
                            "WHERE project_id IS NOT NULL AND project_id != ? "
                            f"AND ({' OR '.join(clauses)})",
                            params,
                        ).fetchall()
                        if is_canonical(row[0])
                    ]
                    # A bucket with an EXISTING file outside the identity root
                    # is another live repository's (or spans one): it is ruled
                    # out here, before any git call. shortcut: a row in a
                    # linked worktree outside the root also rules it out, so
                    # such an earlier id stays silent rather than misnamed.
                    def has_file_outside(bucket: str) -> bool:
                        return any(
                            os.path.isabs(path) and os.path.lexists(path)
                            for (path,) in connection.execute(
                                "SELECT path FROM files WHERE project_id = ? "
                                f"AND NOT ({' OR '.join(clauses)})",
                                [bucket, *params[1:]],
                            )
                        )

                    # EVERY BUCKET A CHECK BELOW RULES OUT stays out of the
                    # session branch too, which would otherwise name it.
                    ruled_out = {bucket for bucket in with_files if has_file_outside(bucket)}
                    with_files = [bucket for bucket in with_files if bucket not in ruled_out]
                    # NO ROW HERE LINKED AFTER THE CLONE: it can never be
                    # named (`dated_only` below), so it is ruled out before
                    # git too. Without a recorded common dir the date is
                    # left to the evidence walk.
                    recorded_common = getattr(self, "_project_common_dir", None)
                    if recorded_common is not None:
                        with_files = [
                            bucket for bucket in with_files
                            if any(
                                _linked_after_description(
                                    connection, file_id, recorded_common,
                                    missing_counts=False, memory_bucket=bucket,
                                )
                                for (file_id,) in connection.execute(
                                    "SELECT id FROM files WHERE project_id = ? "
                                    f"AND ({' OR '.join(clauses)})",
                                    [bucket, *params[1:]],
                                )
                            )
                        ]
                    roots, common, own = None, None, None
                    if with_files:
                        roots, common = self._legacy_gate_roots(root)
                        # The legacy verdict in this same read reuses it.
                        self._read_gate_roots = (str(root), (roots, common))
                        own = self._own_identity(common)
                    for bucket in sorted(with_files):
                        in_submodules: List[Any] = []
                        evidence = bucket_evidence(
                            connection, bucket, roots or None, root_common=common,
                            recorded_dirs=_recorded_project_dirs,
                            same_owner=(
                                functools.partial(
                                    checkout_is_same_owner, own_id=own[0], own_url=own[1]
                                )
                                if own else None
                            ),
                            # ONLY A ROW LINKED AFTER THIS CLONE places an
                            # earlier id: a file that merely exists here (a
                            # README) is shared by unrelated repositories.
                            dated_only=True,
                            submodule_rows=in_submodules,
                        )
                        # A LIVE OTHER REPOSITORY that cross-links one file here
                        # also has rows in its own checkout (outside): those
                        # rule it out, so every existing row must lie here.
                        if evidence["foreign_rows"] or evidence["neutral_outside"]:
                            ruled_out.add(bucket)
                        if (
                            evidence["contained_rows"]
                            and not evidence["foreign_rows"]
                            and not evidence["neutral_outside"]
                        ):
                            # At least one memory: a dated row (`dated_only`)
                            # is dated by this bucket's own memories.
                            memories = count_project_memories(connection, bucket)
                            # ROWS IN ONE OF THIS CHECKOUT'S SUBMODULES may be the
                            # submodule's: they are left out of the count, and a
                            # whole-bucket rekey would move them too, so no
                            # command is offered for such a bucket. Nor while a
                            # session found nowhere and a cut prune ledger
                            # leave its other rows possibly another folder's.
                            gated = _legacy_session_census(
                                connection, bucket, roots or [], common, own,
                            )["past_ledger_tail"]
                            why = (
                                ("submodule",) if in_submodules else ()
                            ) + (("ledger_cut",) if gated else ())
                            found[bucket] = (
                                None if why
                                else runnable_rekey_command(bucket, scope, db_path=store)
                            )
                            if why:
                                causes[bucket] = why
                            # Submodule rows are dropped here, not bound into the
                            # SQL: a list past SQLite's variable limit would fail
                            # the whole scan.
                            submodule_ids = set(in_submodules)
                            linked = len({
                                memory_id for memory_id, file_id in connection.execute(
                                    "SELECT mf.memory_id, f.id FROM memory_files mf "
                                    "JOIN files f ON f.id = mf.file_id "
                                    "JOIN memories m ON m.id = mf.memory_id "
                                    "WHERE f.project_id = ? AND m.project_id = ? "
                                    f"AND ({' OR '.join(clauses)})",
                                    [bucket, bucket, *params[1:]],
                                )
                                if file_id not in submodule_ids
                            })
                            counts[bucket] = (memories, linked, len(in_submodules))
                    # AN EARLIER NAME WITH NO FILE ROW HERE (a rename or
                    # transfer whose memories link no file): a bucket on this
                    # id's host sharing its owner or repository name, written
                    # by sessions recorded at this checkout and by none
                    # recorded at another. A sibling repository's sessions are
                    # recorded at its own checkout, so it stays silent.
                    # Only a bucket with a recorded session can be named, so one
                    # with none asks git nothing.
                    # THE ID THIS CHECKOUT'S OWN ORIGIN NAMES, UNDER A PIN: rows
                    # saved before the pin sit there. It is judged by the same
                    # session evidence whatever its name.
                    if self._project_id_source == "override file":
                        if roots is None:
                            roots, common = self._legacy_gate_roots(root)
                            self._read_gate_roots = (str(root), (roots, common))
                            own = self._own_identity(common)
                        overridden = self._origin_id_under_pin(common)
                        if overridden == scope:
                            overridden = None
                        # A FILE-ROW BUCKET HELD ABOVE may be that origin's id,
                        # which is known only now.
                        if overridden in causes:
                            causes[overridden] += ("pinned_origin",)
                    named = [
                        bucket for (bucket,) in connection.execute(
                            "SELECT DISTINCT project_id FROM memories "
                            "WHERE project_id IS NOT NULL AND project_id != ? "
                            "AND session_id IS NOT NULL AND session_id != ''",
                            (scope,),
                        ).fetchall()
                        if bucket not in found
                        and bucket not in ruled_out
                        and (_may_be_earlier_name(bucket, scope) or bucket == overridden)
                        # A bucket with an existing file outside this
                        # checkout is another live repository's.
                        and not has_file_outside(bucket)
                    ]
                    if named and roots is None:
                        roots, common = self._legacy_gate_roots(root)
                        self._read_gate_roots = (str(root), (roots, common))
                        own = self._own_identity(common)
                    # A SESSION THAT ALSO WROTE INTO THIS ID is no evidence: a
                    # rename falls between sessions, while one session writing
                    # both is a save into another repository's id.
                    own_sessions = frozenset(
                        session for (session,) in connection.execute(
                            "SELECT DISTINCT session_id FROM memories WHERE project_id = ? "
                            "AND session_id IS NOT NULL AND session_id != ''",
                            (scope,),
                        ).fetchall()
                    ) if named else frozenset()
                    for bucket in sorted(named):
                        census = _legacy_session_census(
                            connection, bucket, roots, common, own,
                            exclude_sessions=own_sessions,
                        )
                        here = census["here"] + census["subfolder"]
                        memories = count_project_memories(connection, bucket)
                        if here and not census["elsewhere"] and memories:
                            # NO COMMAND FOR A BUCKET SESSIONS ALONE PLACE: a
                            # rename and a save into a live sibling leave the
                            # same session records, so moving it takes
                            # --from-another-repository. The id this checkout's
                            # own origin names is no sibling and keeps its command,
                            # unless a session found nowhere while a prune ledger
                            # is cut may have been recorded at another folder.
                            found[bucket] = (
                                runnable_rekey_command(bucket, scope, db_path=store)
                                if bucket == overridden and not census["past_ledger_tail"]
                                else None
                            )
                            ledger = ("ledger_cut",) if census["past_ledger_tail"] else ()
                            if bucket != overridden:
                                causes[bucket] = ("sessions_alone",) + ledger
                            elif ledger:
                                causes[bucket] = ledger + ("pinned_origin",)
                            counts[bucket] = (memories, 0, 0)
                            # A SESSION A CUT LEDGER MAY HAVE PLACED ELSEWHERE
                            # is counted apart from the unattributed ones, so
                            # the notice names each count's own cause.
                            by_sessions[bucket] = (
                                here, census["unattributed"], census["past_ledger_tail"],
                            )
                    # NOTHING PLACES THE ORIGIN-NAMED BUCKET HERE: another clone
                    # of the same origin may be using it, so it is disclosed
                    # with no command and stays behind the rekey flag.
                    if (
                        overridden is not None
                        and overridden not in found
                        and overridden not in ruled_out
                        and not has_file_outside(overridden)
                    ):
                        origin_named = (overridden, count_project_memories(connection, overridden))
        except (sqlite3.Error, OSError, StoreFaultError):
            return {}, None, {}
        # A QUIET RUN (a rekey --apply) is not cached: its notice was
        # suppressed, and a cached answer would keep a later read silent.
        if _LEGACY_NOTICES_QUIET.get():
            return found, origin_named, causes
        if in_pass:
            # One entry per store, root and scope: a newer store stamp replaces it.
            for stale in [k for k in _EARLIER_CANONICAL if k[1] == store and k[3:] == key[3:]]:
                del _EARLIER_CANONICAL[stale]
                _UNPLACED_ORIGIN.pop(stale, None)
                _EARLIER_NO_COMMAND_CAUSE.pop(stale, None)
            _EARLIER_CANONICAL[key] = found
            _EARLIER_NO_COMMAND_CAUSE[key] = causes
            if origin_named is not None:
                _UNPLACED_ORIGIN[key] = origin_named
        for bucket, command in found.items():
            memories, linked, in_submodules = counts.get(bucket, (0, 0, 0))
            sessions_here, unattributed, past_tail = by_sessions.get(bucket, (0, 0, 0))
            _note_earlier_canonical(
                store, bucket, scope, memories, linked, command, in_submodules,
                sessions_here, unattributed, pinned_over=bucket == overridden,
                past_ledger_tail=past_tail,
                causes=causes.get(bucket, ()) if command is None else (),
            )
        if origin_named is not None:
            _note_earlier_canonical(
                store, origin_named[0], scope, origin_named[1], 0, None, origin_named=True,
            )
        return found, origin_named, causes

    def _own_identity(self, common: Any) -> Optional[Tuple[str, Optional[str]]]:
        """(canonical id, origin url) for a canonical session, else None: what
        a sibling clone must carry to be the same owner
        (`checkout_is_same_owner`). The url is the first origin url of this
        repository's own config (`origin_url_in_config`, read from the
        common dir git reported), the url the id came from; a session whose
        id comes from its pin has none and matches siblings by pin alone.
        That makes the judgment one-way under a pin: a plain clone of the same
        remote counts the pinned checkout as its own by the pin, while the
        pinned session counts that clone as a rival, so the clone's evidence
        does not place a bucket here and the bucket is reported with its
        rekey command rather than read (fail closed)."""
        own_id = self._project_id
        if not own_id or not is_canonical(own_id) or common is None:
            return None
        # AN ID THE USER CHOSE (supplied, or the user-scope setting) did not
        # come from this repository's origin, so no clone is its owner by url.
        if self._project_id_source in ("supplied", "user setting"):
            return None
        if project_identity.read_override(Path(common)).value is not None:
            return own_id, None
        return own_id, origin_url_in_config(Path(common) / "config")

    @staticmethod
    def _origin_id_under_pin(common: Any) -> Optional[str]:
        """The id this repository's own origin names, by the rule that
        derives an id (`read_origin`); None with no common dir or no usable
        origin."""
        if common is None:
            return None
        return project_identity.normalize_remote_url(
            project_identity.read_origin(Path(common)).value
        )

    def _folder_name_gated(self) -> bool:
        """Whether this folder-name id's LEGACY CANDIDATE (a pre-change name
        that differs from it, as for a `--separate-git-dir` checkout) is
        judged and may be moved into it. Not for the sources the user chose and
        no repository controls: a supplied id, the user-scope `project_id`
        setting, and a HOME landing. A folder-name id's own bucket is never
        judged. Under the user setting the pre-change bucket is left out of
        every read and named once with its row count
        (`_setting_hidden_bucket`); the other two sources get no such notice.
        """
        return (
            self._project_id_source not in ("supplied", "user setting")
            and not getattr(self, "_project_home_landing", False)
        )

    def _legacy_gate_roots(self, repo_root: Any) -> tuple:
        """`(gate roots, gate common dir)` for the plausibility gate and the
        session census: the identity root plus its two-way-linked worktrees,
        deduplicated, and the common dir git reported for the identity root
        (None when git failed). An empty list when `repo_root` is None.
        Never raises."""
        gate_roots = []
        # The common dir GIT reported for the identity root. It anchors
        # the worktree listing and the gate's submodule exemption, and
        # its `description` dates the repository for session evidence;
        # None (git failed) only narrows the gate, never fails the read.
        gate_common = None
        if repo_root is not None:
            try:
                # THE COMMON DIR THE IDENTITY WAS READ FROM, when a
                # rung recorded one, so the listing and the exemption
                # describe the repository the id came from. Otherwise
                # the detection pass's answer for the same directory
                # is taken ONCE, by the first read; a later read asks
                # `main_repo_common_dir`, answered from an open pass
                # when it already asked about that directory, and by
                # git otherwise.
                passed = getattr(self, "_detection_common_dirs", None) or {}
                key = os.path.realpath(str(repo_root))
                gate_common = (
                    self._project_common_dir
                    if getattr(self, "_project_common_dir", None) is not None
                    else passed.pop(key) if key in passed
                    else main_repo_common_dir(str(repo_root))
                )
            except Exception:
                gate_common = None
            # ONLY TWO-WAY-LINKED worktrees widen the gate: a listed
            # entry is what the repository's own `.git` CLAIMS, and a
            # delivered `.git` can claim another project's checkout.
            # The detection pass's listing of the same common dir,
            # spelled as git was given it, is taken ONCE, by the first
            # read; a later read lists again, answered from an open
            # pass's git results when it already listed that common
            # dir, and by git otherwise.
            # A HELD LISTING IS USED ONLY WHILE IT STILL NAMES THE WORKTREES
            # THE ADMIN FOLDERS RECORD (`_held_listing_current`): a worktree
            # added, removed or moved since git listed them is listed again.
            try:
                listings = getattr(self, "_detection_listings", None) or {}
                held = listings.pop(str(gate_common), None) if gate_common is not None else None
                if held is not None and not _held_listing_current(str(gate_common), held):
                    held = None
                gate_roots.extend(
                    str(root)
                    for root in project_identity.verified_worktree_roots(
                        Path(repo_root), gate_common, held,
                    )
                )
            except Exception:
                # A listing failure must narrow the gate to the
                # identity root alone, never fail the read.
                # realpath, which never raises: a looped root is kept as
                # far as it resolves.
                gate_roots = [os.path.realpath(str(repo_root))]
            # THE FIRST READ ENDS WHAT THE CONSTRUCTION HELD: every later read
            # asks git, or the pass then open. Emptied, not rebound: only the
            # construction binds them.
            for held_answers in (
                getattr(self, "_detection_common_dirs", None),
                getattr(self, "_detection_listings", None),
            ):
                if held_answers:
                    held_answers.clear()
        return list(dict.fromkeys(gate_roots)), gate_common

    def _read_project_scopes(self, conn: Any = None) -> tuple:
        """The project ids a READ may bind: the canonical id plus its legacy bucket.

        Returns `()` when `_project_scope()` is None: an EMPTY scope, which
        every store, graph and search seam treats as no rows. It is never
        None, because None is the library's whole-store value and a read with
        no identity must not reach a query as an unscoped filter. A
        NON-canonical id (a supplied value, or a folder name) is a
        one-element scope, never judged: a folder-name id reads its own bucket
        as before this change, EXCEPT that a folder-name id whose
        pre-change name differs (a `--separate-git-dir` checkout): its legacy
        candidate is judged and disclosed exactly as a canonical id's is.

        For a canonical id, the PRE-change basename joins the scope ONLY when
        its bucket has rows and either the plausibility gate verifies it, or
        the gate finds it unverified and a recorded session from this
        repository wrote into it (`_legacy_session_census`). An excluded or
        unproven bucket is not read.
        The candidate is matched exact-case first and folded only as a
        fallback, and only when the identity root's filesystem PROVABLY
        folds case (`project_identity.filesystem_case_insensitive`): a
        folded-first lookup passes on a case-insensitive filesystem and
        misses on a case-sensitive one, and on a case-sensitive filesystem
        the two spellings are two different projects. The value returned is
        the STORED spelling, byte for byte — folding finds a candidate, it
        never produces one.

        READS NEVER WRITE. An absent store returns the canonical scope alone
        rather than being created, and when `conn` is not supplied the probe
        opens the store READ-ONLY, so a read never runs `init_schema`.

        WHAT DEGRADES AND WHAT RAISES. A store with no schema yet, or one that
        vanished between the presence check and the open, is DEGRADED, not
        fatal: the scope narrows to the canonical id, the state is disclosed
        in `_legacy_scope_state` (`degraded` is `no schema` or
        `store_unreadable`; a save records `check_failed` when this read
        raises), and the result is not cached. A store that is
        PRESENT but cannot be opened, or is not a readable SQLite database,
        RAISES `StoreFaultError` with the remedy named: reporting the
        canonical scope alone for it would hide every legacy row it holds.

        THE RESULT IS CACHED FOR THE OPEN DETECTION PASS ONLY
        (`_LEGACY_SCOPE_CACHE`): one command reads one answer, and the next
        command, or a read outside any pass, computes it afresh from the files
        it depends on.

        THE CACHE KEY STATS BOTH THE DATABASE AND ITS `-wal` SIBLING. The
        store runs in WAL mode, and another process's commit can land only in
        the `-wal` file, leaving the main file's `(mtime_ns, size)` unchanged
        — a pass would then keep serving a stale legacy membership after a
        rekey elsewhere during it, which is the silent-loss class this change
        exists to remove. `-shm` is deliberately EXCLUDED: it is
        shared-memory churn and would defeat the cache with spurious
        recomputes. When the `-wal` is absent, a read-only open is immutable
        and creates none, so the read itself cannot move the key (see
        `_store_stat_key`). An in-process write clears the cache as well, so a save
        that changes the bucket set is observed immediately.
        """
        # A READ VERB'S OWN SCOPE, ALREADY COMPUTED by `_ensure_ready_for_read`
        # a moment before: taken once, so the verb does not judge the buckets
        # twice. Only the vector catch-up ran between, which moves no row.
        ready = getattr(self, "_ready_read_scope", None)
        if ready is not None:
            self._ready_read_scope = None
            return ready
        # THE OUTERMOST CALL CLEARS the worktree list the earlier-id scan
        # shares with the legacy check, so no later write-path verdict reuses
        # this read's list.
        if not getattr(self, "_in_scope_read", False):
            self._in_scope_read = True
            try:
                return self._read_project_scopes(conn)
            finally:
                self._in_scope_read = False
                self._read_gate_roots = None
        # A READ ON ITS OWN CONNECTION IS REPEATED WITH LOCKING when the store
        # moved under its immutable open (`_stable_read_only`); a caller's
        # connection is read as it is.
        if conn is None and not _STABLE_READ_ACTIVE.get():
            return _stable_read_only(
                str(self._db_path or resolve_db_path()),
                lambda: self._read_project_scopes(),
            )
        self._legacy_scope_state = None
        # The canonical legacy candidate's verdict, read by the defaulted rekey.
        self._legacy_verdict = None
        self._earlier_canonical = {}
        self._unplaced_origin = None
        self._earlier_no_command_cause = {}
        self._setting_hidden_folder = None
        self._case_variants = {}
        self._read_gate_roots = None
        self._declined_legacy = None
        scope = self._project_scope()
        if scope is None:
            self._declined_legacy = self._declined_folder_bucket()
            return ()
        if is_canonical(scope):
            # AN EARLIER CANONICAL ID OF THIS REPOSITORY (an origin renamed,
            # transferred or respelled) is not read, but it is named once
            # with its rekey command (`_earlier_canonical_buckets`).
            self._earlier_canonical = self._earlier_canonical_buckets(scope, conn)
            # A BUCKET WHOSE ID DIFFERS ONLY BY LETTER CASE is not read either
            # and is named once, unless a notice above already names it.
            self._case_variants = self._case_variant_ids(
                scope,
                {*self._earlier_canonical, *(self._unplaced_origin or ())[:1]},
                conn,
            )
        else:
            # A FOLDER-NAME ID'S OWN BUCKET IS NOT JUDGED: it is read and saved
            # into as before this change, shared with any same-name folder.
            legacy = self._legacy_project_basename
            if not legacy or legacy == scope or not self._folder_name_gated():
                # UNDER THE USER SETTING the folder's own old bucket (its
                # pre-change name, when the setting names another id) is not
                # judged, so it is named once with its row count. The scope
                # is the setting's id alone either way.
                if legacy and legacy != scope and self._project_id_source == "user setting":
                    self._setting_hidden_folder = self._setting_hidden_bucket(legacy, scope)
                return (scope,)
            # A FOLDER-NAME ID WITH A DIFFERENT PRE-CHANGE NAME (a
            # `--separate-git-dir` checkout: the old resolver named it after
            # the external git dir's parent) has a legacy candidate like a
            # canonical id does. It falls through to the same candidate
            # match, verdict and disclosure, with this id as the target.
        legacy = self._legacy_project_basename
        store = str(self._db_path or resolve_db_path())
        if not legacy or legacy == scope:
            if self._legacy_suppressed is not None:
                # STRUCTURED SUPPRESSION DISCLOSURE: the operator sees that a
                # candidate existed, what it was, why it is not read and how
                # many rows it holds. Nothing is read from it.
                self._legacy_scope_state = _legacy_scope_record(
                    suppressed={
                        **self._legacy_suppressed,
                        "memory_count": _suppressed_bucket_rows(
                            store, self._legacy_suppressed_name
                        ),
                    },
                    suppressed_candidate=self._legacy_suppressed_name,
                )
            return (scope,)
        stat_key = _store_stat_key(store)
        if stat_key is None:
            # Absent store: nothing to reconcile and nothing to create.
            return (scope,)
        # THE IDENTITY ROOT IS THE THIRD INPUT TO THE DECISION, so it belongs
        # in the key: the plausibility verdict is computed against it, and two
        # same-named checkouts of one repository share store, scope and legacy
        # while gating against DIFFERENT roots. Omitting it serves one root's
        # include/exclude verdict for the other.
        cache_key = (store, stat_key, str(self._project_identity_root), scope, legacy)
        in_pass = project_identity.DETECTION_ANSWERS.get() is not None
        cached = _LEGACY_SCOPE_CACHE.get(cache_key) if in_pass else None
        if cached is not None:
            self._legacy_scope_state, self._legacy_verdict = cached[1], cached[2]
            return cached[0]

        from .database import (
            count_project_memories,
            project_bucket_counts,
        )

        # THE IDENTITY ROOT OF THE WINNING RUNG, not the process's cwd
        # repository. In a declared-repo session those differ, and gating on
        # the cwd would exclude the declared repo's OWN legacy bucket while
        # advising a rekey the operator does not need.
        repo_root = self._project_identity_root
        # BIND THE RESOLVED STORE EXPLICITLY. A pathless `db_connection()` only
        # inherits an enclosing scope; a direct call outside one (the CLI verb
        # is scoped, but a library caller is not) would read the DEFAULT store
        # while the stat above inspected the caller's. The two must be the
        # same file.
        with _legacy_probe_context(store, conn) as (connection, degraded_reason):
            if connection is None:
                # FAIL-SOFT, DISCLOSED. The store has no schema yet, or it
                # vanished before the read-only open, so the legacy bucket
                # cannot be judged. Narrow to the canonical scope and say so;
                # nothing was written and the degraded result is NOT cached,
                # so a store that appears is observed on the next read. A
                # present store that cannot be opened never reaches here:
                # the probe raises StoreFaultError.
                logger.warning(
                    "the legacy project bucket could not be checked: the store "
                    "at %r has no schema yet or was not there to open (%s). "
                    "Reads are limited to the canonical project id %r until "
                    "the store holds memories.",
                    store,
                    degraded_reason,
                    scope,
                )
                self._legacy_scope_state = _legacy_scope_record(
                    degraded=(
                        "no schema"
                        if degraded_reason == "no schema"
                        else "store_unreadable"
                    ),
                )
                return (scope,)
            # THE READ SCOPE'S OWN BUCKET IS NEVER ITS OWN CANDIDATE OR CASE
            # VARIANT. A folder-name id whose pre-change name differs from it
            # only by letter case would otherwise match itself: its own
            # bucket reported as hidden, offered a move onto itself, and its
            # own row's update refused.
            # The filter is applied where the buckets are matched (`others`,
            # the case-variant list below); `buckets` keeps every count.
            buckets = project_bucket_counts(connection)
            others = {bucket: buckets[bucket] for bucket in buckets if bucket != scope}
            # The canonical count is what lets a SAVE disclose that it landed
            # in a bucket with no prior rows. The pass's cache makes a second
            # READ in one command cheap, but every save/update/delete clears
            # `_LEGACY_SCOPE_CACHE`, so both COUNTs and the `git worktree list`
            # below re-run after each write — that is the accepted cost, not a
            # once-per-command constant.
            canonical_count = count_project_memories(connection, scope)
            # THE FOLD IS GATED ON THE FILESYSTEM, NOT ON `verified`: see
            # `_match_legacy_candidate`. The predicate is called as a module
            # attribute so a test can substitute it.
            allow_fold = project_identity.filesystem_case_insensitive(repo_root)
            candidate, ambiguous = _match_legacy_candidate(
                legacy, others, allow_fold=allow_fold
            )
            # THE FOLD SUPPRESSION IS SILENT LOSS UNLESS DISCLOSED. On a
            # case-sensitive filesystem a bucket that differs from the legacy
            # basename only by case is never read — and it may be the
            # operator's own pre-upgrade bucket, filed on a machine whose
            # filesystem folded case. Report it as PRESENT BUT NOT INCLUDED
            # with the literal rekey command, while never reading it. It is
            # NOT the `excluded` state: the plausibility gate never judged it.
            case_variants = (
                sorted(
                    bucket
                    for bucket in buckets
                    if bucket.casefold() == legacy.casefold() and bucket != scope
                )
                if candidate is None and not allow_fold
                else []
            )
            # MEASURED WHENEVER A CANDIDATE EXISTS, not only when the canonical
            # bucket is empty: a few canonical rows hiding a large legacy
            # bucket is exactly the case the file count is judged by. `None`
            # still means "no candidate", never zero.
            file_paths = (
                count_project_file_paths(connection, candidate)
                if candidate is not None
                else None
            )
            if candidate is None:
                result = (scope,)
                # A CASE VARIANT IS MOVE-GATED as a legacy bucket is: a memory
                # from a session found in no record while a ledger is cut may
                # be another folder's. Only that count is read, and it needs no
                # gate roots (a session found anywhere is not counted in it).
                variants_gated = frozenset(
                    bucket for bucket in case_variants
                    if _legacy_session_census(connection, bucket, [], None)["past_ledger_tail"]
                )
                state = _legacy_scope_record(
                    ambiguous=ambiguous,
                    canonical_count=canonical_count,
                    case_variant=case_variants,
                    # A gated variant's entry is None: no whole-bucket command.
                    case_variant_rekey=[
                        None if bucket in variants_gated
                        else runnable_rekey_command(bucket, scope, db_path=store)
                        for bucket in case_variants
                    ],
                )
                if case_variants:
                    _warn_case_variant(store, legacy, case_variants, scope, variants_gated)
            else:
                # A SET OF ROOTS, NOT ONE, AND ROOTED AT THE IDENTITY ROOT.
                # A linked worktree's identity root is the MAIN checkout (by
                # design), while a row saved from the worktree records the
                # WORKTREE's absolute path, so gating on the main checkout
                # alone excludes the operator's own pre-upgrade bucket.
                # `git worktree list` run AT `repo_root` returns that
                # repository's main checkout plus each of its worktrees —
                # exactly the set the gate needs.
                #
                # NOT `backlog.checkout_roots()`, DELIBERATELY: that helper
                # resolves against the PROCESS, so in a declared-repo session
                # it appends the cwd repository's checkouts to the declared
                # one's gate, and it refuses with a write-oriented error that
                # must never escape a read.
                verdict = self._bucket_verdict(connection, store, candidate)
                self._legacy_verdict = verdict
                # A BUCKET HOLDING ANOTHER CHECKOUT'S ROWS (excluded, or shared)
                # gets no whole-bucket move; its remedy is the move of only the
                # memories placed here, when there is one.
                foreign_held = verdict.state == "excluded" or (
                    verdict.state == "unproven" and verdict.reason in SHARED_BUCKET_REASONS
                )
                # A GATED BUCKET (rows a cut ledger may have placed elsewhere)
                # is offered the same placed-only move, read or not.
                whole_move_held = foreign_held or verdict.moves_gated
                placed_command = None
                if whole_move_held:
                    from .database import placed_memory_split

                    gate_roots, gate_common = (
                        self._verdict_gate or self._legacy_gate_roots(repo_root)
                    )
                    # Sessions place memories only where the census ran: a
                    # bucket whose file rows decide it foreign skips it. The
                    # census the verdict ran gives them (`_bucket_verdict`).
                    placed = placed_memory_split(
                        connection, candidate, gate_roots, gate_common,
                        self._verdict_here[1] if verdict.sessions_counted else frozenset(),
                    )["placed"]
                    placed_command = (
                        runnable_rekey_command(candidate, scope, db_path=store, only_placed=True)
                        if placed
                        else None
                    )
                included = verdict.read
                state_name = verdict.state
                memory_count = buckets.get(candidate, 0)
                sessions = _census_part(verdict)
                state = _legacy_scope_record(
                    candidate=candidate,
                    memory_count=memory_count,
                    # DISTINCT PATHS, not rows: one path can carry a row in
                    # each bucket of a union.
                    file_paths=file_paths,
                    # A bucket holding another checkout's rows gets no
                    # whole-bucket command on any surface: its command is the
                    # placed-only move, or None when no memory is placed here.
                    rekey=(
                        placed_command
                        if whole_move_held
                        else runnable_rekey_command(candidate, scope, db_path=store)
                    ),
                    included=included,
                    verified=state_name == "verified",
                    included_unverified=state_name == "included_unverified",
                    # LOAD-BEARING: the exclusion disclosure fires on this
                    # field. Without it a populated legacy bucket can be
                    # dropped with no notice at all.
                    excluded=state_name == "excluded",
                    unproven=state_name == "unproven",
                    session_evidence=(
                        bool(sessions["here"]) if sessions is not None else None
                    ),
                    sessions=sessions,
                    unproven_reason=verdict.reason,
                    ambiguous=ambiguous,
                    canonical_count=canonical_count,
                    detail=_evidence_part(verdict),
                )
                if state_name == "excluded":
                    _warn_legacy_excluded(
                        store, candidate, memory_count, file_paths or 0,
                        _unproven_cause(verdict.reason, verdict.counts, candidate),
                        target=scope, placed_command=placed_command,
                    )
                elif state_name == "unproven":
                    _warn_legacy_unproven(
                        store, candidate, scope, memory_count, file_paths or 0,
                        _unproven_cause(verdict.reason, verdict.counts, candidate),
                        shared=verdict.reason in SHARED_BUCKET_REASONS,
                        placed_command=placed_command,
                        unattributed=verdict.counts.get("unattributed", 0)
                        if verdict.sessions_counted else 0,
                        repository=not verdict.counts.get("no_repository"),
                        gated=verdict.counts["past_ledger_tail"] if verdict.moves_gated else 0,
                    )
                elif verdict.read and verdict.moves_gated:
                    _warn_legacy_gated_read(
                        store, candidate, scope, verdict.counts, placed_command,
                    )
                elif state_name == "included_unverified" and verdict.counts["unattributed"]:
                    _warn_legacy_unattributed(store, candidate, scope, verdict.counts)
                elif state_name == "verified" and verdict.counts["unattributed"]:
                    _note_verified_unattributed(store, candidate, verdict.counts)
                result = (scope, candidate) if included else (scope,)
        self._legacy_scope_state = state
        # PRUNE superseded stamps for this same store, identity root, scope and
        # legacy name (every key part but the stat): the
        # key carries the store's stat, so every write leaves the old entry
        # behind and the dict would grow with each write in the pass.
        # A QUIET READ (a rekey preview) is not cached: its notices were
        # suppressed, and a cached answer would keep a later read silent.
        if in_pass and not _LEGACY_NOTICES_QUIET.get():
            for stale in [
                key for key in _LEGACY_SCOPE_CACHE
                if key != cache_key and key[:1] == (store,) and key[2:] == cache_key[2:]
            ]:
                _LEGACY_SCOPE_CACHE.pop(stale, None)
            _LEGACY_SCOPE_CACHE[cache_key] = (result, state, self._legacy_verdict)
        return result

    def _detected_identity_is_canonical(self) -> bool:
        """Whether this instance DETECTED a canonical id (not a supplied one)."""
        return (
            self._project_id_source != "supplied"
            and self._project_id is not None
            and is_canonical(self._project_id)
        )

    def _identity_declined(self) -> bool:
        """Whether this instance's DETECTION declined at a LIVE repository
        (no id was supplied): the `_is_live_decline` rule. A gone declared
        directory (`declaration_unresolved`) and the final unnamed
        `unresolved` (a deleted or nameless cwd) name no repository."""
        reason = (getattr(self, "_decline_reason", None) or {}).get("reason")
        return (
            self._project_id_source != "supplied"
            and self._project_id is None
            and reason not in (None, "declaration_unresolved")
        )

    def _guards_folder_name_buckets(self) -> bool:
        """Whether this session may not write into a folder-name bucket: it
        detected a canonical id, or its detection declined. A declined
        checkout becomes a repository session once its origin is fixed, so a
        row it files now would be that session's evidence later."""
        return self._detected_identity_is_canonical() or self._identity_declined()

    def _refuse_legacy_write(self, what: str, target: Any = None) -> None:
        """Refuse a canonical (or declined) session's write into a
        non-canonical bucket. `target` is the refused id, read only for its
        shape and never printed: one holding a `/` is a canonical-shaped id
        the grammar refuses (`GitLab.com/o/r`: only a github.com host is
        lower-cased for the caller), not a folder name, and the text says so.

        AFTER THE UPGRADE ONLY A BASENAME-IDENTITY SESSION WRITES A BASENAME
        BUCKET. A canonical session that filed (or relabelled) a row there
        could create the session evidence that admits that bucket to its own
        reads, so a delivered checkout sharing a folder name could read
        another project's memories. A refusal of caller input
        (`LegacyBucketWriteRefusedError`, exit 1).

        THE GUARD COVERS A DETECTED IDENTITY ONLY
        (`_guards_folder_name_buckets`). A library caller that passes its own
        `project_id` to the constructor names its own destination and is
        trusted: it is outside this guard and can write a folder-name bucket
        from a canonical checkout. The CLI and the hooks pass no id.
        """
        if isinstance(target, str) and "/" in target:
            # The case hint only where the host holds an upper-case letter.
            host_part = target.split("/", 1)[0]
            case_hint = (
                " (a host is written in lower case; only a github.com host is "
                "lower-cased for you)"
                if any("A" <= char <= "Z" for char in host_part)
                else ""
            )
            raise LegacyBucketWriteRefusedError(
                f"{what}: it holds a '/' but is not a canonical host/owner/repo "
                f"id{case_hint}, and a repository session writes only "
                "canonical ids. Nothing was written. Write the id as "
                "`project-id show` reports it for that repository."
            )
        if self._identity_declined():
            raise LegacyBucketWriteRefusedError(
                f"{what}: this session is in a repository whose identity "
                f"declined ({self._decline_reason['reason']}), and a repository "
                "checkout, resolved or not, does not write into a folder-name "
                "bucket. Nothing was written. Fix the identity (`project-id "
                "show` names the remedy), or save with a canonical "
                "host/owner/repo project_id."
            )
        raise LegacyBucketWriteRefusedError(
            f"{what}: this session's project id is {self._project_id!r} (a "
            "repository identity), and a repository session does not write "
            "into a folder-name bucket. Nothing was written. To move rows, "
            "preview the move with `project-id rekey --from=FOLDER_NAME "
            "--to=host/owner/repo` and add --apply, with the user's approval, "
            "to perform it; "
            "to write a folder-name bucket, save from a folder whose project "
            "id is that name (`project-id show` reports it)."
        )

    def _project_id_for_write(self) -> Optional[str]:
        """The project id a WRITE may bind; ValueError for an unusable one.

        This is the write ingress's remedy channel: a detected value that no
        utf-8 TEXT column can hold refuses HERE, naming the detection source
        and the directory to fix, rather than dying later as an unhandled
        UnicodeEncodeError. A SUPPLIED value was validated already.
        """
        if self._detected_project_id_is_unusable():
            raise ValueError(
                "the project id detected from "
                f"{self._project_id_source!r} ({self._project_id!r}) is not a "
                "non-empty string free of control characters and lone "
                "surrogates; refusing to write it. Supply project_id "
                "explicitly, or fix the project directory name or session "
                "record it was derived from. Nothing was written."
            )
        return self._project_id

    def _session_id_for_envelope(self) -> Optional[str]:
        """The session id a status ENVELOPE reports; the FINAL value.

        One contract with `_project_id_for_envelope()`: FOLD ONLY. A value
        `_unusable_identifier` rejects (a control character or a lone
        surrogate) becomes None, because no row can carry it. Everything
        else is returned RAW: this is a structured payload value the caller
        may feed back as an identifier, and escaping it here made the
        reported id name no rows. Display escaping belongs to messages,
        warnings and log lines, not to payloads.
        """
        if self._session_id is None or _unusable_identifier(self._session_id):
            return None
        return self._session_id

    def _project_id_for_envelope(self) -> Optional[str]:
        """The project id a status or sync ENVELOPE reports.

        Fold only: `_project_scope()` yields None for an unusable detected
        value or for no identity at all. The surviving value is returned
        RAW — it is a structured payload the caller may feed back as a
        scope, and the CLI's sync envelope uses this same helper so status
        and sync always agree. Display escaping stays in messages, warnings
        and log lines.
        """
        return self._project_scope()

    @property
    def session_id(self) -> Optional[str]:
        """Get the current session ID.

        A DETECTED value is exposed AS FOUND and may be unusable (a control
        character, a lone surrogate); a SUPPLIED constructor value was
        validated and is always usable. This asymmetry is deliberate: reads
        construct a PACTMemory without binding the session id, so the
        constructor must not refuse a value those commands never use. Every
        path that WOULD bind the value guards first — save() refuses to write
        an unusable adopted id, update() refuses an unusable payload id, and
        list(session_only=True) returns no records instead of binding it.
        """
        return self._session_id

    @property
    def last_embedding_status(self) -> Optional[str]:
        """Reason code from the most recent save() or update().

        None means there was nothing to report. A string is a reason code the
        caller may surface: `degraded:<search_mode>:<cause>` or `fault`.
        """
        return self._last_embedding_status

    @property
    def last_cascade_skipped(self) -> int:
        """File links the most recent update() quarantined.

        A quarantined link is one whose recorded path could not be
        re-tracked (a NUL byte, refused by `track_file`), so the link was
        left on its old project instead of aborting the re-key. Zero is the
        normal answer. Reported here because the library's update() returns
        no structured result; the CLI's `update` envelope carries this count
        as `last_cascade_skipped`. The count is the structured half, the
        warning in `_cascade_rekey` is the human half.
        """
        return self._last_cascade_skipped

    @property
    def last_project_scope(self) -> Optional[Dict[str, Any]]:
        """How the most recent save resolved its project, and from where.

        Keys, all seven emitted on every completed filing:
        - `project_id` — what the record was filed under;
        - `source` — which of supplied / override file / CLAUDE_PROJECT_DIR /
          session record / worktree identity record / origin remote / git root /
          remote helper / unusable origin / loopback origin / user setting / cwd
          decided it;
        - `id_shape` — `canonical`, `basename`, or `caller` when the payload
          supplied the id;
        - `cwd_repo` — the CANONICAL PROJECT ID of the process's working
          directory repository, or None when none resolved (NOT the repo
          root path: the root is `repo_root` on the `project-id show`
          envelope). It has two consumers, and neither needs a folder name:
          the `location_divergence` comparison below, and the CLI envelope,
          which prints it;
        - `override_ignored` — `{path, reason}` when the identity read found
          `<git-common-dir>/pact-project-id` unusable, else None (a rung that
          declines before that read, or a home-directory root, reads none);
          `path`
          is None when the checkout's `.git` is a redirect or points at an
          outside git dir that is no linked worktree's or submodule's admin
          dir;
        - `legacy_scope` — the legacy candidate, its admission state and the
          canonical bucket's prior count (the same state `project-id show`
          reports);
        - `location_divergence` — True when `cwd_repo` and `project_id` name
          different projects.
        `unresolved` never appears in `source`: it cannot reach a completed
        filing, because save() refuses an unresolved instance identity unless
        the payload itself names the project (which then discloses as
        `supplied`).

        `location_divergence` IS NOT A MISFILE FLAG. It compares where the
        PROCESS was against what the record was filed under. It cannot see
        what the record is ABOUT, so False does not mean correctly filed.

        PRESENCE IS SINGLE-VALUED: this is assigned only after the store write
        is read back and verified, so a populated dict always describes a
        record that was actually filed.

        NONE MEANS THIS PROCESS DID NOT CONFIRM A FILING: no save has run on
        this instance, OR a save ran and exited before its write was verified —
        a refusal, a store failure, or a failed read-back.

        NONE DOES NOT MEAN NOTHING WAS WRITTEN. The read-back can fail after
        `create_memory` has already returned an id, and a failure downstream of
        the write (the embedding step can hang) leaves a complete row in the
        store behind a call that never returned. So a record may exist while
        this field is None. Absence licenses "not confirmed filed" and nothing
        stronger: do not read it as a filing, do not read it as the absence of
        one, and do not read it as approval. No state of this field ever means
        "the scope was fine".

        An in-line caller never meets the ambiguity, because control flow
        settles it: a normal return from save() implies a populated dict.
        It is the reader holding neither a return value nor an exception —
        reading across calls, from another instance, or in a `finally` — for
        whom absence is two-valued.

        NOT PERSISTED. This lives on the instance and in the save envelope; it
        is not a column and no store holds it, so it is gone when the process
        exits. It makes a save's project resolution visible AT THE TIME and
        afterwards only in whatever output the caller kept. Do not build an
        after-the-fact audit on it.

        RAW HERE, AND RAW IN THE CLI's SAVE ENVELOPE: `cmd_save` puts this
        record in `result["project_scope"]` as it is, so both consumers get
        values they can compare. Display escaping belongs to messages only.
        """
        return self._last_project_scope

    @property
    def db_path(self) -> Path:
        """The resolved store path — RAW, for programmatic callers.

        The status ENVELOPE reports a display-escaped form; this property is
        the value a caller may open, compare or bind. The store scope is
        bound to THIS instance's path for the lookup, exactly as the
        `_with_store_scope` methods do, so a caller-store instance reports
        its own file rather than the default one.
        """
        with store_scope(self._db_path):
            return resolve_db_path()

    @property
    def last_sync_status(self) -> Optional[str]:
        """Outcome of the most recent save(), sync() or search() CLAUDE.md write.

        One of `SyncResult`'s reasons: `wrote`, `refused`, `suppressed`,
        `unresolved`, `missing`, `failed`, `no_window` or `uncertain`, plus
        `empty` on the sync() path (this project has no records; the file was
        not touched), `kept` on the sync() path (this project has no records
        and the section holds an entry the sync may not clear; the file was
        not touched) and `root_unknown` when a retrieved-context sync could
        not identify the project's memory root.
        None means no such write has run yet on this instance, or the most
        recent search did not sync (no results, or `sync_to_claude=False`).

        THIS LIST IS THE REACHABLE SET AND NOT THE FULL ENUM. `empty` and
        `kept` never arrive from a save, and `suppressed` never arrives from
        a sync. A
        reader who takes this list for the enum will look for a case that
        cannot arrive on the path they are reading.

        READ THIS BESIDE `last_embedding_status`, BECAUSE THE TWO DIFFER IN
        MORE THAN POLARITY. That one is PARTIAL: it reports a PROBLEM, and it
        is None when the embedding succeeded. This one is TOTAL: it names the
        outcome in every case, `wrote` included.

        So an ABSENT `sync_status` NEVER MEANS SUCCESS. It means neither a
        save nor a sync has run. Reading absence as success is the exact
        inference this channel exists to make impossible -- a refused sync and
        a suppressed one used to be one indistinguishable silence, and treating
        silence as a good outcome is how that silence stayed invisible.
        """
        return self._last_sync_status

    def track_file(self, path: str) -> None:
        """
        Track a file modified in this session.

        Called by file tracking hooks to accumulate files
        that will be linked to saved memories.

        Args:
            path: File path that was modified.
        """
        if path not in self._session_files:
            self._session_files.append(path)
            logger.debug(f"Tracking file: {path}")

    def get_tracked_files(self) -> List[str]:
        """Get list of files tracked in this session."""
        return self._session_files.copy()

    def clear_tracked_files(self) -> None:
        """Clear the list of tracked files."""
        self._session_files.clear()

    def _refresh_cwd_cache(self) -> None:
        """Drop the cached cwd root and identity if the directory moved.

        One `getcwd` per call and no git call: the cached answers are reused
        only while the working directory is the one they were derived for.
        """
        current = cwd_or_none()
        if current != self._cwd_cache_dir:
            self._cwd_cache_dir = current
            self._cwd_repo_root = False
            self._cwd_repo_id = False

    def _current_repo_identity(self) -> Optional[str]:
        """The identity of the repository this PROCESS is in, override included.

        Cached on the instance beside `_cwd_repo_root`. The override is part
        of the comparison ON PURPOSE: a repository pinned by
        `<git-common-dir>/pact-project-id` binds that value, so comparing
        against the remote-derived id would fire the divergence warning on
        every in-repo save — exactly the noise the fix exists to stop.

        `common_dir is None` means the cwd is not an established repository;
        the folder name is then the honest answer, and a divergence warning
        from a non-repository location is not a divergence at all.
        """
        self._refresh_cwd_cache()
        if self._cwd_repo_id is not False:
            return self._cwd_repo_id
        if self._cwd_repo_root is False:
            self._cwd_repo_root = main_repo_root()
        root = self._cwd_repo_root
        if root is None:
            self._cwd_repo_id = None
            return None
        if self._project_identity_root is not None and root == self._project_identity_root:
            # The resolver already derived this root's identity; asking git
            # again would answer the same question twice.
            self._cwd_repo_id = self._project_id
            return self._cwd_repo_id
        # ASK FROM THE SAME START `main_repo_root` WAS ASKED FROM (the process
        # cwd), never from the root: the root is git's work-tree top level,
        # and a `core.worktree` that places it inside ANOTHER repository makes
        # git, asked there, answer with that repository's common dir. The
        # cached root is dropped when the cwd moves (`_refresh_cwd_cache`), so
        # both answers describe one start. A start that is not a repository
        # answers None, which is the designed basename arm.
        common_dir = main_repo_common_dir()
        asked = cwd_or_none()
        # A CHECKOUT THAT IS HOME LANDS, as on every resolver rung
        # (`_identity_at_root`): the resolver binds HOME's folder name and never
        # a dotfiles repository's id, so the comparison uses the same name.
        toplevel = _git_dir_and_toplevel(str(asked))[1] if asked is not None else None
        landing = _home_checkout(root, asked, toplevel)
        if landing is not None:
            self._cwd_repo_id = landing.name
            return self._cwd_repo_id
        identity = detect_id_for_root(root, common_dir, asked_root=asked)
        # NO FOLDER PSEUDO-ID ON A DECLINE. `identity.project_id or root.name`
        # invented an id the resolver had just refused, and the warning then
        # advised a save that would itself be refused. None means "unknown
        # here"; the divergence warning skips on it.
        self._cwd_repo_id = identity.project_id
        return self._cwd_repo_id

    def _location_divergence_warning(self, project_id: Optional[str]) -> Optional[str]:
        """Warning text when the filed project disagrees with the repo we sit in.

        THE ASYMMETRY THIS CLOSES. _detect_project_id warns loudly when
        resolution lands on HOME, because that is a known mis-scope vector, and
        says NOTHING when a perfectly valid project key is stamped on a record
        about somewhere else. Only the silent case has actually occurred.

        WHY HERE AND NOT IN _detect_project_id, which is where the HOME warning
        lives: detection runs ONLY when the payload omits project_id
        (`project_id or self._detect_project_id()`), so a supplied project_id
        never reaches it. Checking at the point of FILING covers both routes —
        supplied and detected — with one comparison.

        WHAT IT COMPARES, AND WHAT IT THEREFORE CANNOT SEE. It compares the
        filed project against the main repo root of the process's working
        directory. That is the process LOCATION, which is a PROXY for the
        record's subject and not the subject itself. It catches a save issued
        from inside a different repository. It CANNOT catch a record about
        another project written from the correct directory — there every
        strategy agrees and every one of them is right about the location and
        silent about the subject. Do not read a silent save as evidence the
        record is correctly filed.

        Silent when the working directory is not in a repository at all: an
        absent lower answer is no evidence of disagreement, and treating
        absence as divergence is what would make this fire on ordinary saves
        from a temp directory and get it ignored within a day.
        """
        if not project_id:
            return None
        self._refresh_cwd_cache()
        if self._cwd_repo_root is False:
            # The process's directory at filing time: inside a command's
            # detection pass it is answered from the pass when the pass already
            # asked about that same resolved directory, and asked afresh
            # otherwise, because the pass's answers are keyed by path and one
            # directory's answer cannot serve another.
            self._cwd_repo_root = main_repo_root()
        root = self._cwd_repo_root
        if root is None:
            return None
        # COMPARE IDS, NOT FOLDER NAMES. The filed project is now a canonical
        # id; comparing it with `root.name` would differ on every in-repo save
        # and fire this warning until readers learned to ignore it. The
        # canonical id of the working directory is the same derivation the
        # resolver used — INCLUDING a repository override, which is why the
        # helper resolves one rather than reading only the remote.
        cwd_id = self._current_repo_identity()
        if cwd_id is None or cwd_id == project_id:
            return None
        return (
            f"location divergence: this memory is being filed under "
            f"{project_id!r}, but the working directory is inside repository "
            f"{cwd_id!r} ({str(root)!r}). If the record is about {cwd_id!r}, "
            f"pass project_id explicitly or save from that project. "
            f"THIS IS NOT A MISFILE DETECTOR: it compares the process LOCATION "
            f"against the filed project, so it cannot see what the record is "
            f"ABOUT. A record concerning another project, written from the "
            f"correct directory, produces no warning and is still misfiled."
        )

    def _unresolved_identity_message(
        self,
        refused: str = (
            "the write was refused rather than filed under an unknown "
            "project. Nothing was written."
        ),
    ) -> str:
        """Explain a refusal caused by NO project identity resolving.

        `refused` says what was refused; every refusal (a write, a memory-id
        prefix) then prints the same cause, detail, remedy and pointer.

        THE CAUSE IS THE RESOLVER'S OWN DECISION, carried from this instance's
        detection pass (`_decline_reason`, `_override_ignored`), never
        re-derived from the process's location: a re-derivation reads the
        cwd's repository, which in a declared session is not the one that
        declined, and invents a cause the resolver did not reach.

        The declarations are still listed from BOTH sources, without
        short-circuiting, so a session record that also failed is named. The
        wording reports what was observed; it never claims the two sources
        disagree, which is a different refusal with a different remedy.
        """
        env_dir = os.environ.get("CLAUDE_PROJECT_DIR") or ""
        record_dir = get_project_dir_from_session_record() or ""
        declarations = []
        if env_dir:
            declarations.append(f"declared via CLAUDE_PROJECT_DIR: {env_dir!r}")
        if record_dir:
            declarations.append(f"declared via the session record: {record_dir!r}")
        reason = self._decline_reason or {}
        ignored = self._override_ignored or {}
        parts = []
        if reason.get("reason"):
            cause = _decline_cause(
                reason["reason"], getattr(self, "_decline_detail", None)
            ) or reason["reason"]
            parts.append(f"The {reason.get('source') or 'resolver'} rung declined: {cause}.")
        if declarations:
            parts.append("Declarations present: " + "; ".join(declarations) + ".")
        elif not reason.get("reason"):
            parts.append(
                "No project directory was declared (CLAUDE_PROJECT_DIR is unset "
                "and the session record names none), and no repository answered."
            )
        if ignored.get("path"):
            parts.append(
                f"An override file at {str(ignored['path'])!r} was present but "
                f"unusable ({ignored.get('reason')})."
            )
        elif ignored.get("reason"):
            parts.append(
                "An override file in the git directory this checkout's `.git` "
                f"points at was present but unusable ({ignored['reason']})."
            )
        remedy = self._unresolved_identity_remedy()
        return (
            f"no project identity could be resolved, so {refused} "
            + " ".join(parts)
            + (f" {remedy}" if remedy else "")
            + " Run the `project-id show` verb to inspect the detected identity."
        )

    def _unresolved_identity_remedy(self) -> Optional[str]:
        """The remedy every unresolved-identity refusal prints.

        A decline's remedy is its cause's, the same one the warning prints
        (`_decline_remedy`). Only a refusal no rung declined (nothing was
        declared or answered) has a remedy of its own here.
        """
        reason = self._decline_reason or {}
        ignored = self._override_ignored or {}
        if reason.get("reason"):
            return _decline_remedy(reason, getattr(self, "_decline_detail", None))
        if ignored.get("path"):
            return _pin_remedy(ignored["path"])
        return (
            "Run from inside the project directory, or set "
            "CLAUDE_PROJECT_DIR to an existing project root."
        )

    @_with_store_scope
    def save(
        self,
        memory: Dict[str, Any],
        files: Optional[List[str]] = None,
        include_tracked: bool = True,
        sync_to_claude: bool = True,
        claude_md_root: Optional[Path] = None
    ) -> str:
        """
        Save a memory to the database.

        Automatically:
        - Adds project_id and session_id if not provided
        - Links tracked files from the session
        - Generates and stores embedding for semantic search

        Args:
            memory: Memory dictionary with fields like context, goal,
                    lessons_learned, decisions, entities, active_tasks.
                    A caller-supplied `id` is normalised to lowercase — the
                    stored representation every lookup computes.
            files: Optional explicit file list to link.
            include_tracked: Include automatically tracked session files.
            sync_to_claude: Whether to project this memory into CLAUDE.md's
                Working Memory section. Default True — existing callers are
                unaffected. Pass False when the projection would defeat the
                caller's purpose: the pin-archival path removes a block from
                CLAUDE.md, and syncing writes the same bytes back, so the pin
                SLOT is freed while the file is not. Mirrors `search`'s
                parameter of the same name.
            claude_md_root: Declared containment anchor forwarded to the sync.
                The write must land inside it or the containment check refuses.
                It does not steer resolution. Omit for today's behaviour.

        Returns:
            The ID of the saved memory.
        """
        # Clear the sync status FIRST, so a save that raises before the sync
        # cannot leave the PREVIOUS save's outcome behind for a caller to read
        # as this one's. `last_sync_status` promises to describe the most recent
        # save; a stale value would make that promise false in exactly the
        # silent way this channel exists to remove.
        self._last_sync_status = None

        # Cleared at entry and never populated on a refusal: this field
        # describes a completed filing, so only its absence means "no filing
        # occurred". A clear here covers every early exit below; a clear
        # beside each exit covers only the exits someone listed.
        self._last_project_scope = None

        # Cleared at entry too: it is assigned only after the store write, so
        # an earlier exit would leave a previous call's status readable as
        # this one's. That absence means "nothing to report" does not make a
        # stale value right.
        self._last_embedding_status = None

        # FAIL CLOSED on an env/record disagreement, BEFORE any store work: the
        # row would land under the env-derived project while the session's other
        # readers follow the record — the silent mis-scope this refusal exists
        # to make visible. Reads are unaffected; only writes refuse. The status
        # channel reports the refusal FIRST, matching the ambient-guard refusal
        # class — a caller that only reads `last_sync_status` sees a deliberate
        # refusal, not an absent status.
        disagreement = env_record_project_dir_disagreement()
        if disagreement is not None:
            self._last_sync_status = SyncResult.REFUSED
            raise ProjectScopeDisagreementError(
                format_project_dir_disagreement(*disagreement)
            )

        # A PAYLOAD project_id THAT IS PRESENT MUST BE USABLE. Omission means
        # "auto-detect"; an empty string (or any other falsy-but-present value)
        # cannot mean that, so it is rejected as bad input rather than treated
        # as a warrant or silently replaced by the detected id. This check is
        # unconditional on the instance's identity, because on a RESOLVED
        # instance a falsy payload id would otherwise survive the defaulting
        # and be written to the memory row AND its file rows under a key no
        # `PACTMemory` instance can ever hold (`__init__` routes falsy input to
        # detection), so no reader could address those rows.
        #
        # ValueError is this module's payload-validation channel; the CLI
        # already envelopes it as invalid input (exit 2), so it cannot read as
        # an env/record disagreement.
        payload_project = memory.get("project_id")
        if payload_project is not None and _unusable_identifier(payload_project):
            # Reject C0, DEL and C1 controls and lone surrogates without
            # restricting other Unicode.
            raise ValueError(
                "project_id, when supplied, must be a non-empty string without "
                "control characters (U+0000-U+001F, U+007F-U+009F) or lone "
                "surrogates (U+D800-U+DFFF); omit it to auto-detect the "
                "project. Nothing was written."
            )
        # A github.com id is spelled as a pin naming it is, so a payload
        # spelling of a repository GitHub reads as the same one files where
        # that repository's sessions read (`_folded_payload_project`).
        folded_project = _folded_payload_project(payload_project)
        if folded_project != payload_project:
            memory = {**memory, "project_id": folded_project}
            payload_project = folded_project
        if (
            payload_project is not None
            and self._guards_folder_name_buckets()
            and not is_canonical(payload_project)
        ):
            self._refuse_legacy_write(
                "save into the payload's project_id was refused", payload_project
            )

        # THE SAME RULE FOR session_id, SAME VERB, SAME SHAPE: a supplied
        # value must be usable; null does NOT apply here — on save, a null
        # session_id means "default me" exactly as a null project_id means
        # "auto-detect me", and only a value someone actually sent can be
        # bad input. Sits beside the project_id guard, before `_ensure_ready`
        # and before the defaulting, so a refused payload does no store work.
        payload_session = memory.get("session_id")
        if payload_session is not None and _unusable_identifier(payload_session):
            raise ValueError(
                "session_id, when supplied, must be a non-empty string without "
                "control characters (U+0000-U+001F, U+007F-U+009F) or lone "
                "surrogates (U+D800-U+DFFF); omit it to default the session. "
                "Nothing was written."
            )

        # THE ADOPTED SESSION ID IS VALIDATED AT THE WRITE INGRESS, NOT AT
        # CONSTRUCTION. The constructor exposes a DETECTED value as it found
        # it so read-only commands do not gate on it (see __init__); this is
        # the point where that value would be WRITTEN into a row, so the rule
        # applies here. A payload-supplied value was validated just above;
        # only the adopted default is left to check, and it is checked before
        # _ensure_ready() and before the defaulting, so a refusal does no
        # store work. `session_id` is the row's other scalar identifier, so it
        # gets the same remedy channel as the payload guard: ValueError, which
        # the CLI envelopes as exit 2 rather than SYSTEM_ERROR.
        if (
            memory.get("session_id") is None
            and self._session_id is not None
            and _unusable_identifier(self._session_id)
        ):
            raise ValueError(
                "the session id detected from the session context file "
                f"({self._session_id!r}) is not a non-empty string free of "
                "control characters and lone surrogates; refusing to write "
                "it. Pass session_id explicitly, or fix the session context "
                "file. Nothing was written."
            )

        # AND FAIL CLOSED WHEN NO IDENTITY RESOLVED AT ALL. A None id is not a
        # neutral default here: `create_memory` would stamp a NULL project_id,
        # which `list_memories`/search then treat as "no filter" or as a
        # shared NULL bucket — a cross-project read path. Refuse BEFORE any
        # store work, on the same status channel as the disagreement above,
        # and name the real cause: this is not an env/record disagreement.
        #
        # AN EXPLICIT PAYLOAD project_id IS A WARRANT, exactly as an explicit
        # sync target is a warrant elsewhere in this module: the caller has
        # NAMED the destination, so the record is not NULL-keyed and the
        # cross-project read this guard closes cannot arise. Refusing it would
        # be an over-block of a route the disclosure code treats as
        # first-class ("supplied"). The defaulting below runs after this
        # guard, so `memory` still holds the caller's raw value here.
        if memory.get("project_id") is None:
            # TYPED REFUSAL FOR AN UNUSABLE DETECTED VALUE, BEFORE THE
            # UNRESOLVED ONE: this is the write ingress, so the binding rule
            # applies here — ValueError, the CLI's exit-2 remedy channel —
            # rather than letting the value die at the TEXT bind. A supplied
            # payload project is a warrant, was validated above, and never
            # consults the adopted value.
            project_for_write = self._project_id_for_write()
            if project_for_write is None:
                self._last_sync_status = SyncResult.REFUSED
                raise ProjectIdentityUnresolvedError(
                    self._unresolved_identity_message()
                )

        # Ensure memory system is ready (lazy initialization)
        _ensure_ready()

        # Add project/session context if not provided.
        #
        # Capture whether THIS PAYLOAD carried its own project BEFORE the
        # defaulting overwrites the distinction. The disclosure below must
        # describe how THIS RECORD's project was decided, not how the instance
        # resolved its default: the CLI passes a payload project_id inside the
        # memory dict rather than as a constructor argument, so reporting
        # `self._project_id_source` here would label a payload-supplied
        # project with whatever strategy the instance happened to detect --
        # wrong on precisely the least-checked of the six routes.
        payload_supplied_project = memory.get("project_id") is not None
        if "project_id" not in memory or memory["project_id"] is None:
            memory["project_id"] = self._project_id
        if "session_id" not in memory or memory["session_id"] is None:
            memory["session_id"] = self._session_id

        # ONE REPRESENTATION FOR AN ID. `_resolve_id_or_full` lowercases every
        # lookup, while `create_memory` stores a caller-supplied id verbatim,
        # so an uppercase id would be written and then unreachable by
        # get/update/delete. Normalise at the write ingress so the stored form
        # is the one every read path computes. Generated ids are already
        # lowercase hex, so this only touches caller-supplied strings.
        if isinstance(memory.get("id"), str):
            memory["id"] = memory["id"].lower()

        # WARNING (secondary): the narrow, name-what-it-detects signal. It
        # WARNS and does not refuse — filing under another project is
        # legitimate and the caller may mean it, so the decision stays theirs
        # and only the silence goes.
        # Reads the payload directly rather than borrowing the disclosure
        # block's local, so the two are independently revertible: the warning
        # is the optional half and must be droppable without touching the
        # disclosure, which is the deliverable.
        divergence_warning = self._location_divergence_warning(
            memory.get("project_id")
        )
        if divergence_warning:
            logger.warning("%s", divergence_warning)

        # VALIDATE THE FILE LIST BEFORE ANY ROW IS WRITTEN. A NUL in a path
        # makes the file layer refuse, and by then `create_memory` has already
        # inserted the memory row — MEASURED: the row persisted while the
        # error text said "nothing was written". Refusing HERE, before the
        # connection is even opened, is what makes that promise true.
        files_to_link = []
        if files:
            files_to_link.extend(files)
        if include_tracked and self._session_files:
            files_to_link.extend(self._session_files)
        for candidate in files_to_link:
            try:
                raw_path = os.fspath(candidate)
            except TypeError:
                raise ValueError(
                    "file path must be a string or a path-like object, got "
                    f"{type(candidate).__name__}; nothing was written."
                ) from None
            if isinstance(raw_path, bytes):
                # THE CONTRACT IS `List[str]`, SO BYTES ARE REFUSED OUTRIGHT.
                # Decoding only to CHECK left the original bytes in the list,
                # and `_normalize_path` raised on them AFTER the memory row
                # was committed — measured: 1 memory row, 0 file rows. Refusing
                # the type at the ingress is what makes the promise true for
                # NUL-free bytes as well as NUL-bearing ones.
                raise ValueError(
                    "file paths must be str, not bytes; nothing was written."
                )
            if "\x00" in raw_path:
                raise ValueError(
                    f"file path {raw_path!r} must not contain a NUL character; "
                    "nothing was written."
                )

        with db_connection() as conn:
            ensure_initialized(conn)

            # The save envelope's evidence, computed BEFORE the write: "no prior rows"
            # must be the state the save FOUND, not the state it created.
            # `_read_project_scopes` records the legacy candidate, whether it
            # was admitted, and the canonical bucket's prior count. It only
            # describes the save, so a check that raises (other than a store
            # fault, which the write would meet too) is recorded as
            # `check_failed` and never fails the save.
            # QUIET: the notices are about what a READ leaves out, and this
            # save's envelope carries the same record (`legacy_scope`), so a
            # save does not print them on stderr; the next read does.
            try:
                with legacy_notices_quiet():
                    self._read_project_scopes(conn)
            except sqlite3.DatabaseError:
                raise
            except Exception as exc:
                logger.debug("the save's legacy-bucket check failed: %r", exc)
                self._legacy_scope_state = _legacy_scope_record(degraded="check_failed")
            from .database import count_project_memories

            filed_into = memory.get("project_id")
            # A PAYLOAD-SUPPLIED ID ELSEWHERE IS ITS OWN BUCKET: the instance's
            # legacy reconciliation says nothing about it, so the record
            # carries only that bucket's prior count.
            if payload_supplied_project and filed_into != self._project_scope():
                self._legacy_scope_state = _legacy_scope_record(
                    canonical_count=count_project_memories(conn, filed_into),
                )
            elif isinstance(filed_into, str) and (
                self._legacy_scope_state is None
                or self._legacy_scope_state["canonical_count"] is None
            ):
                # The scope read returns before counting for a folder-name id,
                # an id with no old name, a suppressed candidate and a
                # degraded probe; the save counts its bucket itself. A copy,
                # since the recorded state may be the pass cache's.
                self._legacy_scope_state = {
                    **(self._legacy_scope_state or _legacy_scope_record()),
                    "canonical_count": count_project_memories(conn, filed_into),
                }

            # Create the memory record
            memory_id = create_memory(conn, memory)

            # Link files to memory
            if files_to_link:
                # THE EFFECTIVE ID, NOT THE INSTANCE DEFAULT. The memory row
                # above was filed under `memory["project_id"]`, which may be a
                # payload-supplied id on a path where the instance resolved
                # nothing. Passing `self._project_id` here would then key the
                # FILE rows NULL while the memory itself is scoped: the memory
                # becomes invisible to `search_by_file` and to
                # `graph_stats["files"]` in its own project, and the link is a
                # cross-scope edge in a table with no project column.
                link_memory_to_paths(
                    conn, memory_id, files_to_link,
                    memory.get("project_id"), "modified"
                )

            # Store embedding for semantic search
            self._last_embedding_status = self._store_embedding(
                conn, memory_id, memory
            )

            logger.info(f"Saved memory {memory_id} with {len(files_to_link)} files")

        # IN-PROCESS WRITE: drop the cached read scope. The stat guard may not
        # see this commit while the connection is still open (WAL), and a
        # stale legacy membership in the same process is the silent-loss
        # class this change exists to remove.
        _invalidate_legacy_scope_cache()

        # Verify the save persisted by reading back (before syncing to CLAUDE.md,
        # so we never reference a phantom memory in working memory)
        if memory_id is None:
            raise RuntimeError("Save failed — no memory_id returned")
        # VERIFY BY EXACT ID, NOT THROUGH THE PREFIX RESOLVER. `self.get()`
        # routes an id shorter than 32 characters through the project-scoped
        # prefix resolver, so it judged a SUCCESSFUL save with a lookup scoped
        # to the INSTANCE's identity: a payload project that differs from the
        # detected one, or no usable detected identity at all, turned a
        # committed row into "not found" — and a retry then collided on the
        # primary key. The row just written is addressable by its exact id;
        # read it that way and confirm it carries the project this call filed
        # it under.
        effective_project = memory.get("project_id")
        with db_connection() as conn:
            ensure_initialized(conn)
            verification = get_memory(conn, memory_id)
        if (
            verification is None
            or verification.get("project_id") != effective_project
        ):
            raise RuntimeError(
                f"Save verification failed — memory_id {memory_id} not found "
                f"under project {effective_project!r} after save"
            )

        # DISCLOSURE: how this save decided its project, in this call's return
        # value. It judges nothing and is written to no store: it lives on the
        # instance and in the save envelope, so a later audit reads the
        # caller's captured output, not this field.
        #
        # ASSIGNED AFTER THE READ-BACK, so presence means a filing that was
        # written and read back. Absence means only "this process did not
        # confirm a filing": no save ran, or one exited before this line,
        # which can be after the row was written.
        #
        # The divergence warning above fires before the store write and
        # describes an attempt, so a save that warns and then fails carries
        # the warning with no disclosure beside it.
        filed_under = memory.get("project_id")
        # THE SAME ID COMPARISON THE WARNING USES, through the same helper, so
        # the two fields always describe one derivation — override included.
        self._current_repo_identity()
        cwd_repo = self._cwd_repo_root
        self._last_project_scope = {
            "project_id": filed_under,
            "source": (
                "supplied" if payload_supplied_project else self._project_id_source
            ),
            "id_shape": (
                "caller"
                if payload_supplied_project
                else self._project_id_shape
            ),
            "cwd_repo": self._cwd_repo_id,
            "override_ignored": self._override_ignored,
            # The legacy candidate, its admission state and the
            # canonical bucket's PRIOR count. Present on every save, so a
            # caller never has to read an absent field as "nothing to say".
            # A COPY: the state is also the pass cache's, so a caller that
            # edits this record must not change what the next read reports.
            "legacy_scope": copy.deepcopy(self._legacy_scope_state),
            # SILENT ON AN UNKNOWN, exactly as the warning above is: when the
            # cwd repository's identity did not resolve, there is no second id
            # to disagree with, and `None != filed_under` is not a divergence.
            "location_divergence": bool(
                filed_under
                and cwd_repo is not None
                and self._cwd_repo_id is not None
                and self._cwd_repo_id != filed_under
            ),
        }

        # Sync to CLAUDE.md working memory (outside db connection context)
        # This is non-critical - failures are logged but don't fail the save.
        # Gated on sync_to_claude (default True): callers that omit the
        # parameter reach this call exactly as before.
        #
        # EVERY BRANCH BELOW RECORDS A REASON, including the suppressed one and
        # the successful one. That totality is the point: a caller must never
        # have to read an absent status as success. `suppressed` has no other
        # producer -- `sync_to_claude_md` is never called on that path, so the
        # gate itself is the only place the fact exists.
        if sync_to_claude:
            try:
                result = sync_to_claude_md(
                    memory, files_to_link if files_to_link else None, memory_id,
                    claude_md_root=claude_md_root
                )
                self._last_sync_status = result.reason
            except AmbientSyncRefused as e:
                # MUST precede the general handler. The guard RAISES rather than
                # returning, so without this clause a refusal is indistinguishable
                # from any other failure -- and a refusal is the one outcome that
                # is deliberate rather than broken.
                self._last_sync_status = SyncResult.REFUSED
                # DEBUG, NOT WARNING. The refusal is ALREADY on the structured
                # channel: `sync_status='refused'` reaches the caller on stdout
                # one line above. A WARNING here would also reach stderr via
                # logging.lastResort, which the CLI's callers parse as JSON.
                logger.debug(f"Refused to sync to CLAUDE.md: {e}")
            except Exception as e:
                self._last_sync_status = SyncResult.FAILED
                logger.warning(f"Failed to sync to CLAUDE.md: {e}")
        else:
            self._last_sync_status = SyncResult.SUPPRESSED

        return memory_id

    def _store_embedding(
        self,
        conn: sqlite3.Connection,
        memory_id: str,
        memory: Dict[str, Any]
    ) -> Optional[str]:
        """
        Generate and store embedding for a memory.

        Requires SQLITE_EXTENSIONS_ENABLED (pysqlite3) and sqlite-vec.

        REMOVAL HAPPENS ON TWO DIFFERENT ROUTES, and they are not alike.
        First, when this returns WITHOUT writing a vector and the vector table
        is reachable, it removes any vector stored for this memory, and that
        delete is committed on its own. Second, on the WRITE route, it removes
        the stored vector as the first half of a replace, with the commit
        DEFERRED so that the delete and the insert share one transaction.
        A missing vector makes a record invisible to semantic search; a stale
        one makes it findable for the wrong query, which is the worse failure.

        THREE EXITS DO NOT REMOVE, so a stale vector can survive all three.
        The two capability exits cannot open the vector table to issue the
        delete, so nothing here repairs them and nothing else does either. The
        fault handler does not remove either, and the reason has changed: the
        replace route rolls back its own failure, so a failed insert leaves
        the ORIGINAL vector in place and there is nothing for the handler to
        repair. The handler still wraps the drop, the insert and the commit,
        so it can be entered after a rollback has restored the original. A
        drop placed in the handler would destroy that restored vector. That
        omission stays deliberate and a test pins it.

        Args:
            conn: Active database connection.
            memory_id: Memory ID to associate embedding with.
            memory: Memory data for embedding generation.

        Returns:
            None when there is nothing for the caller to report - either the
            vector was stored, or storing none was correct for this input.
            Otherwise a reason code the caller may surface:
            `degraded:<search_mode>:<cause>` when this process cannot embed
            at all -- cause is `no-vector-store` (no extension support, or
            sqlite-vec absent) or `no-model` (the embedding model would not
            load) -- or
            `fault` when storing raised.
        """
        # Check if SQLite extension loading is available
        if not SQLITE_EXTENSIONS_ENABLED:
            logger.debug(
                "Skipping embedding storage - SQLite extensions unavailable. "
                "Search will use keyword mode."
            )
            # No extension means the vector table cannot be reached at all, so
            # an existing vector cannot be removed here. It stays stale until a
            # process that can embed rewrites or removes it.
            return self._degraded_reason(self.DEGRADED_NO_VECTOR_STORE)

        # Generate text for embedding
        text = generate_embedding_text(memory)
        if not text:
            # Storing no vector is correct for a record with no embeddable
            # text, but any vector already stored describes the previous text.
            self._drop_existing_vector(conn, memory_id)
            return None

        # Generate embedding
        embedding = generate_embedding(text)
        if embedding is None:
            logger.debug("Embedding generation unavailable, skipping")
            self._drop_existing_vector(conn, memory_id)
            return self._degraded_reason(self.DEGRADED_NO_MODEL)

        try:
            try:
                load_sqlite_vec(conn)
            except ImportError:
                logger.debug("sqlite-vec not installed, skipping embedding storage")
                # Same as the no-extension exit: the vector table is
                # unreachable, so an existing vector cannot be removed here.
                return self._degraded_reason(self.DEGRADED_NO_VECTOR_STORE)

            # Convert to blob
            embedding_blob = struct.pack(f'{len(embedding)}f', *embedding)

            # A REPLACE ON THIS TABLE IS A DROP AND THEN AN INSERT, INSIDE ONE
            # TRANSACTION. A vec0 table honours NO conflict clause: a plain
            # INSERT, an OR REPLACE and an OR IGNORE each RAISE on a row that
            # is present. So `OR REPLACE` here was a statement of a behaviour
            # that does not happen, and it hid the reason the delete is
            # necessary. A test arm measures each of the three spellings.
            #
            # `commit=False` IS THE FIX, AND THE ORDER IS THE REASON. The drop
            # helper commits by default. A committed delete MOVES THE RESTORE
            # POINT, so a later rollback returns to the state WITHOUT the
            # vector, and the record loses it outright when the insert fails.
            # With the commit deferred, the delete and the insert share one
            # transaction, so a failed insert leaves the ORIGINAL vector in
            # place. A separating test arm holds this apart from the ordering
            # that commits the delete first, which reaches the same end state
            # on the success path and loses the vector on the failure path.
            self._drop_existing_vector(conn, memory_id, commit=False)
            try:
                conn.execute(
                    """
                    INSERT INTO vec_memories (memory_id, project_id, embedding)
                    VALUES (?, ?, ?)
                    """,
                    (memory_id, memory.get("project_id"), embedding_blob)
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

            logger.debug(f"Stored embedding for memory {memory_id}")
            return None

        except Exception as e:
            # This handler wraps the drop, the insert and the commit. The
            # replace route rolls back its own failure, so by the time this
            # handler runs the ORIGINAL vector has been restored. Removing the
            # vector here would destroy that restored one; leave it and report
            # the fault.
            #
            # DEBUG, NOT WARNING, AND RAISING IT BREAKS A CONTRACT. cli.py
            # configures no logging, so logging.lastResort emits WARNING and
            # above to STDERR -- and the CLI's stderr is a structured JSON
            # channel that callers parse. One free-text line corrupts that
            # parse. The fault is not being swallowed: it reaches the caller as
            # `embedding_status: "fault"` on stdout, which is the channel a
            # caller can actually act on. See the measured table in
            # memory_init.check_and_install_dependencies for the same hazard.
            logger.debug(f"Failed to store embedding for {memory_id}: {e}")
            return "fault"

    # The two mechanisms that leave a save without a vector. They are DIFFERENT
    # FAULTS WANTING DIFFERENT RESPONSES -- one is a missing library on this
    # machine, the other is a model this process could not load -- and a single
    # symbol for both is the defect this names away.
    DEGRADED_NO_VECTOR_STORE = "no-vector-store"
    DEGRADED_NO_MODEL = "no-model"

    @staticmethod
    def _degraded_reason(cause: str) -> str:
        """Report this process's search capability AND why it degraded.

        Reads the same capability the search path reports, so a caller is never
        told one thing by `status` and another by a save. `cause` is appended
        as a THIRD segment rather than replacing the mode, because the two
        answer different questions and collapsing them is what this fixes:
        the mode says what search will do now, the cause says why.

        Shape: `degraded:<search_mode>:<cause>`.
        """
        try:
            capabilities = get_search_capabilities()
            mode = capabilities.get("search_mode", "unknown")
        except Exception:
            mode = "unknown"
        return f"degraded:{mode}:{cause}"

    @staticmethod
    def _drop_existing_vector(
        conn: sqlite3.Connection, memory_id: str, commit: bool = True,
    ) -> bool:
        """Remove any stored vector for this memory.

        Keyed on the CONDITION (returning without a vector) rather than on the
        caller, so it covers an update that fails to re-embed and an orphaned
        row left by any other path.

        `commit` DEFAULTS TO TRUE, AND THE DEFAULT IS THE CONTRACT FOR THE
        CALLERS THAT RETURN WITHOUT A VECTOR. Each of them wants the delete to
        be permanent on its own, because no further write follows it.

        PASS `commit=False` WHEN A WRITE FOLLOWS THE DELETE IN THE SAME
        LOGICAL OPERATION. A commit here closes the restore point, so a later
        `conn.rollback()` returns to the state WITHOUT the vector rather than
        to the state before the delete. The replace path on the success side
        depends on the deferred form for exactly that reason.

        Returns True if the delete ran. False means the vector table could not
        be reached, so a stale vector may survive.
        """
        try:
            load_sqlite_vec(conn)
            conn.execute("DELETE FROM vec_memories WHERE memory_id = ?", (memory_id,))
            if commit:
                conn.commit()
            return True
        except Exception as e:
            logger.debug(f"Could not drop existing vector for {memory_id}: {e}")
            return False

    @_with_store_scope
    def search(
        self,
        query: str,
        current_file: Optional[str] = None,
        limit: int = 20,
        sync_to_claude: bool = True,
        claude_md_root: Optional[Path] = None
    ) -> List[MemoryObject]:
        """
        Search memories using semantic similarity and graph relationships.

        Args:
            query: Search query text.
            current_file: Optional current file for context boosting.
            limit: Maximum number of results.
            sync_to_claude: Whether to sync top result to CLAUDE.md Retrieved Context.
            claude_md_root: Declared containment anchor forwarded to the
                retrieved-context sync, exactly as on `save`.

        Returns:
            List of matching MemoryObject instances.
        """
        # A search with no results or no identity attempts no sync. Clear any
        # previous save's outcome before either early-return path.
        self._last_sync_status = None
        # NO IDENTITY MEANS NO PROJECT'S RECORDS, never all projects'. The
        # search layer drops its project filter on None, so an unguarded call
        # would return the whole store and, on a non-empty result, follow it
        # with a Retrieved Context write. `_project_scope()` folds an
        # UNUSABLE detected id into the same answer: unresolvable, not a
        # binding, not an exception. Return before _ensure_ready(): a call
        # that returns nothing must not initialize the store either.
        project_scope = self._project_scope()
        if project_scope is None:
            # No read sees this checkout's folder-name bucket while its
            # identity declines; every read says so (`_declined_folder_bucket`).
            self._declined_legacy = self._declined_folder_bucket()
            return []
        # A READ MUST NOT INITIALISE AN EXISTING OR NAMED STORE. Checked before
        # `_ensure_ready()` and before any read-write connection, so a 0-byte
        # store answers empty instead of being grown by the WAL pragma or the
        # schema DDL. An ABSENT store at the default location is created by
        # the first memory operation, a read included (`_schema_present`;
        # SKILL.md says so under "What you must not do" and "Initialize and
        # Check Status").
        if not self._schema_present():
            return []
        # Ensure memory system is ready (lazy initialization).
        self._ensure_ready_for_read()
        # NO SCHEMA DDL ON A READ: see `config.read_only_scope`. The scope is
        # computed INSIDE the block too: it is a read, and its probe must not
        # run the write-path initialiser either.
        with read_only_scope():
            # THE UNION, AFTER `_ensure_ready()`: the canonical id plus the
            # caller's own legacy bucket when the gate admits it. The early
            # `_project_scope()` return above stays first so a no-op read
            # does no store work.
            project_scopes = self._read_project_scopes()
            results = graph_enhanced_search(
                query,
                current_file=current_file,
                project_id=project_scopes,
                limit=limit
            )

        # Sync to CLAUDE.md Retrieved Context section
        if sync_to_claude and results:
            try:
                # Convert MemoryObjects to dicts for sync
                memory_dicts = [r.to_dict() for r in results]
                memory_ids = [r.id for r in results]
                # graph_enhanced_search doesn't return scores, so pass None
                #
                # KEEP THE RESULT. This call used to discard it, so the
                # reason it produced -- including ROOT_UNKNOWN, "git could not
                # answer, so the project memory target is unknown" -- reached
                # no reader.
                result = sync_retrieved_to_claude_md(
                    memory_dicts, query, None, memory_ids,
                    claude_md_root=claude_md_root
                )
                self._last_sync_status = result.reason
            except Exception as e:
                self._last_sync_status = SyncResult.FAILED
                logger.warning(f"Failed to sync retrieved context to CLAUDE.md: {e}")

        return results

    @_with_store_scope
    def search_by_file(
        self,
        file_path: str,
        limit: int = 10
    ) -> List[MemoryObject]:
        """
        Find memories related to a specific file.

        Args:
            file_path: File path to search for.
            limit: Maximum number of results.

        Returns:
            List of related MemoryObject instances.
        """
        # NO IDENTITY MEANS NO RECORDS. A None id reaches graph's NULL-safe
        # filter as "match rows whose project_id IS NULL" — the shared
        # unknown-scope bucket, not this project's records.
        # `_project_scope()` folds an UNUSABLE detected id into the same
        # answer. Return before _ensure_ready(): a no-op call must not
        # initialize the store.
        project_scope = self._project_scope()
        if project_scope is None:
            # No read sees this checkout's folder-name bucket while its
            # identity declines; every read says so (`_declined_folder_bucket`).
            self._declined_legacy = self._declined_folder_bucket()
            return []
        # A READ MUST NOT INITIALISE AN EXISTING OR NAMED STORE (see `search`).
        if not self._schema_present():
            return []
        # Ensure memory system is ready (lazy initialization).
        self._ensure_ready_for_read()

        # NO SCHEMA DDL ON A READ: see `config.read_only_scope`.
        with read_only_scope():
            return search_by_file(
                file_path, self._read_project_scopes(), limit
            )

    def _resolve_id_or_full(
        self, conn, memory_id: str
    ) -> Optional[str]:
        """
        Resolve a caller-supplied ID into a full 32-char memory ID.

        Input is case-folded to lowercase before any branch, so an
        uppercase or mixed-case full ID resolves identically to its
        lowercase form (memory IDs are stored as lowercase hex).
        Full-length input is then returned unchanged (no DB query).
        Shorter input is treated as a prefix and resolved via the
        storage-layer resolver: a unique prefix returns the full ID;
        ambiguity raises AmbiguousPrefixError; too-short raises
        PrefixTooShortError; no match returns None.

        THE PREFIX RESOLUTION IS SCOPED TO THIS INSTANCE'S PROJECT, and
        that scope changes what a prefix can DISCOVER, not what a full id
        can REACH. A full 32-character id is returned before any query, so
        the by-id capability stays project-blind; a prefix is resolved with
        `_project_scope()` so a prefix matching only another project's row
        resolves as no row at all. So `get`, `update` and `delete` by FULL id
        reach a row outside the read scope, an unproven or excluded legacy
        bucket's row included: a full id is an explicit target (the Memory
        IDs Working Memory prints), and it is how such a row is still
        reached until a rekey moves its bucket.

        AN UNRESOLVED OR UNUSABLE IDENTITY REFUSES THE PREFIX. `None` at the
        resolver
        means "unscoped", which is the right storage-layer contract but the
        wrong caller behaviour here: it would let a process that could not
        resolve its project enumerate every project's ids and context
        snippets. The refusal uses the existing unresolved-identity
        exception with a READ-shaped message (the shared write message says
        "nothing was written", which is false for a lookup).

        Caller already owns an open `conn` (inside a `db_connection`
        context manager). This helper does not open or close connections.

        Args:
            conn: Active database connection.
            memory_id: Full 32-char ID or a prefix >= MIN_PREFIX_LENGTH.
                Case-insensitive: uppercase and mixed-case input is
                normalized to lowercase before lookup.

        Returns:
            The full memory ID (lowercase), or None if the prefix matches
            no row.

        Raises:
            PrefixTooShortError: prefix shorter than MIN_PREFIX_LENGTH.
            AmbiguousPrefixError: prefix matches more than one memory.
            ProjectIdentityUnresolvedError: a prefix was supplied while no
                USABLE project identity could be resolved (absent, or a
                detected value that cannot be bound). A full id still
                resolves.
        """
        memory_id = memory_id.lower()
        if len(memory_id) >= MEMORY_ID_LENGTH:
            return memory_id
        # A PREFIX CANNOT MATCH IN A STORE WITH NO SCHEMA. Checked on the
        # caller's connection (sqlite_master answers without creating), so a
        # prefix lookup on an empty store returns None instead of letting the
        # resolver's CREATE-on-read initialize it.
        if not _connection_has_memories_table(conn):
            return None
        # `_project_scope()` returns None for an UNUSABLE detected id as well
        # as for an absent one, and the prefix refusal below then applies to
        # both. The full-id return above happens FIRST, which is what keeps
        # get/update/delete identity-independent under a malformed directory
        # name.
        project_scope = self._project_scope()
        if project_scope is None:
            raise ProjectIdentityUnresolvedError(
                self._unresolved_identity_message(
                    "a memory-id prefix was refused rather than listing "
                    "matches from every project. A full 32-character id "
                    "still resolves."
                )
            )
        return resolve_memory_id_prefix(
            conn, memory_id, project_id=self._read_project_scopes(conn)
        )

    @_with_store_scope
    def get(self, memory_id: str) -> Optional[MemoryObject]:
        """
        Get a specific memory by ID or unique prefix.

        Accepts a full 32-char memory ID or a prefix of at least
        MIN_PREFIX_LENGTH characters. A unique prefix resolves to the
        matching memory; ambiguity and too-short input surface as
        exceptions from the storage-layer resolver.

        Args:
            memory_id: Full 32-char ID or a prefix >= MIN_PREFIX_LENGTH.

        Returns:
            MemoryObject if found, None if no match.

        Raises:
            PrefixTooShortError: prefix is shorter than the minimum.
            AmbiguousPrefixError: prefix matches more than one memory.
            ProjectIdentityUnresolvedError: a prefix was supplied while no
                USABLE project identity could be resolved (absent, or a
                detected value that cannot be bound). A full 32-character
                id still resolves.
        """
        # A READ MUST NOT INITIALISE AN EXISTING OR NAMED STORE. A by-id lookup on an empty
        # store has no row to return, so it answers None without creating one.
        # A PREFIX TOO SHORT TO RESOLVE IS REFUSED FIRST: before the schema
        # check, so an empty store refuses it as a populated one does, and
        # before the read scope is judged, so the refusal prints no bucket
        # notice of a read it never makes.
        if len(memory_id) < MIN_PREFIX_LENGTH:
            raise PrefixTooShortError(memory_id)
        if not self._schema_present():
            return None
        # Ensure memory system is ready (lazy initialization). A full id is
        # looked up without the read scope, so the scope is not judged.
        self._ensure_ready_for_read(judge_scope=len(memory_id) < MEMORY_ID_LENGTH)

        # NO SCHEMA DDL ON A READ: see `config.read_only_scope`.
        with read_only_scope(), db_connection() as conn:
            ensure_initialized(conn)

            resolved = self._resolve_id_or_full(conn, memory_id)
            if resolved is None:
                return None
            memory_id = resolved

            memory_dict = get_memory(conn, memory_id)
            if memory_dict is None:
                return None

            # Get associated files, CONFIRMED AGAINST THE MEMORY'S OWN
            # PROJECT. The link carries no project, so a stale link left by
            # an interrupted re-key would attach another project's file path
            # to this memory. A NULL value keeps the whole-store meaning: a
            # NULL project cannot be expressed as a filter here without also
            # meaning "no filter".
            files_data = get_files_for_memory(
                conn, memory_id, memory_dict.get("project_id")
            )
            file_paths = [f["path"] for f in files_data]

            return memory_from_db_row(memory_dict, file_paths)

    def _hidden_bucket_move_remedy(self, bucket: Any, target: Any) -> str:
        """The remedy sentence of an `update` refused for moving a row out of
        a hidden bucket.

        A REKEY COMMAND IS PRINTED ONLY FOR A MOVE INTO THIS CHECKOUT'S OWN ID,
        and only the one this read already decided for that bucket (the
        whole-bucket move, the --only-placed-here move of a bucket holding
        another checkout's rows, or none), as `project-id show` decides it.
        A rekey moves the WHOLE bucket, so a command built from the update's
        target would move every row of it into whatever repository that one
        row was headed for.
        """
        own_id = self._project_scope()
        if target is not None and target == own_id:
            # The census builder's remedy, so this refusal and `project-id
            # show` never disagree about which move a bucket gets.
            command = project_candidate_rows(
                {bucket: 1}, current_id=own_id,
                legacy_state=self._legacy_scope_state,
            )[0]["rekey"]
            # The flag is read as one ARGUMENT of the rendered command, never as
            # text: a bucket id may hold the same characters.
            if command and "--only-placed-here" in shlex.split(command):
                return (
                    f"To move only {PLACED_MEMORIES}, preview it with {command} "
                    "and add --apply only with the user's approval."
                )
            if command:
                return (
                    f"Preview moving that bucket with {command} and add --apply "
                    "only with the user's approval."
                )
            return (
                "No move of that bucket into this checkout's id is offered "
                "from here; `project-id show` says why."
            )
        return (
            "A rekey moves that whole bucket, so it is not offered for this "
            "row's target; `project-id show` prints the move this checkout "
            "can make, if any."
        )

    @_with_store_scope
    def update(
        self,
        memory_id: str,
        updates: Dict[str, Any],
        *,
        replace: bool = False,
    ) -> Optional[str]:
        """
        Update an existing memory by ID or unique prefix.

        Accepts a full 32-char memory ID or a prefix of at least
        MIN_PREFIX_LENGTH characters. A unique prefix resolves to the
        matching memory; ambiguous prefixes are refused (the update is
        rejected via AmbiguousPrefixError so the caller can disambiguate).

        Args:
            memory_id: Full 32-char ID or a prefix >= MIN_PREFIX_LENGTH.
            updates: Dictionary of fields to update.
            replace: If True, list-valued fields are replaced wholesale
                instead of merged additively (default False = additive merge
                with content-hash dedup).

        Returns:
            The resolved full 32-char memory ID on successful update, or
            None when the input matched no row. Callers that invoked with a
            prefix get the canonical ID back so downstream operations key off
            the storage form.

        Raises:
            ValueError: If `updates` is not a dict (a non-mapping
                payload cannot be indexed by field name), if updates
                contains unknown field names, if any dict-list item
                contains unknown sub-object keys, or if a supplied
                `project_id` or `session_id` is not a non-empty string
                without control characters or lone surrogates (explicit
                null included — it would scalar-replace the row's key to
                NULL; omit the field to leave it unchanged). Payload
                validation precedes id resolution: such a payload is
                refused before the memory id is resolved, so it reports
                the payload, never the prefix.
            PrefixTooShortError: prefix is shorter than the minimum.
            AmbiguousPrefixError: prefix matches more than one memory.
            ProjectScopeDisagreementError: CLAUDE_PROJECT_DIR and the session
                record name different project directories (fail-closed write
                refusal; reads follow env). Evaluated before payload
                validation: a session that disagrees refuses on the
                disagreement, whatever the payload carries.
        """
        # Clear the embedding status FIRST, for the reason given at save()'s
        # entry: it is assigned only after the store write, so any exit above
        # that point would otherwise leave a previous call's reason code
        # readable as this one's. update() shares the field with save(), so a
        # failed update could surface the last SAVE's code.
        self._last_embedding_status = None
        # The cascade's skip count is per call for the same reason: a caller
        # reading it after a later update must not see an earlier one's
        # quarantine.
        self._last_cascade_skipped = 0

        # Same fail-closed rule as save()/sync(), evaluated at CALL time — the
        # constructor-bound project_id may predate a mid-process disagreement.
        # update() has no sync-status channel, so there is no REFUSED line to
        # set here; the typed exception is the refusal's whole surface.
        disagreement = env_record_project_dir_disagreement()
        if disagreement is not None:
            raise ProjectScopeDisagreementError(
                format_project_dir_disagreement(*disagreement)
            )

        # A PAYLOAD project_id OR session_id ON AN UPDATE MUST BE A USABLE
        # IDENTIFIER, AND PRESENCE — NOT TRUTHINESS — DECIDES.
        # `update_memory` scalar-replaces both fields, so an explicit null
        # re-keys the row to NULL and an explicit "" re-keys it to the empty
        # string: either is a key no reader can address and no instance can
        # hold (the de-key hazard save()'s payload guard closes on the create
        # path). `.get()` cannot make the needed
        # distinction — on update, explicit null IS the hazard and omission is
        # a no-op, the OPPOSITE boundary from save(), where null means
        # "auto-detect" — so the guard keys on `"field" in updates` and
        # validates the value it finds. Updates omitting the fields proceed
        # with no identity requirement: the row is already keyed, and refusing
        # identity-free edits would block honest updates in a session whose
        # declared directory has died. session_id is validated by the same
        # rule as project_id: it is the row's other scalar identifier, and the
        # CLI passes it through verbatim on the same path.
        #
        # ValueError for the same reason as save()'s payload block: it is this
        # module's bad-input channel and the CLI envelopes it as exit 2, so it
        # cannot read as an env/record disagreement.
        #
        # FIRST, THE PAYLOAD MUST BE A MAPPING AT ALL. `update_memory` writes
        # from `updates.items()` and the loop below indexes by field name, so
        # a list, a string or a scalar reached one of two bare
        # TypeErrors/AttributeErrors instead of this channel. `cmd_update`
        # rejects a non-object JSON payload before calling here, but the
        # method is public and the library route had no gate.
        if not isinstance(updates, dict):
            raise ValueError(
                "update payload must be an object mapping field names to "
                f"values, not {type(updates).__name__}; nothing was written."
            )
        for _identity_field in ("project_id", "session_id"):
            if _identity_field in updates and _unusable_identifier(
                updates[_identity_field]
            ):
                raise ValueError(
                    f"{_identity_field}, when supplied to update, must be a "
                    "non-empty string without control characters "
                    "(U+0000-U+001F, U+007F-U+009F) or lone surrogates "
                    "(U+D800-U+DFFF); omit it to leave the row's "
                    f"{_identity_field} unchanged. Nothing was written."
                )

        if "project_id" in updates:
            folded_project = _folded_payload_project(updates["project_id"])
            if folded_project != updates["project_id"]:
                updates = {**updates, "project_id": folded_project}

        # NO ADOPTED-SESSION GUARD BELONGS HERE. `update_memory` writes only
        # the fields this payload carries, so update() never binds
        # `self._session_id`: the only session id it can write is a SUPPLIED
        # one, refused by the loop above. An instance-level guard would
        # refuse honest updates that never touch the value. The constructor
        # adopting an unusable DETECTED id (see __init__) is therefore safe
        # on this path without any further check — do not add one.

        # Ensure memory system is ready (lazy initialization)
        _ensure_ready()

        with db_connection() as conn:
            ensure_initialized(conn)

            # QUIET: a prefix is resolved within the read scope, and the
            # notices about what a READ leaves out are not a write verb's.
            with legacy_notices_quiet():
                resolved = self._resolve_id_or_full(conn, memory_id)
            if resolved is None:
                return None
            memory_id = resolved

            # NOT FOUND COMES BEFORE EVERY REFUSAL. A full id resolves without
            # a query, so a missing row must be detected here; otherwise a
            # refusal below would report a folder-name bucket the row does
            # not have, and exit 2 where the caller should learn "no row".
            stored = get_memory(conn, memory_id)
            if stored is None:
                return None

            # A ROW OF A BUCKET THIS READ HIDES IS NOT MOVED ONE ROW AT A TIME.
            # Its bucket is hidden because nothing shows it belongs to this
            # checkout (or something shows it does not); `project-id rekey`
            # judges and moves the whole bucket, with its refusals. A row in a
            # bucket the read scope reads, or in any other bucket, keeps the
            # per-row move.
            if (
                "project_id" in updates
                and updates["project_id"] != stored.get("project_id")
            ):
                # QUIET, as the save's check is: the notices are about what a
                # READ leaves out, and the refusal below names the bucket.
                with legacy_notices_quiet():
                    self._read_project_scopes(conn)
                if stored.get("project_id") in hidden_legacy_buckets(
                    self._legacy_scope_state
                ):
                    raise HiddenBucketMoveRefusedError(
                        "the update's project_id change was refused: the row is "
                        "in the bucket "
                        f"{stored.get('project_id')!r}, which this checkout's "
                        "reads hide (`project-id show` says why). Nothing was "
                        "written. "
                        + self._hidden_bucket_move_remedy(
                            stored.get("project_id"), updates["project_id"]
                        )
                    )

            # THE WRITE-INGRESS RULE PROTECTS FOLDER-NAME BUCKETS ONLY: a
            # canonical session may neither file a row into one (a project_id
            # change) nor relabel a session in one (a session_id change),
            # because either can create the session evidence that admits that
            # bucket to its own reads. A row with NO project (NULL) is not a
            # folder-name bucket, so its session_id may change, and so may one
            # this same call moves to a canonical id (this repository's or
            # another's): the row leaves the folder-name bucket, so the new
            # session id is evidence for no folder-name bucket.
            if self._guards_folder_name_buckets():
                stored_project = stored.get("project_id")
                # A project_id OR session_id EQUAL TO THE STORED ONE CHANGES
                # NOTHING and is not refused: a get-edit-update round trip of
                # a row in a folder-name bucket carries the row's own values
                # back.
                if (
                    "project_id" in updates
                    and updates["project_id"] != stored_project
                    and not is_canonical(updates["project_id"])
                ):
                    self._refuse_legacy_write(
                        "the update's project_id change was refused", updates["project_id"]
                    )
                if (
                    "session_id" in updates
                    and updates["session_id"] != stored.get("session_id")
                    and stored_project is not None
                    and not is_canonical(stored_project)
                    and not is_canonical(updates.get("project_id"))
                ):
                    self._refuse_legacy_write(
                        "update of session_id on a row in the folder-name "
                        f"bucket {stored_project!r} was refused"
                    )

            # Snapshot CONTENT_FIELDS before the
            # update so we can detect whether the merge actually changed
            # any embedding-relevant value. update_memory's additive merge
            # is idempotent for repeat calls — without this snapshot we'd
            # regenerate embeddings on every no-op update touching any
            # CONTENT_FIELDS key, even when the merge produced no diff.
            content_keys_in_update = [
                f for f in CONTENT_FIELDS if f in updates
            ]
            before_snapshot: Optional[Dict[str, Any]] = None
            if content_keys_in_update or "project_id" in updates:
                before_snapshot = get_memory(conn, memory_id) or {}

            success = update_memory(conn, memory_id, updates, replace=replace)

            vector_current = False
            if success and content_keys_in_update:
                memory_dict = get_memory(conn, memory_id)
                if memory_dict and _content_fields_changed(
                    before_snapshot or {}, memory_dict, content_keys_in_update,
                ):
                    self._last_embedding_status = self._store_embedding(
                        conn, memory_id, memory_dict
                    )
                    # The content re-store reads the re-keyed row, so on
                    # SUCCESS it already lands in the NEW project's vec
                    # partition and the cascade below must not embed a second
                    # time for it. A FAULT is not success: the reason string
                    # means nothing was written (the fault path rolls its own
                    # vector-replace back and returns without raising), so
                    # the vector is NOT current and the cascade still
                    # re-stores. Only a None status means stored-or-correctly-
                    # absent.
                    vector_current = self._last_embedding_status is None

            if success and "project_id" in updates:
                # A RE-KEY CASCADES ON A CHANGE THIS CALL MADE, OR ON AN
                # INVARIANT THE STORE STILL BREAKS. update_memory moved the
                # memories row; two project-keyed surfaces still carry the old
                # key: the linked files rows (and the memory_files links
                # pointing at them) and the vec_memories partition row.
                #
                # The OBSERVED-INVARIANT half is what lets a RE-ISSUED update
                # finish a cascade an earlier fault interrupted: by then the
                # memories row already carries the target, so the snapshot
                # comparison alone calls the update a no-op and leaves the
                # links and the vector on the old project forever. Both
                # observations are indexed lookups, so the satisfied case —
                # the normal one — writes nothing.
                # THE ROW'S OBSERVED PROJECT, NOT THE REQUESTED ONE. A
                # concurrent writer can re-key the row between update_memory's
                # commit and this cascade; driving the links and the vector at
                # the REQUESTED target would then key them to a project the
                # row no longer carries (measured: row projC, links
                # [projC, projB]). Re-read AFTER the commit and treat the
                # committed row as the truth. A row that vanished between the
                # two reads has nothing left to cascade (`delete()` has
                # already removed its vector and links), so stop rather than
                # moving anything to a NULL target.
                row_after_update = get_memory(conn, memory_id)
                if row_after_update is None:
                    if success:
                        _invalidate_legacy_scope_cache()
                    return memory_id if success else None
                target_project = row_after_update.get("project_id")
                # The CHANGE half is kept as it was: a call that re-keyed the
                # row cascades even when the content store faulted, which is
                # what the faulted-re-embed arm pins.
                project_changed = (
                    before_snapshot.get("project_id") != target_project
                )
                files_stale = self._linked_file_partition_is_stale(
                    conn, memory_id, target_project
                )
                vector_stale = self._vector_partition_is_stale(
                    conn, memory_id, target_project
                )
                if project_changed or files_stale or vector_stale:
                    # `and not vector_stale` is the failure direction: when the
                    # partition is observed wrong the re-store must happen even
                    # if the content path reported a successful store, because
                    # an extra embed is cheaper than a wrong skip.
                    self._cascade_rekey(
                        conn, memory_id, target_project,
                        vector_current=vector_current and not vector_stale,
                    )

            if success:
                _invalidate_legacy_scope_cache()
            return memory_id if success else None

    @staticmethod
    def _linked_file_partition_is_stale(
        conn: sqlite3.Connection, memory_id: str, target_project: str,
    ) -> bool:
        """Report whether a linked file row sits outside the target project.

        The cascade's invariant, OBSERVED rather than inferred from what this
        call changed. `IS NOT` is null-safe, so a link to an unprojected file
        row counts as stale for a projected target — correct, because that row
        is keyed NULL and no project-scoped read of the target reaches it.
        """
        return conn.execute(
            "SELECT 1 FROM files f JOIN memory_files mf ON mf.file_id = f.id "
            "WHERE mf.memory_id = ? AND f.project_id IS NOT ? LIMIT 1",
            (memory_id, target_project),
        ).fetchone() is not None

    @staticmethod
    def _vector_partition_is_stale(
        conn: sqlite3.Connection, memory_id: str, target_project: str,
    ) -> bool:
        """Report whether this memory's vector row sits in another partition.

        TWO STATES ARE NOT STALE, both deliberate:

        - A MISSING row belongs to the embedding catch-up, not to the
          cascade. Treating absence as stale would make every update on a
          process that cannot embed re-attempt a store forever.
        - An UNOBSERVABLE table (no extension support, or sqlite-vec absent)
          is not evidence of a wrong partition. The trigger does not fire
          there; the read-side confirmation in search.vector_search is what
          keeps a stranded row from being served to another project.

        Only an observed row under a different project makes this true.
        """
        try:
            load_sqlite_vec(conn)
            row = conn.execute(
                "SELECT project_id FROM vec_memories WHERE memory_id = ?",
                (memory_id,),
            ).fetchone()
        except Exception:
            return False
        return row is not None and row["project_id"] != target_project

    def _cascade_rekey(
        self,
        conn: sqlite3.Connection,
        memory_id: str,
        new_project: str,
        *,
        vector_current: bool,
    ) -> None:
        """Move what a re-key leaves behind: file LINKS and the vector row.

        `new_project` IS THE ROW'S OBSERVED PROJECT, not the payload's
        requested one: the caller re-reads the row after update_memory's
        commit, so a concurrent re-key that won the race is the target the
        links and the vector follow.

        Files: each linked row is keyed (path, project_id) and
        search_by_file filters by project, so the link is re-pointed to the
        (path, new_project) row — created on demand by track_file, which
        get-or-creates — and the old link removed. The OLD file ROW stays,
        and what that costs is named here rather than waved away as inert:
        `file_relations` recorded against the old row STAY THERE and become
        invisible from the new project (`get_file_relations` and
        `get_file_context` resolve relations from the (path, project) row),
        so graph relations do not follow a re-key; and the old row still
        counts in the OLD project's `get_status` graph_stats["files"], which
        counts rows rather than links. Deleting the old row instead could
        dangle `file_relations` references, so the residue is left, not
        hidden.

        A LINK WHOSE PATH CANNOT BE RE-TRACKED IS QUARANTINED, NOT FATAL.
        `track_file` refuses a path carrying a NUL byte, and that refusal
        arrives AFTER update_memory has committed the row under its new
        project. Letting it escape would half-apply the update — the row
        moved, the link stranded under the old project — and re-issuing the
        update would hit the same row and fail identically forever. The row is
        SKIPPED (left where it is, never deleted), every other link still
        moves, and one warning names the memory and the stranded file ids. The
        number of links left behind is `last_cascade_skipped`, which the
        `update` envelope carries; zero is the normal answer. No scoped read
        serves the stranded link, because every read confirms the row's
        stored project.

        Vector: vec0 partitions by project_id, so a vector left in the old
        partition is invisible to the new project's semantic search — and,
        because the partition is what a project-scoped query filters on,
        still visible to the OLD one. Re-stored through _store_embedding,
        which drops the old partition row and inserts under the new one.
        `vector_current` skips the re-store when the content-change path
        already stored the vector under the new key. If the re-store FAULTS,
        the rollback restores the OLD partition's row and that row is LEFT IN
        PLACE. Three things make that safe, and each is why the drop this
        used to perform was removed: every vector read confirms the row's
        stored project, so a stranded row cannot be served to the old
        project; the partition-aware catch-up reports the memory unembedded
        in its own project and repairs it; and the row is still observably
        wrong, so RE-ISSUING the same update re-stores it. The drop removed
        that last repair path, and because it is id-keyed and partition-blind
        it could also delete a row another session had just stored correctly
        under a third project.

        RETRY: the caller invokes this when the update moved the key, or when
        the OBSERVED invariant is still broken. The second half means
        re-issuing the same update after an interrupted cascade finishes it
        rather than reading as a no-op.

        BOUND ON CONCURRENT RE-KEYS, stated here because it is the one
        window the re-read cannot close: the target is read ONCE, after
        update_memory's commit, and a writer that lands INSIDE this cascade
        can still leave one link keyed to its own project while the row
        carries another's (measured: row projC, links [projB, projC]). No
        read serves that link — every memory and vector read confirms the
        row's stored project — and `get_graph_stats` counts the file under
        the scope that owns its row. Re-issuing the same update sees the
        link as stale and clears it. Documentation rather than an unbounded
        second pass: any further pass only narrows a window a later write
        reopens, and the re-issue already repairs it.
        """
        linked = conn.execute(
            "SELECT f.id AS file_id, f.path AS path, "
            "mf.relationship AS relationship "
            "FROM files f JOIN memory_files mf ON mf.file_id = f.id "
            "WHERE mf.memory_id = ?",
            (memory_id,),
        ).fetchall()
        quarantined: List[str] = []
        for row in linked:
            try:
                new_file_id = track_file(conn, row["path"], new_project)
            except ValueError:
                # A REFUSED PATH MUST NOT ABORT THE CASCADE. `update_memory`
                # has ALREADY committed the memory row under its new project
                # before this runs, so letting the refusal escape leaves the
                # update half applied — the row moved, the link stranded under
                # the old project — and re-issuing the update hits the same
                # row and fails identically forever. The link is left exactly
                # where it is (quarantined, never deleted: this is somebody's
                # recorded data), and reported once below. No scoped read
                # serves it: every read confirms the row's stored project, so
                # the link and the row disagreeing is already invisible.
                quarantined.append(row["file_id"])
                continue
            # `new_file_id == row["file_id"]` IS THE "already in the target"
            # TEST. track_file resolves (path, new_project), which is this
            # very row iff it already carries the target, so a separate
            # project comparison would duplicate this one.
            if new_file_id == row["file_id"]:
                continue
            # OR IGNORE, BECAUSE TWO CONCURRENT CASCADES CAN COMPUTE THE SAME
            # LINK. Both re-point this memory at the same (path, project)
            # file row; the first commits, the second's INSERT then violates
            # the (memory_id, file_id) primary key. A plain INSERT would
            # raise IntegrityError and abort that update AFTER its row write
            # committed; the ignored duplicate is already the link this loop
            # wants, and the DELETE below still retires the old one.
            conn.execute(
                "INSERT OR IGNORE INTO memory_files "
                "(memory_id, file_id, relationship) VALUES (?, ?, ?)",
                (memory_id, new_file_id, row["relationship"]),
            )
            conn.execute(
                "DELETE FROM memory_files WHERE memory_id = ? AND file_id = ?",
                (memory_id, row["file_id"]),
            )
        # COMMIT THE LINKS BEFORE THE EMBEDDING CALL, as save() commits its
        # links before embedding: _store_embedding's fault path rolls the
        # connection back, and link writes left in that transaction would be
        # undone with it — the row would stay addressable only under its OLD
        # key, the exact state the cascade exists to retire.
        conn.commit()
        self._last_cascade_skipped = len(quarantined)
        if quarantined:
            # THE REPORT. Ids only: the path is the thing that was refused,
            # so it can carry a control character and must not reach a log
            # line that someone tail-parses. Re-issuing the update skips the
            # same rows and reports them again, which is the honest answer —
            # the row is unrepairable until its recorded path is corrected.
            logger.warning(
                "re-key of memory %r left %d file link(s) on their old "
                "project: the recorded path cannot be re-tracked (file ids: "
                "%s). The memory row moved; the links did not, and no scoped "
                "read serves a link whose file row carries another project.",
                memory_id,
                len(quarantined),
                ", ".join(repr(file_id) for file_id in quarantined),
            )
        if not vector_current:
            memory_dict = get_memory(conn, memory_id)
            if memory_dict:
                # A FAULT LEAVES THE OLD PARTITION'S ROW IN PLACE, restored
                # by the rollback inside _store_embedding. DO NOT DROP IT: a
                # stranded row is not served (every vector read confirms the
                # stored project), it is visible to the partition-aware
                # catch-up, and it keeps this update's own re-issue a repair
                # rather than a no-op. See this method's docstring.
                self._last_embedding_status = self._store_embedding(
                    conn, memory_id, memory_dict
                )

    @_with_store_scope
    def delete(self, memory_id: str) -> Optional[str]:
        """
        Delete a memory by ID or unique prefix.

        Accepts a full 32-char memory ID or a prefix of at least
        MIN_PREFIX_LENGTH characters. A unique prefix resolves to the
        matching memory; ambiguous prefixes are refused (the delete is
        rejected via AmbiguousPrefixError so the caller can disambiguate).

        Args:
            memory_id: Full 32-char ID or a prefix >= MIN_PREFIX_LENGTH.

        Returns:
            The resolved full 32-char memory ID on successful delete, or
            None when the input matched no row. Callers that invoked with a
            prefix get the canonical ID back so downstream operations key off
            the storage form.

        Raises:
            PrefixTooShortError: prefix is shorter than the minimum.
            AmbiguousPrefixError: prefix matches more than one memory.
            ProjectScopeDisagreementError: CLAUDE_PROJECT_DIR and the session
                record name different project directories (fail-closed write
                refusal; reads follow env).
        """
        # Same fail-closed rule as save()/sync(), evaluated at CALL time.
        # delete() has no status channel; the typed exception is the surface.
        disagreement = env_record_project_dir_disagreement()
        if disagreement is not None:
            raise ProjectScopeDisagreementError(
                format_project_dir_disagreement(*disagreement)
            )

        # Ensure memory system is ready (lazy initialization)
        _ensure_ready()

        with db_connection() as conn:
            ensure_initialized(conn)

            # QUIET: a prefix is resolved within the read scope, and the
            # notices about what a READ leaves out are not a write verb's.
            with legacy_notices_quiet():
                resolved = self._resolve_id_or_full(conn, memory_id)
            if resolved is None:
                return None
            memory_id = resolved

            # Also remove from vector table. vec_memories is created lazily
            # by the FTS extension; absence is expected when FTS is
            # unavailable, and the "no such table" OperationalError is
            # silently swallowed in that case. All other OperationalErrors
            # (lock contention, corruption, schema violations) and every
            # other exception class must propagate so the caller sees the
            # real failure instead of a silent orphan-vector.
            try:
                conn.execute(
                    "DELETE FROM vec_memories WHERE memory_id = ?",
                    (memory_id,)
                )
            except sqlite3.OperationalError as exc:
                # "no such module": the table exists and this process lacks
                # the vector extension. The vector row stays; reads drop a
                # vector whose memory is gone.
                if "no such table" not in str(exc) and "no such module" not in str(exc):
                    raise

            deleted = delete_memory(conn, memory_id)
            if deleted:
                _invalidate_legacy_scope_cache()
            return memory_id if deleted else None

    @_with_store_scope
    def list(
        self,
        limit: int = 20,
        session_only: bool = False
    ) -> List[MemoryObject]:
        """
        List recent memories.

        Args:
            limit: Maximum number of results.
            session_only: Only return memories from current session.

        Returns:
            List of MemoryObject instances ordered by creation time.
        """
        # NO IDENTITY — absent OR an unusable detected value — MEANS NO
        # RECORDS. `list_memories` applies its `project_id = ?` condition only
        # when the id is non-None, so passing the raw unusable value would
        # raise from the TEXT binding and passing None would return the
        # newest records of EVERY project. Return before _ensure_ready(): a
        # no-op call must not initialize the store.
        project_scope = self._project_scope()
        if project_scope is None:
            # No read sees this checkout's folder-name bucket while its
            # identity declines; every read says so (`_declined_folder_bucket`).
            # That disclosure is store work, but no initialization: it reads
            # the bucket census read-only, creating nothing, and only when a
            # pin would remedy the decline.
            self._declined_legacy = self._declined_folder_bucket()
            return []
        # THIS READ BINDS THE SESSION ID ONLY WHEN `session_only` IS ASKED
        # FOR, and an unusable DETECTED id must not gate it. No row can
        # carry such a value — every write validates it before binding — so
        # the empty answer is the correct one, and it is returned before
        # _ensure_ready() so a no-op read does no store work.
        #
        # THE EMPTY RESULT MEANS "THE ADOPTED VALUE IS UNUSABLE", NOT "THIS
        # SESSION HAS NO MEMORIES". A caller cannot tell the two apart, so
        # say it here: the distinction is real, and this is the only place
        # that can record it.
        if (
            session_only
            and self._session_id is not None
            and _unusable_identifier(self._session_id)
        ):
            return []
        # A READ MUST NOT INITIALISE AN EXISTING OR NAMED STORE (see `search`).
        if not self._schema_present():
            return []
        # Ensure memory system is ready (lazy initialization).
        self._ensure_ready_for_read()

        # NO SCHEMA DDL ON A READ: see `config.read_only_scope`.
        with read_only_scope(), db_connection() as conn:
            ensure_initialized(conn)

            session_id = self._session_id if session_only else None

            memories_data = list_memories(
                conn,
                project_id=self._read_project_scopes(conn),
                session_id=session_id,
                limit=limit
            )

            memories = []
            for memory_dict in memories_data:
                # Same confirmation as get(): the memory row decides which
                # project's file rows may appear in its file list.
                files_data = get_files_for_memory(
                    conn, memory_dict["id"], memory_dict.get("project_id")
                )
                file_paths = [f["path"] for f in files_data]
                memories.append(memory_from_db_row(memory_dict, file_paths))

            return memories

    def _sessions_recorded_here(self, bucket: str) -> Optional[set]:
        """The ids of `bucket`'s writing sessions the session census counts
        as recorded at this checkout (live record or prune ledger). None,
        with one warning, when the store or the records cannot be read: that
        is not "no sessions". The warning names the cause only; what the
        caller then left undone is the caller's to say. Never raises."""
        here: set = set()
        try:
            roots, common = self._legacy_gate_roots(self._project_identity_root)
            own = self._own_identity(common)
            store = str(self._db_path or resolve_db_path())

            def read() -> set:
                # A REPEAT STARTS EMPTY, so a moved first read adds nothing.
                here.clear()
                with _legacy_probe_context(store, None) as (connection, _reason):
                    if connection is not None:
                        _legacy_session_census(connection, bucket, roots, common, own, here_sessions=here)
                return here

            # Through the stable-read retry, as every read-only open is: an
            # immutable read beside a writer can miss rows.
            return _stable_read_only(store, read)
        except Exception as exc:  # noqa: BLE001 — sync reports, never raises
            logger.warning(
                "Could not read which sessions were recorded at this checkout (%s).",
                exc,
            )
            return None

    @_with_store_scope
    def sync(self, claude_md_root: Optional[Path] = None) -> List[str]:
        """Rebuild CLAUDE.md's Working Memory section from the store
        (`_sync`), in ONE detection pass: its reads (`list`, the
        session census) take each git answer and read scope once, as a CLI
        command's do, for a library caller too."""
        with detection_pass():
            return self._sync(claude_md_root)

    def _sync(self, claude_md_root: Optional[Path] = None) -> List[str]:
        """Rebuild CLAUDE.md's Working Memory section from the store.

        Stateless: the newest MAX_WORKING_MEMORIES records of this project
        replace whatever the section holds. Returns the ids projected, newest
        first, when the file was written; [] otherwise. `last_sync_status`
        carries the outcome as for save(); `empty` means nothing was
        projected -- no project id resolved, or the project has no records --
        and the file was not touched. One exception: when a resolved id has no
        records and this read hides a bucket of this checkout (an old
        folder-name bucket that is unproven, excluded, a case variant, an
        ambiguous match or a submodule's suppressed name, an earlier
        canonical id, or the folder's own bucket that a folder-name user
        setting hides), a section whose every entry's Memory ID names a row of
        a hidden bucket is rewritten with no entries (`wrote`), so it never
        shows what reads no longer return; a section holding an entry this
        sync may not clear (one with no Memory ID, or the id of a row no
        hidden bucket holds) is left untouched and reported as `kept`.

        Refuses (raises ProjectScopeDisagreementError, status `refused`) when
        CLAUDE_PROJECT_DIR and the session record disagree — UNLESS the caller
        declares `claude_md_root`: an explicit destination warrant is
        containment-checked downstream, so the ambient disagreement is moot
        and the warranted call proceeds.
        """
        self._last_sync_status = None
        if self._project_scope() is None:
            # REFUSE BEFORE THE QUERY, NOT AFTER IT. `list_memories` applies
            # its `project_id = ?` condition only when the id is non-None, so
            # passing None selects the newest records of EVERY project, and
            # this method would write those foreign records over this file's
            # section. An UNUSABLE detected id is folded into the same
            # answer: unresolvable, never a binding. A project with no usable
            # id has no records, so `empty` is the correct answer on its own
            # terms. The envelope's `project_id` reports the None beside it,
            # which is what makes it diagnosable.
            self._last_sync_status = SyncResult.EMPTY
            return []
        # Same fail-closed rule as save(): on an env/record disagreement the
        # rebuild would project the env-derived project's records over the
        # record-scoped file. Refuse BEFORE the query, and raise so the CLI
        # can envelope the refusal on stderr rather than report a falsy
        # outcome with the reason invisible. The status channel reports the
        # refusal FIRST, matching save() and the ambient-guard refusal class.
        #
        # THE WARRANT EXCEPTION: a caller that declares `claude_md_root` has
        # named and containment-checked the destination, so the ambient
        # disagreement is moot — the module-layer guard in working_memory
        # already exempts a declared anchor, and the public API honors the
        # same warrant rather than refusing a warranted call. save() keeps
        # the unconditional refusal: its mis-scope vector is the DB ROW,
        # which no CLAUDE.md destination warrant covers.
        if claude_md_root is None:
            disagreement = env_record_project_dir_disagreement()
            if disagreement is not None:
                self._last_sync_status = SyncResult.REFUSED
                raise ProjectScopeDisagreementError(
                    format_project_dir_disagreement(*disagreement)
                )
        # A READ MUST NOT INITIALISE AN EXISTING OR NAMED STORE: an empty store has nothing to
        # project, and `empty` is the honest outcome.
        if not self._schema_present():
            self._last_sync_status = SyncResult.EMPTY
            return []
        # THE SCOPE IS JUDGED FIRST, and handed to the list below
        # (`_ready_read_scope`), so the list is run once at the right size.
        self._ready_read_scope = self._read_project_scopes()
        # A BUCKET READ ON SESSION EVIDENCE ALONE (`included_unverified`) is
        # projected only through its rows written by a session recorded at
        # this checkout: Working Memory goes into this repository's CLAUDE.md,
        # and such a bucket can hold another same-name repository's rows,
        # which reads still return with their warning. The list is widened by
        # the bucket's size so the section still gets its full count.
        legacy = self._legacy_scope_state or {}
        unverified = legacy.get("candidate") if legacy.get("included_unverified") else None
        if unverified is None:
            records = self.list(limit=MAX_WORKING_MEMORIES)
        else:
            here = self._sessions_recorded_here(unverified)
            if here is None:
                logger.warning("Sync stopped: the Working Memory section was left as it is.")
                self._ready_read_scope = None
                self._last_sync_status = SyncResult.FAILED
                return []
            widened = self.list(limit=MAX_WORKING_MEMORIES + int(legacy.get("memory_count") or 0))
            records = [
                r for r in widened if r.project_id != unverified or r.session_id in here
            ][:MAX_WORKING_MEMORIES]
        payload = [r.to_dict() for r in records]
        # AN EARLIER CANONICAL ID OF THIS REPOSITORY (an origin renamed or
        # transferred) is not read either, so its rows' entries are as stale.
        # So are those of THE BUCKET A FOLDER-NAME USER SETTING HIDES (the
        # folder's own name, `_setting_hidden_bucket`).
        hidden = (
            hidden_legacy_buckets(self._legacy_scope_state)
            + list(getattr(self, "_earlier_canonical", None) or {})
            + list((getattr(self, "_setting_hidden_folder", None) or ())[:1])
        )
        if not payload and not hidden:
            # NOTHING HIDDEN (a fresh store, or no old bucket): the section is
            # left as it is, so a committed CLAUDE.md on a new clone keeps it.
            self._last_sync_status = SyncResult.EMPTY
            return []
        if not payload:
            # NO ROWS, AND THIS READ HIDES A BUCKET OF THIS CHECKOUT (`hidden`):
            # a section whose every entry's Memory ID names a row of a bucket
            # this read hides shows what reads no longer return, so it is
            # rewritten with none (`wrote`). A section holding an entry with
            # no id or another bucket's id (as in a committed CLAUDE.md on a
            # new clone) is left as it is and reported as `kept`. A file with
            # no section or no entry, and a refused or failed rewrite, leave
            # the file as it is too: `empty`.
            store = str(self._db_path or resolve_db_path())

            def entries_from_hidden_bucket(existing: List[str]) -> bool:
                ids = [entry_memory_id(entry) for entry in existing]
                if not ids or None in ids:
                    return False

                def read() -> Optional[set]:
                    with _legacy_probe_context(store, None) as (connection, _reason):
                        if connection is None:
                            return None
                        return {
                            row[0] for row in connection.execute(
                                "SELECT id, project_id FROM memories WHERE id IN "
                                f"({', '.join('?' * len(ids))})",
                                ids,
                            )
                            if row[1] in hidden
                        }

                # THE STABLE-READ RETRY, as every read-only open takes: this
                # answer decides whether the section is emptied.
                found = _stable_read_only(store, read)
                return found is not None and set(ids) <= found

            try:
                cleared = sync_to_claude_md(
                    None, claude_md_root=claude_md_root, entries=[],
                    clear_if=entries_from_hidden_bucket,
                )
            except AmbientSyncRefused:
                cleared = None
            except Exception as e:
                logger.warning(f"Failed to clear CLAUDE.md Working Memory: {e}")
                cleared = None
            self._last_sync_status = (
                cleared.reason
                if cleared is not None and cleared.reason in (SyncResult.WROTE, SyncResult.KEPT)
                else SyncResult.EMPTY
            )
            return []
        try:
            result = project_memories_to_claude_md(
                payload, claude_md_root=claude_md_root
            )
            self._last_sync_status = result.reason
        except AmbientSyncRefused as e:
            # Same two-handler shape as save(): the refusal is deliberate and
            # already on the structured channel, so DEBUG, not WARNING.
            self._last_sync_status = SyncResult.REFUSED
            logger.debug(f"Refused to sync to CLAUDE.md: {e}")
        except Exception as e:
            self._last_sync_status = SyncResult.FAILED
            logger.warning(f"Failed to sync to CLAUDE.md: {e}")
        if self._last_sync_status != SyncResult.WROTE:
            return []
        return [r.id for r in records]

    def _empty_status_envelope(self) -> Dict[str, Any]:
        """The zeroed status envelope for NO IDENTITY or NO SCHEMA yet.

        Both states mean "there are no records to report", and neither may
        initialise the store: the schema guard must run before
        `_ensure_ready()`, which can CREATE the schema on first use.
        """
        return {
            "project_id": self._project_id_for_envelope(),
            "session_id": self._session_id_for_envelope(),
            # PROVENANCE, ALWAYS. `id_shape` says whether the id is a
            # canonical repository id or a legacy folder name, so a reader
            # can tell at a glance which population the counts describe.
            # `override_ignored` is structured, not a warning: an
            # envelope-parsing caller never sees stderr.
            "id_shape": self._project_id_shape,
            "override_ignored": self._override_ignored,
            # STRUCTURED DECLINE REASON, beside the override it names.
            "decline_reason": self._decline_reason,
            "project_candidates": [],
            # ALWAYS PRESENT, null when no candidate exists. An
            # envelope consumer must be able to tell that a bucket was
            # dropped without reading a warning it may never see.
            "legacy_scope": copy.deepcopy(self._legacy_scope_state),
            "memory_count": 0,
            "tracked_files_count": len(self._session_files),
            "graph_stats": {
                "files": 0,
                "file_paths": 0,
                "memories": 0,
                "memory_file_links": 0,
                "file_relations": 0,
            },
            "capabilities": get_search_capabilities(),
            "embedding_catchup": get_embedding_catchup_status(),
            # The initialization outcome, including a dependency refusal
            # that is silent on stderr and empty in `failed`.
            "memory_init": get_memory_init_status(),
            # A PROCESS fact, like session_id and capabilities, and part of
            # the envelope every other status call returns. Dropping it on
            # this arm alone would change the envelope's key set.
            "db_path": str(resolve_db_path()),
        }

    @_with_store_scope
    def get_status(self) -> Dict[str, Any]:
        """
        Get status information about the memory system.

        PAYLOAD CONTRACT: the identity fields (`project_id`, `session_id`)
        and `db_path` are STRUCTURED PAYLOAD values. Each is folded to null
        when no row or address can carry it, and otherwise returned RAW so a
        caller can feed it back — the ids as a scope, the path to
        `--db-path`. Escaping them made the reported id name no rows and the
        reported path open no store. Display escaping belongs to messages,
        warnings, log lines and the AMBIGUOUS_PREFIX diagnostic, not to
        payloads. MEMORY CONTENT is raw for the same reason: the row payloads
        from `search`, `list` and `get` are data.

        Returns:
            Dictionary with database stats and capabilities.
        """
        # A READ MUST NOT INITIALISE AN EXISTING OR NAMED STORE. Checked BEFORE
        # `_ensure_ready()`, which can CREATE the schema on first use; an
        # uninitialized store has no counts to report.
        if not self._schema_present():
            # NO SCOPE READ RUNS HERE, so the record an earlier read on this
            # instance left is not this call's: a store with no schema holds
            # no bucket, which is the null record.
            self._legacy_scope_state = None
            return self._empty_status_envelope()
        # Ensure memory system is ready (lazy initialization).
        self._ensure_ready_for_read()

        # NO IDENTITY MEANS NO STATUS QUERY. Both the memory count and the graph
        # stats report WHOLE-STORE numbers when the id is None, so an unguarded
        # report would present every project's counts as this session's. The
        # guard sits AFTER _ensure_ready_for_read() (capabilities and the
        # catch-up report are process facts and stay meaningful) and BEFORE
        # db_connection(), so THIS METHOD performs no status query and opens
        # no store connection. It is NOT "no store work":
        # _ensure_ready_for_read() runs first and may do store work itself:
        # on a store that exists, the embedding catch-up for the projects
        # this read covers; on the derived route with no store yet, the
        # store's creation.
        #
        # WHAT ZERO HERE GUARANTEES: every counter in `graph_stats`.
        # All five are project-scoped — `files`, `file_paths`, `memories`,
        # `memory_file_links` and `file_relations`. `graph.get_graph_stats`
        # applies the same scope predicate to the last three as to `files`
        # and `memories`, and derives `file_paths` from the scoped rows.
        # The earlier wording here called `memory_file_links` and
        # `file_relations` "UNCONDITIONAL global counts"; that was false, and
        # a reader who trusted it would write a global-count arm (red) or
        # revert the scoping. They read 0 here only because the guard performs
        # no query — an implementation choice, not a guarantee.
        # `_project_scope()` folds an UNUSABLE detected id into the unresolved
        # answer: zeroed, not an exception, and never a binding of the raw
        # value. The ENVELOPE VALUES are computed once so BOTH arms report
        # them the same way, and each accessor FOLDS ONLY: a value no row
        # can carry becomes None, and everything else is returned RAW so the
        # caller can use it as a scope or a store address. The counters
        # below use the same raw `project_scope`.
        project_scope = self._project_scope()
        project_id = self._project_id_for_envelope()
        session_id = self._session_id_for_envelope()
        if project_scope is None:
            # NO ID RESOLVED: the counts stay zero, but the buckets the store
            # holds are still listed, this checkout's own folder-name bucket
            # among them, so stdout alone shows that rows exist.
            envelope = self._empty_status_envelope()
            bucket, census = self._declined_bucket_census()
            if bucket is not None:
                envelope["project_candidates"] = project_candidate_rows(
                    census, current_id=None, legacy_state=None, declined_legacy=bucket,
                )
            return envelope

        from .database import get_memory_count, project_bucket_counts
        from .graph import get_graph_stats

        # NO SCHEMA DDL ON A READ: see `config.read_only_scope`.
        with read_only_scope(), db_connection() as conn:
            ensure_initialized(conn)

            # THE UNION: counts report the canonical id TOGETHER with the
            # caller's legacy bucket when the gate admits it. Reporting only
            # the canonical count is how a repo with a few new rows hides two
            # thousand old ones.
            project_scopes = self._read_project_scopes(conn)
            memory_count = get_memory_count(conn, project_scopes)
            graph_stats = get_graph_stats(conn, project_scopes)
            # Every populated bucket, with the literal command that
            # moves it. This is the report a reader lands on after an empty
            # search, so it must name the remedy rather than only the counts.
            project_candidates = project_candidate_rows(
                project_bucket_counts(conn),
                current_id=self._project_scope(),
                legacy_state=self._legacy_scope_state,
                # THE SAME CENSUS `project-id show` builds, earlier ids included.
                earlier=getattr(self, "_earlier_canonical", None),
            )

        capabilities = get_search_capabilities()

        return {
            "project_id": project_id,
            "session_id": session_id,
            "id_shape": self._project_id_shape,
            "override_ignored": self._override_ignored,
            # STRUCTURED DECLINE REASON: the same field the zeroed arm and
            # `project-id show` report, so a status consumer never has to read
            # a warning it may not receive.
            "decline_reason": self._decline_reason,
            "project_candidates": project_candidates,
            "legacy_scope": copy.deepcopy(self._legacy_scope_state),
            "memory_count": memory_count,
            "tracked_files_count": len(self._session_files),
            "graph_stats": graph_stats,
            "capabilities": capabilities,
            # THE SWEEP'S REASON, SURFACED WHERE SOMEBODY READS IT. The catch-up
            # reports whether outstanding embedding work is KNOWABLE, and until
            # this key existed that answer reached no consumer: `_ensure_ready`
            # discards `ensure_memory_ready()`'s return, so every hop below
            # carried the reason correctly into a value nothing looked at.
            #
            # None means the catch-up has not run in this process. Otherwise
            # read its `status`: `ok` is "looked, found nothing", while
            # `degraded` and `error` both mean OUTSTANDING WORK IS UNKNOWN.
            # Do NOT read an absent backlog as an empty one.
            "embedding_catchup": get_embedding_catchup_status(),
            # THE INITIALIZATION OUTCOME, same reason: `_ensure_ready` discards
            # it, and a dependency refusal is silent everywhere else.
            "memory_init": get_memory_init_status(),
            # THE NON-CREATING RESOLVER, BECAUSE THIS IS A REPORT. `get_db_path`
            # creates the parent directory as a side result, so asking a
            # read-shaped method where the store is used to LEAVE A DIRECTORY
            # BEHIND. It also reported the default location while the counts
            # above came from the caller store, so the envelope disagreed with
            # itself. The scope makes this the caller store, and the resolver
            # creates nothing.
            "db_path": str(resolve_db_path())
        }


# Module-level singleton for convenience
_lock = threading.Lock()
_instance: Optional[PACTMemory] = None


def get_memory_instance(
    project_id: Optional[str] = None,
    session_id: Optional[str] = None
) -> PACTMemory:
    """
    Get the PACTMemory singleton instance.

    Args:
        project_id: Optional project ID override.
        session_id: Optional session ID override.

    Returns:
        PACTMemory instance.
    """
    global _instance
    with _lock:
        if _instance is None:
            _instance = PACTMemory(project_id, session_id)
    return _instance


def reset_memory_instance() -> None:
    """Reset the singleton instance (useful for testing)."""
    global _instance
    with _lock:
        _instance = None


# Convenience functions for simple usage
def save_memory(memory: Dict[str, Any], **kwargs) -> str:
    """Save a memory using the default instance."""
    return get_memory_instance().save(memory, **kwargs)


def search_memory(query: str, sync_to_claude: bool = True, **kwargs) -> List[MemoryObject]:
    """Search memories using the default instance."""
    return get_memory_instance().search(query, sync_to_claude=sync_to_claude, **kwargs)


def list_memories_simple(limit: int = 20) -> List[MemoryObject]:
    """List recent memories using the default instance."""
    return get_memory_instance().list(limit=limit)
