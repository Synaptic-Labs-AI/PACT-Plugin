"""
Location: pact-plugin/hooks/shared/backlog.py
Summary: WRITE side and CLI of the cross-session backlog — item mutations,
         atomic save, corrupt-file repair, batched pact-memory resolution,
         one batched tracker query for this repository, bounded per-ref REST
         calls when GraphQL is refused and for links to other github.com
         repositories, and the reconciliation that reports drift.
Used by: commands/next.md, invoked as a direct script —
         python3 {plugin_root}/hooks/shared/backlog.py <subcommand>.
         NOT a lifecycle hook: this file MUST NOT be registered in hooks.json.

THE DEPENDENCY ARROW IS ONE-WAY. This module imports backlog_store;
backlog_store imports this module never. session_init reaches only
backlog_store, so pact-memory and the tracker stay out of the session-start
import closure. An import in the other direction would undo that.

Two measured constraints govern the shape here and neither is a preference:
a subprocess per memory id measures ~9.6s median and is forbidden, so ids
resolve in-process against ONE store instance; and `gh` does not self-timeout
against an unreachable host, so every tracker call carries an explicit timeout
and results are parsed from stdout rather than gated on a return code.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple, Union
from urllib.parse import urlsplit

# Make the package-path import (`from shared.X import Y`) resolvable when this
# file runs as a direct script. In script mode Python puts this file's OWN
# directory (`hooks/shared/`) on sys.path[0], not `hooks/`, so `from shared.X`
# would raise ModuleNotFoundError and a bare `from X` fallback would import a
# sibling as a TOP-LEVEL module, breaking that sibling's own relative imports.
# Idempotent: skip when already present.
_HOOKS_DIR = str(Path(__file__).resolve().parent.parent)
if _HOOKS_DIR not in sys.path:
    sys.path.insert(0, _HOOKS_DIR)

from shared.backlog_store import (  # noqa: E402  # follows the sys.path bootstrap
    MEMORY_MAX_IDS,
    NOTE_MAX_CHARS,
    SCHEMA_VERSION,
    SETTLED,
    STATUSES,
    BacklogFileError,
    BacklogUnreadableError,
    _archived,
    _enclosing_checkout,
    _resolved,
    as_datetime,
    file_local_flags,
    read_json,
    validate,
)
from shared.paths import get_backlog_dir  # noqa: E402  # follows the bootstrap
from shared.git_helpers import loopfree_resolve  # noqa: E402  # follows the bootstrap

# Exit codes.
#
# WHEN A CODE HERE TURNS OUT TO COLLIDE, MOVE THIS TOOL'S VERDICT OFF IT — do
# not teach the caller to disambiguate some other way, and do not keep the code
# because it is still correct most of the time.
#
# CHOOSING THE REPLACEMENT: the test is NOT "is this number unused in this
# file". Ask "can any layer beneath us emit it" — the interpreter, a shell, or
# a library. Take the answer from sysexits.h's 64-78 band, which exists so a
# program can state its OWN verdict: CPython exits 0, 1, 2 and 120, shells
# reserve 126, 127 and 128+N, argparse exits 2, so a code from that band can
# only have come from code that chose it. Then state the measurement at the
# constant, as the three below do.
#
# The unused-here test is what failed all three times: 2 was free by this
# file's own accounting on each occasion, and something underneath produced it
# anyway.
_EXIT_OK = 0
# MOVED OFF 2 BECAUSE THE INTERPRETER ALSO EXITS 2 when it cannot open the
# script it was handed, which made a process that NEVER STARTED read as one
# that deliberately declined. Measured: a run from the wrong directory produced
# six failures whose messages read as considered refusals, one of them stating
# a design rationale — "unparseable=2, unreadable=2" — for a program that had
# not run. Three agents spent about an hour on four wrong hypotheses. 65 is
# EX_DATAERR, the neighbour of the _EXIT_USAGE below and the other half of the
# same distinction: 64 says the command line was malformed, 65 says the command
# line was fine and the DATA was not acceptable. That is what every refusal
# here means — nothing was written, the store is untouched, fix the input.
_EXIT_REFUSED = 65
# A SEPARATE CODE FOR UNREADABLE, because repair is the one operation that moves
# user data and it must be reachable ONLY from a file that genuinely will not
# parse. Sharing code 2 with the refusal exits made a merely NON-CONFORMING file
# — readable, renderable, fixable by editing one field — route the agent to
# repair, which renames it aside. Measured before this split: `set` on a file
# with a bad item id and `show` on an unparseable one BOTH exited 2. The
# alternative was to have the caller read the message text, which is the
# substring routing this design refuses everywhere else.
_EXIT_UNREADABLE = 3
# A MALFORMED COMMAND LINE IS NOT A REFUSAL, and sharing argparse's default 2
# with `_EXIT_REFUSED` made the two indistinguishable: a mistyped invocation
# reported as the tool declining. Measured: `--backlog-dir` placed after the
# subcommand returned 2 across five different store states, reading as five
# real refusals. 64 is EX_USAGE from sysexits.h, the BSD convention for exactly
# this; it collides with none of 0/2/3 and sits below the 126-255 range shells
# reserve for not-executable, not-found and signal deaths.
_EXIT_USAGE = 64

# One threshold serves two flags. On an `active` item, untouched past this
# means the work stalled; on an UNRANKED `planned` item it means nobody has
# ordered it. Both readings survive the one value — if a future arc needs them
# to diverge, that is the day a second constant is earned.
_STALE_AFTER = timedelta(days=14)

# On the fast path the tracker is a constant cost, not a per-item one: one
# batched round trip measures flat at roughly a third of a second from 1 ref
# to 25. The timeout is mandatory because `gh` runs to the caller's kill
# ceiling against an unreachable host rather than giving up on its own.
# It bounds each fast-path call, and it is also ONE budget for the whole ref
# check, anchored when the batched GraphQL call starts: the per-ref REST calls
# (a refused GraphQL query, or a link to another repository) get only what is
# left of it, whatever the speed of the refusal.
# The repo-slug lookup runs BEFORE that anchor, outside the budget. Its
# network-free rungs (GH_REPO, the origin remote) cost next to nothing; only
# its last rung, `gh repo view`, can cost a budget of its own.
_TRACKER_TIMEOUT_SECONDS = 5

# The only host the slug chain and the ref classifier accept. GitHub Enterprise
# and every other host fall through rather than being read as this tracker.
_GITHUB_HOST = "github.com"
# Appended to every `gh api` call. `gh api` takes its host from GH_HOST, not
# from the slug, so without this an environment with GH_HOST set would send
# github.com refs to another host and let its answers decide the verdicts.
_GH_API_HOST_ARGS = ("--hostname", _GITHUB_HOST)
# A ref that names an issue or pull request of a github.com repository, as a
# link. Owner and name are compared to this repository's slug by the callers.
# Accepted around the number: `www.`, which GitHub redirects; a pull request's
# `/files`, `/commits` or `/checks` tab; and an optional `?query` and/or
# `#fragment` tail — an issue-comment link is `.../issues/123#issuecomment-456`.
# The number is ALWAYS group 3, taken from the PATH, never from the tail.
# LINEAR TIME: every class excludes the separator that follows it, so a
# failed match never backtracks across a segment.
_GITHUB_REF_URL = re.compile(
    r"^(?:https?://)?(?:www\.)?" + re.escape(_GITHUB_HOST)
    + r"/([^/\s?#]+)/([^/\s?#]+)/(?:issues|pull)/([0-9]+)"
    r"(?:/(?:files|commits|checks))?/?(?:[?#]\S*)?\Z",
    re.IGNORECASE,
)
# A ref that starts with a URL scheme. A scheme-less link (`jira.example.com/x`)
# is recognised by `_looks_like_link` without a regex.
_URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_BARE_REF = re.compile(r"^#?([0-9]+)\Z")

# Ref bounds. A ref longer than this is refused on `add`/`set` and read as not
# a ref without any regex work, so one bad item cannot stall or crash `show`.
_REF_MAX_LENGTH = 512
# An issue number is at most 10 digits and fits GraphQL's 32-bit Int. A number
# outside it is not looked up: in the batched query it would make GraphQL
# reject the WHOLE document, so every other ref would go unresolved too.
_ISSUE_NUMBER_MAX_DIGITS = 10
_ISSUE_NUMBER_MAX = 2**31 - 1

# The per-ref REST path: used when the batched GraphQL query is refused as a
# whole, and always for links to another github.com repository. Measured in a
# cloud session: ~0.45 s per call, so 16 refs one at a time took 6.6 s (past
# the budget) and 8 workers took 1.36 s. The cap bounds the call count (one
# call per distinct issue); refs past it are reported, never silently dropped.
_REST_MAX_REFS = 25
_REST_MAX_WORKERS = 8
# The least a REST call is given even when the shared deadline is nearly spent,
# so a call that does start has time to answer. With less than this left, no
# call is started at all.
_REST_MIN_CALL_TIMEOUT = 0.5

# Reason strings a reader of `show` sees. Shared literals, so the GraphQL and
# REST paths cannot drift apart on what the same condition is called.
_REASON_NO_RESOLUTION = "no tracker resolution for this ref"
_REASON_NO_TRACKER = "no tracker configured"
_REASON_CALL_INCOMPLETE = "the tracker call did not complete"
_REASON_NOT_RESOLVED = "the tracker did not resolve this ref"
_REASON_FOREIGN_REF = "the ref points outside this repository"
_REASON_NOT_A_REF = "the ref is not an issue number or a link to this repository"
_REASON_NUMBER_RANGE = "the issue number is out of range"
_REASON_REST_CAP = f"too many refs to check over REST (cap {_REST_MAX_REFS})"

# Sentinel for "the caller explicitly asked to clear this field", which None
# cannot express here because None already means "the flag was not passed".
_CLEAR = object()

# Returned per id when the memory store could not be opened at all. Distinct
# from None, which means the store was asked and had no such record.
_UNVERIFIABLE: Dict[str, Any] = {"unverifiable": True}


class BacklogWriteError(Exception):
    """The write path cannot proceed. Raised rather than defaulted, because a
    backlog written under a wrong or empty project name is a silent data-loss
    path."""


# ---------------------------------------------------------------------------
# Store resolution — the only surface that derives a project name or path
# ---------------------------------------------------------------------------

def _memory_api():
    """Import pact-memory lazily, from the write side only.

    Kept inside a function rather than at module scope so that importing this
    module for its CLI does not pay for the store, and so the read side has no
    route to it even by accident.
    """
    scripts_parent = Path(__file__).resolve().parents[2] / "skills" / "pact-memory"
    if str(scripts_parent) not in sys.path:
        sys.path.insert(0, str(scripts_parent))
    from scripts import memory_api

    return memory_api


# One detection per process per input. Keyed by the location, the declared
# directory, the session id that selects the session record (written once at
# session start), and the detector itself, so a different input or detector
# is a fresh answer.
_PROJECT_NAMES: Dict[tuple, Optional[str]] = {}


def _memory_dir_override_error() -> type:
    """pact-memory's error for a PACT_TEST_MEMORY_DIR that names no directory,
    imported lazily as `_memory_api` is."""
    _memory_api()
    from scripts import config

    return config.MemoryDirOverrideError


def _is_memory_dir_override_error(exc: BaseException) -> bool:
    """Whether `exc` is that error. A memory package that cannot be imported
    answers False, so the exception being handled is the one that leaves."""
    try:
        return isinstance(exc, _memory_dir_override_error())
    except Exception:
        return False


def _project_name() -> Optional[str]:
    """This location's pre-change project name, detected once per input."""
    detector = _memory_api().PACTMemory.detect_project_basename
    try:
        cwd: Optional[str] = os.getcwd()
    except OSError:
        cwd = None
    key = (
        cwd,
        os.environ.get("CLAUDE_PROJECT_DIR"),
        os.environ.get("CLAUDE_CODE_SESSION_ID"),
        detector,
    )
    if key not in _PROJECT_NAMES:
        _PROJECT_NAMES[key] = detector()
    return _PROJECT_NAMES[key]


def store_path(backlog_dir: Optional[Path] = None) -> Path:
    """Absolute path of this project's backlog file.

    Raises BacklogWriteError when the project id will not resolve. A default
    slug would write a backlog nobody can find again.
    """
    # THE PRE-CHANGE FOLDER NAME, DELIBERATELY, NOT THE PROJECT ID. This value
    # is a path component, and the canonical id contains `/`: using it here
    # would nest the file as `<dir>/host/owner/repo.json` and orphan every
    # existing `<basename>.json` with no recovery path. It is the pre-change
    # value, including where the pre-change resolver refused, so this writer
    # refuses in exactly the states it always did. Do not "fix" this to the
    # canonical detector. So the file name and the project_path stored in it
    # can name different folders: project_path is the identity root, which a
    # linked worktree of a bare repository, a `--separate-git-dir` checkout or
    # worktree, and a submodule key on themselves, while the file keeps the
    # pre-change name: that of the folder holding their git directory. The
    # memory store names a worktree of a bare repository by the bare
    # directory's name less one trailing `.git` (`repos/a.git` gives `a`),
    # and by the holding folder's name, this file's name too, only when what
    # is left is empty, starts with a dot or is refused as an id
    # (`proj/.bare` gives `proj` in both). The store's name is not used
    # here, so worktrees of two bare repositories kept in one folder
    # (`repos/a.git`, `repos/b.git`) share `repos.json`, as they always did.
    project = _project_name()
    if not project:
        raise BacklogWriteError(
            "project id did not resolve, so there is no name to write under. "
            "Nothing was written. Run from inside the project directory, or set "
            "CLAUDE_PROJECT_DIR."
        )
    root = get_backlog_dir() if backlog_dir is None else backlog_dir
    return root / f"{project}.json"


def project_root() -> Path:
    """The path a backlog stores as project_path, resolved in this order:

    1. Git resolves a MAIN repo root from CLAUDE_PROJECT_DIR: that root. A
       repo root, a subdirectory below one and a linked worktree all
       normalise to the same main root, which is what puts every checkout of
       this project in one place: the read path is deliberately git-free and
       cannot perform this resolution itself, so the writer does it and
       records the result.
    2. Git resolves nothing, CLAUDE_PROJECT_DIR names an existing directory,
       and no `.git` sits at or above it: that directory, resolved. This is
       a workspace umbrella — a directory whose children are separate
       repositories, itself under no `.git` — and it is a stable project key
       in its own right.
    3. Otherwise refuse: the variable is unset, names no directory, or names
       a directory inside a checkout whose main root did not resolve, or one
       git answers for with no root (a bare repository, or a directory inside
       one). That
       refusal names the memory skill's root check and its cause when the
       check refused the directory, and gives that cause's remedy. Writing
       under a checkout git failed to resolve would key a second backlog on a
       subdirectory or worktree that every git-present session keys on the
       main root; a default would write a backlog nobody can find.

    ANCHORED ON CLAUDE_PROJECT_DIR, NOT THE PROCESS CWD. Unanchored, a write run
    from another repository resolved THAT repo's root, so `checkout_roots()`
    stored the other project's worktrees into this project's backlog — after
    which this project's sessions stop matching their own file and the other
    project's sessions can claim it. That is the cross-project bleed the
    disambiguator exists to prevent, arriving through the writer. Every input
    this function ACCEPTS is one `_detect_project_id` names from the same
    resolved directory, so the stored name and the stored paths agree; the
    inputs on which the two would diverge are the ones this function refuses,
    and a refusal writes nothing.

    TWO SESSION-RECORD RULES SIT AROUND THAT ANCHOR, both reached through the
    existing `_memory_api()` channel (no new import direction):

    - DISAGREEMENT REFUSES. When CLAUDE_PROJECT_DIR and the session record are
      both present and name different directories, the write fails closed,
      naming both values and the remedy. Reads stay liberal (env wins); a
      write under a disagreed scope is the silent mis-scope this family of
      issues pays for.
    - ABSENCE ANCHORS ON THE RECORD. When CLAUDE_PROJECT_DIR is unset, the
      recorded project_dir stands in for it below, so an umbrella session
      whose env var never arrived still resolves the session's own scope
      instead of refusing. The refusal itself is unchanged — it stays the
      guard for shells with no session behind them (cron, manual CLI).
    """
    return _root_and_common_dir()[0]


def _project_anchor() -> Tuple[Optional[str], str, Optional[Path]]:
    """The declared project directory (None when nothing declares one), the
    name of where it came from, and the common dir git gives for it (None
    for an umbrella directory that no repository holds). Raises
    BacklogWriteError when the environment and the session record name
    different directories."""
    memory_api = _memory_api()
    disagreement = memory_api.env_record_project_dir_disagreement()
    if disagreement is not None:
        raise BacklogWriteError(
            memory_api.format_project_dir_disagreement(*disagreement)
        )
    env_dir = os.environ.get("CLAUDE_PROJECT_DIR")
    record_dir = "" if env_dir else memory_api.get_project_dir_from_session_record()
    # `source` names where the anchor came from so a refusal of it
    # (`_root_and_common_dir`) never attributes a recorded value to the
    # (unset) variable, or vice versa.
    project_dir = env_dir or record_dir or None
    source = "CLAUDE_PROJECT_DIR" if env_dir else "the session record's project_dir"
    return project_dir, source, memory_api.main_repo_common_dir(project_dir)


# `_root_and_common_dir`'s default for `listing`: the caller read no
# worktree listing, so the root's redirect check asks git itself.
_LISTING_NOT_READ: Any = object()


def _root_and_common_dir(
    anchor: Optional[tuple] = None, listing: Any = _LISTING_NOT_READ
) -> Tuple[Path, Optional[Path]]:
    """`project_root()` and the repository's common dir git gave for it, or
    None for an umbrella directory that no repository holds. One
    `--git-common-dir` answer serves both, so `checkout_roots()` lists the
    same repository the root came from and asks git for it once.

    `anchor`, `_project_anchor()`'s answer, and `listing`, the worktree
    listing of its common dir, when the caller already holds them, are used
    instead of asking again: a linked worktree's root is checked against
    that same listing, and so is a refusal's root check.

    Raises BacklogWriteError when no root resolves. For a directory inside a
    checkout, or one git answers for with no root, the refusal names the
    memory skill's root check, its cause and its remedy when that check
    refused the directory (`root_check_refusal`), and otherwise that git
    gave no root for it."""
    memory_api = _memory_api()
    project_dir, source, common = anchor if anchor is not None else _project_anchor()
    root = (
        memory_api.main_repo_root(
            project_dir, common=common,
            listing=memory_api.project_identity.LISTING_UNASKED if listing is _LISTING_NOT_READ else listing,
        )
        if common is not None else None
    )
    if root is not None:
        return root, common
    if not project_dir and common is not None:
        # Nothing declared, but the working directory is in a repository git
        # gives no root for (a bare one, say): the root check judges it as it
        # judges a declared directory, so the refusal names that check's
        # cause and remedy rather than advising CLAUDE_PROJECT_DIR.
        cwd = memory_api.cwd_or_none()
        if cwd is not None:
            project_dir, source = str(cwd), "the working directory"
    if project_dir and Path(project_dir).is_dir():
        # _resolved never raises: an unresolvable directory falls back to its
        # unresolved path, the same fallback the detector takes for the name.
        resolved = _resolved(Path(project_dir))
        enclosing = _enclosing_checkout(resolved)
        # AN UMBRELLA ONLY WHERE NO CHECKOUT ENCLOSES IT AND GIT GIVES NO
        # COMMON DIR. A bare repository, or a directory inside one, can have
        # no `.git` above it, but git still gives its common dir, so it is no
        # umbrella and the memory skill declines it below. Inside a checkout
        # it has that checkout's `.git` above it as well.
        if enclosing is None and common is None:
            return resolved, None
        # Say what the memory skill's root check observed, with its own
        # remedy, rather than advising a variable that already names this
        # directory.
        refusal = memory_api.root_check_refusal(
            Path(project_dir), common,
            listing=memory_api.project_identity.LISTING_UNASKED if listing is _LISTING_NOT_READ else listing,
        )
        if refusal is not None:
            cause, remedy = refusal
            raise BacklogWriteError(
                f"the main repository root did not resolve: the memory skill's "
                f"root check refused {source}={project_dir!r}, because {cause}. "
                f"Nothing was written.{f' {remedy}' if remedy else ''}"
            )
        inside = (
            f", which sits inside the checkout at {str(enclosing)!r}"
            if enclosing is not None else ""
        )
        raise BacklogWriteError(
            f"the main repository root did not resolve: git gave no root for "
            f"{source}={project_dir!r}{inside}. Nothing was written. `git "
            f"rev-parse --show-toplevel` run in that directory prints git's "
            f"own reason."
        )
    elif project_dir:
        why = f"{source}={project_dir!r} does not name an existing directory"
    else:
        why = "CLAUDE_PROJECT_DIR is unset"
    raise BacklogWriteError(
        f"the main repository root did not resolve and {why}, so project_path "
        f"would be wrong or empty. Nothing was written. Set CLAUDE_PROJECT_DIR "
        f"to the project directory; a directory with no repository of its own "
        f"or above it is accepted."
    )


def checkout_roots(recorded: Any = None) -> List[str]:
    """Every checkout of this project — the main one and each worktree — as
    absolute resolved paths. NEVER empty and never absent.

    This is what the read path matches against, so a wrong entry would claim
    another project's session. A missing entry costs that checkout a loud
    resolution failure UNLESS it sits inside a checkout that IS recorded, in
    which case the read path's enclosing-checkout rung still matches it. The
    project root is always one of them. With it come the listed worktrees
    whose `.git` and admin entry name each other, and every listed worktree
    whose folder is absent (a drive not mounted now, or a folder moved or
    deleted), but only when the root is the checkout git lists first or git
    lists the git dir there. The root is the only one, plus any carried root
    below, when git gives no listing, the listing read raises, git prints a
    listing that cannot be read whole or holds no record once its unusable
    paths are dropped, git lists another checkout first, or a path will not
    resolve: it is always right about at least itself. That holds where the
    root does not rest on the listing. From a linked worktree it does: the
    memory skill's redirect check confirms the worktree in that same
    listing, so a listing that does not show it (none, a read that raises,
    one that cannot be read whole, or one with no record left) refuses the
    write with BacklogWriteError, naming the check's cause.

    `recorded`, the roots the backlog file already holds, carries forward
    each one whose `.git` file names this repository's common dir. That is
    the main checkout of a `--separate-git-dir` repository: git lists its
    git dir in its place, so a write from one of its linked worktrees finds
    no other evidence of it. It also carries each one whose `.git` is a
    directory, not a link, that resolves to the common dir: that directory
    is the repository's git dir, so the root is its own main checkout, which
    a write from a folder whose `.git` file names that directory (git's own
    `git init --separate-git-dir=<checkout>/.git` layout among them) finds
    no other evidence of either. Each is checked again on every write; any
    other recorded root is dropped. With no common dir (git is absent, or no
    repository holds the root) there is nothing to check a recorded root
    against, so none is carried and the root is the only one.

    Deliberately NOT merged with _branch_and_worktree_names, which reads the
    same listing with the same reader: that caller reduces each `worktree`
    line to a BASENAME for substring matching, this one keeps whole paths
    by the rules above — opposite ends of the same string, so one helper
    serving both still needs a mode flag.
    """
    # ONLY TWO-WAY-LINKED worktrees, as the memory skill's read gate keeps
    # them (`project_identity.verified_worktree_roots`): a listed path is what this
    # repository's admin entries claim, and a path cut at a newline or a
    # delivered `.git` can name another repository's checkout. A listing git
    # did not give, or one that cannot be read whole, adds no listed root.
    # The project root is always the first, unresolved when its path will
    # not resolve, and then only carried roots follow it.
    # A listed worktree whose folder is absent is kept too (on a drive not
    # mounted now; git before 2.31 cannot say whether it is locked): a
    # session there after the drive returns matches before any write records
    # it again, and an absent folder names no other repository's checkout.
    # The listed worktrees join only when the root is the checkout git lists
    # first, git lists the git dir there because it cannot name the main
    # checkout (a `--separate-git-dir` or `core.worktree` repository), or git
    # lists there the folder whose `.git` is the git dir. A folder whose
    # `.git` file names another folder's `.git` directory, as `git init
    # --separate-git-dir=<folder>/.git` makes it, shares that git dir, so it
    # carries the worktrees git lists for it; a hand-written `.git` file of
    # that shape reads the same and is listed adversarial-only.
    #
    # THE MEMORY STORE DECLINES THAT SHAPE AND THE BACKLOG TAKES IT, ON
    # PURPOSE. A memory bucket holds one repository's rows, so the store
    # binds none for a `.git` file git does not list as that repository's
    # worktree. The backlog file holds no memory rows, only the project's
    # to-do items, and its key is the folder holding the git dir whatever
    # the checkout: the folder and the checkout whose git dir it names are
    # one project to the backlog, as git's own `--separate-git-dir` makes
    # them.
    memory_api = _memory_api()
    # ONE LISTING PER LOOKUP: read here and handed to the root's redirect
    # check, which a linked worktree runs on the same `--git-dir` listing.
    # Read through the command's detection pass (`main`), so it is the
    # listing the memory skill's guard read; a read that raises gives no
    # listing, as a git that failed does.
    anchor = _project_anchor()
    records = (
        memory_api.project_identity.listed_worktree_records(None, git_dir=Path(anchor[2]))
        if anchor[2] is not None else None
    )
    root, common = _root_and_common_dir(anchor, records)
    try:
        if common is None:
            records = None
        if not isinstance(records, list) or not _lists_first(records, root, common):
            roots = [str(loopfree_resolve(root))]
        else:
            roots = [str(path) for path in memory_api.project_identity.verified_worktree_roots(root, common, records)]
            for record in records[1:]:
                path = record[0][len("worktree "):]
                if not os.path.lexists(path):
                    roots.append(str(loopfree_resolve(path)))
    except (OSError, RuntimeError, ValueError):
        roots = [str(root)]
    if common is not None and isinstance(recorded, list):
        # Stored resolved, as every other root is: a checkout recorded
        # through a linked path is the same checkout, listed once.
        roots += [str(_resolved(Path(r))) for r in recorded if _names_common_dir(r, common)]
    return list(dict.fromkeys(roots))


def _lists_first(records: List[List[str]], root: Any, common: Optional[Path]) -> bool:
    """Whether git's listing `records` puts first `root`, the git dir
    `common` (git cannot name the main checkout), or the folder whose `.git`
    is `common` (where git lists the main worktree of a git dir named
    `.git`, `git init --separate-git-dir=<folder>/.git` included): only then
    are the listed worktrees `root`'s. An empty listing (its first record
    was dropped) puts nothing first. Raises what `Path.resolve` raises."""
    if common is None or not records:
        return False
    first = loopfree_resolve(records[0][0][len("worktree "):])
    common_path = loopfree_resolve(common)
    listed_main = [common_path.parent] if common_path.name == ".git" else []
    return first in (loopfree_resolve(root), common_path, *listed_main)


def _names_common_dir(checkout: Any, common: Path) -> bool:
    """Whether `checkout`, an absolute path, holds a `.git` file whose
    `gitdir:` resolves to `common`, or a `.git` directory, not a link, that
    resolves to `common`: that directory IS the repository's git dir, so
    the checkout is its main checkout. Never raises."""
    if not isinstance(checkout, str) or not os.path.isabs(checkout):
        return False
    identity = _memory_api().project_identity
    dot_git = Path(checkout) / ".git"
    try:
        if dot_git.is_dir() and not dot_git.is_symlink():
            return loopfree_resolve(dot_git) == loopfree_resolve(common)
        text = identity.read_git_file(dot_git)
        target = identity.gitfile_target(text) if text is not None else None
        if target is None:
            return False
        return loopfree_resolve(Path(checkout) / target) == loopfree_resolve(common)
    except (OSError, RuntimeError, ValueError):
        return False


# Key under which load_or_create stashes the bytes it read, so save() can
# refuse a write that would discard somebody else's. Carried ON THE LOADED
# DOCUMENT rather than in a path-keyed cache: two loads of one path in one
# process are two independent baselines, and a shared cache lets a later load
# overwrite an earlier one's — measured, and it let the lost update straight
# through. save() pops it before writing, so it never reaches the file.
# CONTENT, not `updated`: that field is whole-second (`_now_iso`) and two
# consecutive calls in one process return the byte-identical string, so a
# guard keyed on it would be coarser than the interval between the events it
# guards and would pass most reliably in exactly the case it exists to catch.
_BASELINE_KEY = "__baseline_bytes__"
_UNSET = object()


def _bytes_now(path: Path) -> Optional[bytes]:
    """The file's current bytes, or None when it is not readable as a file."""
    try:
        return path.read_bytes()
    except OSError:
        return None


def load_or_create(path: Path) -> Dict[str, Any]:
    """Load this project's backlog, or build an empty one in memory.

    An absent file is normal and yields a fresh document. An UNPARSEABLE file
    raises, which the CLI turns into a repair offer.

    A file that parses but does NOT CONFORM does not raise, and that asymmetry
    is deliberate. The read path already renders a non-conforming file rather
    than suppressing it, so raising here would let a backlog the user just saw
    at session start be renamed off the read path by the repair route — the two
    sides disagreeing about whether one file is usable. The schema problems are
    surfaced as flags instead, and save() still refuses to write while any
    remain, so nothing invalid is persisted and nothing readable is moved aside.
    """
    if path.exists():
        baseline = _bytes_now(path)
        data = read_json(path)
        data[_BASELINE_KEY] = baseline
        return data
    return {
        _BASELINE_KEY: None,
        "version": SCHEMA_VERSION,
        "project": path.stem,
        # project_path stays a SIBLING of roots, not roots[0]: three consumers
        # need the project root specifically (_plan_flags, the _abandoned_flags
        # git -C, and rename detection), and roots[0] would tie them to
        # porcelain ordering.
        "project_path": str(project_root()),
        "roots": checkout_roots(),
        "updated": _now_iso(),
        "items": [],
    }


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------

def save(data: Dict[str, Any], path: Path) -> List[str]:
    """Validate, then write atomically. Returns the problem list UNWRITTEN.

    A non-empty return means nothing was written and the caller must fix the
    data. There is no truncation anywhere in this module — an over-long note is
    refused, never shortened, because silently shortening one would lose the
    intent the note exists to carry.
    """
    # roots is refreshed on EVERY write, before validation, so a checkout added
    # since the last write is recorded by the next one. That is what makes the
    # read path's exact-membership rule self-healing: its loud message names
    # /PACT:next, and /PACT:next writes.
    data["roots"] = checkout_roots(data.get("roots"))
    problems = validate(data)
    if problems:
        return problems
    # Compare-and-swap, immediately before the write. Reproduced without it:
    # two load_or_create calls before either save, both returned ok, one write
    # silently won and the other writer's item reverted with no error. Refused
    # through the existing problem-list shape, so no new raise site.
    # THE POP IS ON THE SUCCESS PATH ONLY. Popping inside the condition ran it
    # on the refusal too, handing the rejected document back with no baseline —
    # so a caller that retried the same object wrote unguarded and destroyed the
    # other writer's change one retry later. Measured. `_UNSET` rather than
    # `.get()` because a legitimately-empty baseline is falsy.
    baseline = data.get(_BASELINE_KEY, _UNSET)
    if baseline is not _UNSET and _bytes_now(path) != baseline:
        return [
            f"{path} changed since it was read, so writing would discard the "
            f"other change. Nothing was written. Re-run the command; do NOT "
            f"reapply your change to the copy you are holding, which is now "
            f"stale."
        ]
    data.pop(_BASELINE_KEY, None)

    data["updated"] = _now_iso()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, sort_keys=False)
            stream.write("\n")
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise
    return []


def repair(path: Path, force: bool = False) -> Tuple[Path, str]:
    """Move a CORRUPT backlog aside and report where it went.

    REFUSES A FILE IT CAN READ unless `force`, and equally refuses one whose
    BYTES it cannot read, where corruption is undetermined rather than ruled
    out. Repair is the one operation here that moves the user's data, and
    nothing in the code used to stop it moving a perfectly good backlog — only
    the command file's prose and an agent's compliance with it. The condition
    for the readable refusal is whether `read_json` succeeds, which is
    exactly the corruption line: a dict has a key space and can be interrogated,
    so it is non-conforming at worst; an array or a truncated file cannot be
    asked anything and is corrupt. A non-conforming file therefore needs the
    override too, and that is correct — the override IS the deliberate-archive
    path, not an escape hatch for a rule that got in the way.

    The guard is HERE rather than in the CLI handler because a call-site guard
    leaves this function able to move a readable file for the next caller.

    Renamed, never overwritten and never deleted: destroying a corrupt file to
    fix corruption would eat this design's own thesis, and the moved-aside copy
    is what makes a wrong rebuild recoverable. The READ path never does this —
    it runs at every session start, so a rename there would leave one
    moved-aside copy per session.
    """
    # The probe runs under --force too. Unforced it decides whether to refuse;
    # FORCED it decides what the success message may claim, because a move is
    # not a rescue when we could not read the bytes in the first place.
    caveat = ""
    try:
        read_json(path)
    except BacklogUnreadableError as exc:
        # COULD NOT READ THE BYTES, so corruption is undetermined and we
        # must not move the file. A permission bit or a directory at the
        # path is not a broken backlog.
        if not force:
            raise BacklogWriteError(
                f"{path} {exc.problem}, so whether it is corrupt is unknown. "
                f"Nothing was moved. Pass --force to rename it aside anyway — "
                f"it is kept, not deleted."
            ) from exc
        caveat = (
            f" It was NOT made readable: it {exc.problem}, and that still "
            f"applies to the copy."
        )
    except BacklogFileError:
        pass              # read it, and it is not a backlog — repair's case
    else:
        if not force:
            raise BacklogWriteError(
                f"{path} is readable, so it is not corrupt. Nothing was moved. "
                f"Pass --force to rename it aside anyway — it is kept, not deleted."
            )

    # The moved-aside name deliberately DROPS the .json suffix. The read path
    # globs *.json across the whole store directory and reads every match, so a
    # corrupt file kept under .json would be picked up again at the next
    # session start and the loud state would survive its own repair.
    # MICROSECONDS, not seconds. Path.rename OVERWRITES its destination on
    # POSIX (measured — it does not raise), so two repairs inside one second
    # destroyed the first moved-aside copy: the very copy this function exists
    # to preserve. Microsecond granularity keeps the names sortable while making
    # a collision need two repairs in the same microsecond.
    aside = path.with_name(
        f"{path.stem}.corrupt-{datetime.now(timezone.utc):%Y%m%dT%H%M%S.%fZ}.bak"
    )
    path.rename(aside)
    return aside, f"moved the backlog aside to {aside}.{caveat}"


def _items(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The item dicts, or an empty list. THE ONLY way this module reads them.

    `data` reaches here from a file that PARSED but need not CONFORM, since the
    read-anyway change stopped a schema problem raising. So `items` can be a
    truthy non-iterable, and iterating one raises TypeError — not a
    BacklogFileError, so it crashes the CLI instead of reporting. Two of the
    four call sites carried this guard and two did not; one accessor means a
    fifth cannot be added without it.
    """
    items = data.get("items")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def new_item_id(data: Dict[str, Any]) -> str:
    """Four hex characters, unique within this file. The taken set spans BOTH
    lists: an id retired to the archive stays taken, so no live item is ever
    minted an id a relation could resolve to the wrong record."""
    taken = {item.get("id") for item in _items(data) + _archived(data)}
    while True:
        candidate = secrets.token_hex(2)
        if candidate not in taken:
            return candidate


def add_item(data: Dict[str, Any], title: str, **fields: Any) -> Dict[str, Any]:
    """Append a new item. Unset fields keep their empty defaults so every item
    has the same shape.

    REFUSES rather than repairs when `items` is present and not a list. The
    file parses but does not conform, and `_items()` — which every READER here
    routes through — does not fit: it returns a filtered COPY, and appending to
    a copy writes nothing. Coercing `data["items"]` to a clean list instead
    would silently discard whatever was there and then pass validate(), turning
    a refusal the user can act on into an unannounced overwrite of their file.
    """
    # `"items" in data`, NOT `data.get("items") is not None`. The clause only
    # needs to permit an ABSENT key, which setdefault then creates — but
    # `.get()` collapses absent and JSON `null` into the same None, so the
    # clause that permitted absence also permitted null, and `setdefault` then
    # returned None for `.append` to raise on. Membership separates the two
    # where `.get()` cannot: absence is legitimate, an explicit null is a
    # non-conforming value and validate() reports it as one.
    if "items" in data and not isinstance(data["items"], list):
        items = data["items"]
        raise BacklogWriteError(
            f"items is {type(items).__name__}, expected a list. The backlog "
            f"does not conform and nothing was written — run `show` to see "
            f"every schema problem."
        )
    today = _now_iso()[:10]
    item: Dict[str, Any] = {
        "id": new_item_id(data),
        "title": title,
        "status": "planned",
        "rank": None,
        "blocked_by": [],
        "batch_with": [],
        "exclusive_with": [],
        "ref": None,
        "plan": None,
        "memory": [],
        "note": None,
        "added": today,
        "touched": today,
    }
    _apply_fields(item, fields)
    data.setdefault("items", []).append(item)  # items is a list by the guard
    return item


def _apply_fields(item: Dict[str, Any], fields: Dict[str, Any]) -> None:
    """Apply passed fields to an item. THE ONLY place the three-way distinction
    lives: None means the flag was not passed and the field is left alone,
    _CLEAR means the caller asked to clear it, anything else is a value.

    Both callers route through here so the two cannot disagree about what an
    unpassed flag means — they each carried their own copy of the None filter
    before, and the copy is what made `--ref none` silently inert.
    """
    for key, value in fields.items():
        if value is None:
            continue
        item[key] = None if value is _CLEAR else value


def find_item(data: Dict[str, Any], item_id: str) -> Optional[Dict[str, Any]]:
    for item in _items(data):
        if item.get("id") == item_id:
            return item
    return None


def update_item(item: Dict[str, Any], **fields: Any) -> None:
    """Apply the named fields and stamp `touched`. Validation happens in
    save(), so a rejected change never reaches the file."""
    _apply_fields(item, fields)
    item["touched"] = _now_iso()[:10]


def archive_items(data: Dict[str, Any], item_ids: Sequence[str]) -> List[Dict[str, Any]]:
    """Move settled items from `items` to `archive`, ALL-OR-NOTHING.

    Every id is checked BEFORE anything moves: an unknown id, an
    already-archived id (the two are distinguished — one was a valid command
    yesterday) or a non-settled item refuses the WHOLE command with nothing
    written, so a multi-id invocation never half-moves. Item fields are
    untouched — no `touched` stamp: archival is a relocation, not an edit, and
    falsifying "last meaningful touch" buys nothing (no settled consumer reads
    it). There is no unarchive verb: nothing asks for a route back, and `set`
    on an archived id is refused by name rather than reaching save.
    """
    by_id = {item.get("id"): item for item in _items(data)}
    archived_ids = {item.get("id") for item in _archived(data)}
    # Same membership-not-`.get()` distinction add_item draws on `items`: an
    # ABSENT archive is created by setdefault below, but a PRESENT non-list one
    # would reach `.extend` and raise AttributeError — a traceback where the
    # design is a named refusal. Checked at ENTRY so the structural problem is
    # named before any id lookup, the add_item ordering.
    if "archive" in data and not isinstance(data["archive"], list):
        archive = data["archive"]
        raise BacklogWriteError(
            f"archive is {type(archive).__name__}, expected a list. The backlog "
            f"does not conform and nothing was written — run `show` to see "
            f"every schema problem."
        )
    moving = []
    seen = set()
    for item_id in item_ids:
        if item_id in seen:
            continue
        seen.add(item_id)
        item = by_id.get(item_id)
        if item is None:
            if item_id in archived_ids:
                raise BacklogWriteError(
                    f"item {item_id!r} is already archived. Nothing was written."
                )
            raise BacklogWriteError(
                f"no item with id {item_id!r}. Nothing was written."
            )
        status = item.get("status")
        if status not in SETTLED:
            raise BacklogWriteError(
                f"item {item_id!r} is {status!r} — the archive holds settled "
                f"items only; settle it first with set --status done|dropped. "
                f"Nothing was written."
            )
        moving.append(item)
    # Reaching the mutation at all means every id resolved to a live settled
    # item, which means `items` IS a list — a non-list would have emptied
    # `by_id` and refused the first id.
    if moving:
        moving_ids = {item.get("id") for item in moving}
        # The isinstance guard PRESERVES non-dict entries rather than dropping
        # them: `.get` on one raises AttributeError, and filtering it OUT of the
        # rebuilt list would remove the very entry save()'s validate() names —
        # turning a refusal into a silent discard.
        data["items"] = [
            item
            for item in data["items"]
            if not isinstance(item, dict) or item.get("id") not in moving_ids
        ]
        data.setdefault("archive", []).extend(moving)
    return moving


# ---------------------------------------------------------------------------
# Resolution — pact-memory in-process, the tracker in one batched call
# ---------------------------------------------------------------------------

def resolve_memory_ids(
    ids: Sequence[str], store: Any = None
) -> Dict[str, Optional[Dict[str, Any]]]:
    """One store instance, N lookups. A None VALUE means unresolvable, and
    _UNVERIFIABLE means the store could not be opened to ask at all.

    THOSE TWO ARE DIFFERENT ANSWERS AND MUST NOT COLLAPSE. An unopenable store
    once made every linked id report as deleted — an inability to CHECK
    presented as a definite negative, which is the same conflation the tracker
    path already refuses by giving `unverifiable` its own state. The memory
    path now matches it rather than inventing a third pattern.

    Returning a value per id rather than omitting the key is what lets a caller
    tell "resolved to nothing" from "never asked".

    `store` is a testing seam: pass an opened store to exercise the lookup
    without reaching the real one. None opens the real store.

    Resolution goes through `get <id>`, never a search. A stored id resolves
    across project scope where a search cannot, and resolving a known id set is
    not a search, so this satisfies the prohibition rather than skirting it.
    """
    # UNVERIFIABLE IS THE DEFAULT, and that is the whole fix rather than a
    # style choice. Starting at None made "we never found out" indistinguishable
    # from "we asked and there is no such record", so every path that failed to
    # get an answer — an unopenable store, a lookup that raised, a future early
    # return — silently reported the records as DELETED. Starting here means
    # only a real answer overwrites it, and any new non-answer path inherits the
    # honest value for free.
    resolved: Dict[str, Optional[Dict[str, Any]]] = {
        identifier: _UNVERIFIABLE for identifier in ids
    }
    if not ids:
        return resolved

    if store is None:
        try:
            store = _memory_api().get_memory_instance()
        except Exception:
            return resolved

    # ponytail: N sequential gets against one open store. The measured cost was
    # process spawn, and that is already gone; push the id set into one query
    # only if a real backlog ever makes this the bottleneck.
    for identifier in ids:
        try:
            record = store.get(identifier)
        except Exception:
            # A store that opens and then fails on a lookup — missing, locked
            # or corrupt database — is still an inability to CHECK. Stop: the
            # remaining ids would fail the same way and give the same answer N
            # times, and they already hold it.
            break
        resolved[identifier] = (
            None
            if record is None
            else {
                "id": getattr(record, "id", identifier),
                "updated_at": _as_text(getattr(record, "updated_at", None)),
            }
        )
    return resolved


def resolve_refs(
    refs: Sequence[str], *, project_path: Any = None
) -> Dict[str, Dict[str, Any]]:
    """Resolve every ref against the tracker it names.

    THE FAST PATH IS ONE BATCHED QUERY for every ref to THIS repository —
    never a call per ref. Per-ref REST calls (`_resolve_refs_rest`) are used
    only for what that query cannot answer: every ref, when the query is
    refused AS A WHOLE (GraphQL blocked, as in Claude Code cloud sessions),
    and a github.com link to ANOTHER repository, which is looked up in that
    repository. Both share a cap and ONE deadline, created here before the
    GraphQL call, so the check itself costs at most one budget plus one REST
    call's floor. The repo-slug lookup runs before that anchor: its
    network-free rungs are near-instant, and only its last rung, `gh repo
    view`, can cost a budget of its own on top.

    With NO slug for this project, a github.com link with a valid owner and
    name is still checked in the repository it names — the link alone says
    which one. Every other ref that is not opaque — a bare number, which
    needs this repository's slug, another host's link, an invalid-slug link,
    a non-ref string, an out-of-range number — reads `no tracker configured`;
    an opaque ref (a Linear key, free text) keeps its default reason.

    Every entry comes back with a `state` of `done`, `abandoned`, `closed`,
    `open` or `unverifiable`. Unverifiable covers a ref no tracker here can
    address (another host's link, a string that is no ref), an out-of-range
    number, a ref that does not exist, an absent `gh`, and an unreachable host
    — the caller reports it as such rather than as a clean pass.

    `project_path` anchors the `origin` remote read on this project.
    """
    outcome: Dict[str, Dict[str, Any]] = {
        ref: {"state": "unverifiable", "reason": _REASON_NO_RESOLUTION}
        for ref in refs
    }
    classified = {ref: _classify_ref(ref) for ref in refs}
    candidates = {ref: kind for ref, kind in classified.items()
                  if kind.kind != _KIND_OPAQUE}
    if not candidates:
        return outcome

    repo = _repo_slug(project_path)
    own: Dict[str, int] = {}
    rest_targets: Dict[str, Tuple[str, str, int]] = {}
    for ref, kind in candidates.items():
        target = _ref_target(kind, repo)
        if isinstance(target, str):
            outcome[ref] = {"state": "unverifiable", "reason": target}
        elif repo is not None and target[:2] == repo:
            own[ref] = target[2]
        else:
            rest_targets[ref] = target

    deadline = time.monotonic() + _TRACKER_TIMEOUT_SECONDS
    if own and repo is not None:
        fast = _resolve_refs_graphql(repo[0], repo[1], own)
        if fast is None:
            rest_targets.update({ref: (*repo, number) for ref, number in own.items()})
        else:
            outcome.update(fast)
    if rest_targets:
        outcome.update(_resolve_refs_rest(rest_targets, deadline=deadline, primary=repo))
    return outcome


def _ref_target(
    kind: _RefKind, repo: Optional[Tuple[str, str]]
) -> Union[str, Tuple[str, str, int]]:
    """Where one classified ref is looked up: `(owner, name, number)`, or the
    unverifiable reason (a str) when it cannot be looked up at all.

    A bare number and a link to THIS repository (`_same_repo`) get this
    repository's slug `repo`, so the caller can tell them from a link to
    another github.com repository, which keeps its own owner and name — but
    only when they pass `_valid_slug`, because they become a REST path.
    With no `repo` (None), only such a link can be looked up; every other ref
    reads `no tracker configured`. Anything else carries its reason.
    """
    if repo is not None and _same_repo(kind, *repo):
        return (*repo, kind.number)
    if kind.kind == _KIND_GITHUB and _valid_slug(kind.owner, kind.name):
        return (kind.owner, kind.name, kind.number)
    if repo is None:
        return _REASON_NO_TRACKER
    if kind.kind == _KIND_GITHUB:
        return _REASON_FOREIGN_REF
    return {
        _KIND_LINK: _REASON_FOREIGN_REF,
        _KIND_OUT_OF_RANGE: _REASON_NUMBER_RANGE,
    }.get(kind.kind, _REASON_NOT_A_REF)


def _resolve_refs_graphql(
    owner: str, name: str, addressable: Dict[str, int]
) -> Optional[Dict[str, Dict[str, Any]]]:
    """The fast path: ONE batched GraphQL query for refs to THIS repository.

    Returns None when the query is refused AS A WHOLE (`_graphql_request_failed`),
    so the caller can fall back to REST. Otherwise returns an entry only for
    refs it could speak to; the caller's default covers the rest.

    STDOUT IS THE RESULT, NOT THE RETURN CODE. `gh api graphql` exits 1 on
    PARTIAL success with every field that did resolve present on stdout, so a
    return-code gate would discard good resolutions and report a blanket
    tracker outage where per-ref `unverifiable` is required.
    """
    outcome: Dict[str, Dict[str, Any]] = {}
    aliases = {f"r{index}": ref for index, ref in enumerate(sorted(addressable))}
    selections = " ".join(
        f'{alias}: issueOrPullRequest(number: {addressable[ref]}) '
        f"{{ ... on Issue {{ state stateReason }} "
        f"... on PullRequest {{ state merged }} }}"
        for alias, ref in aliases.items()
    )
    query = f'query {{ repository(owner: "{owner}", name: "{name}") {{ {selections} }} }}'

    stdout = _run_capture(
        ["gh", "api", "graphql", "-f", f"query={query}", *_GH_API_HOST_ARGS]
    )
    if stdout is None:
        for ref in addressable:
            # NOT "tracker unreachable". `_run_capture` returns None for THREE
            # causes — a timeout, an absent `gh`, and an OSError at the argv
            # wall — and only the first is unreachability. At the argv wall the
            # tracker is reachable and configured and the request never left,
            # so naming the network sent the reader to check the one thing that
            # was fine. This says what is true of all three and asserts no cause.
            outcome[ref] = {"state": "unverifiable", "reason": _REASON_CALL_INCOMPLETE}
        return outcome

    payload = _parse_json(stdout)
    if payload is _UNPARSEABLE:
        return outcome
    if _graphql_request_failed(payload):
        return None

    # `or {}` alone defends against a FALSY value and not against a truthy
    # wrong-typed one, so a payload carrying `"data": 5` reached `(5).get` and
    # raised AttributeError. An empty mapping here reports every ref as
    # unverifiable through the loop, which is what an unreachable tracker
    # already does.
    data = payload.get("data") if isinstance(payload, dict) else None
    repository = data.get("repository") if isinstance(data, dict) else None
    if not isinstance(repository, dict):
        repository = {}
    for alias, ref in aliases.items():
        node = repository.get(alias)
        if not isinstance(node, dict) or not node.get("state"):
            outcome[ref] = {"state": "unverifiable", "reason": _REASON_NOT_RESOLVED}
            continue
        outcome[ref] = _ref_outcome(node)
    return outcome


def _graphql_request_failed(payload: Any) -> bool:
    """The batched query was refused AS A WHOLE. Pure.

    SHAPE ONLY: a dict with no `data` key and a str `message`. That is what a
    refused request returns (measured in a cloud session: exit 1, and on
    STDOUT `{"message": "GitHub GraphQL is not available from Claude Code
    sessions; ...", "documentation_url": ...}`). The wording comes from a proxy
    this code does not control, so it is deliberately NOT matched.

    Not a refusal: a body carrying `data` (success, including PARTIAL success
    with `errors`), `{}`, and anything that is not a dict. A false positive —
    say a 401 body — costs at most one deadline window and still ends as
    `unverifiable`, because REST fails the same way.
    """
    return (
        isinstance(payload, dict)
        and "data" not in payload
        and isinstance(payload.get("message"), str)
    )


def _resolve_refs_rest(
    targets: Dict[str, Tuple[str, str, int]],
    *, deadline: float, primary: Optional[Tuple[str, str]],
) -> Dict[str, Dict[str, Any]]:
    """Per-ref REST lookups, in parallel, under ONE shared deadline.

    `targets` maps each ref to the `(owner, name, number)` it is looked up
    as. `gh api repos/{owner}/{name}/issues/{N}` answers for issues AND pull
    requests. Refs that name the same issue share ONE call and its answer.

    ORDER AND CAP: distinct issues are checked `primary` (this repository;
    None when it has no slug) first, then by owner, name and number —
    numerically, so the cut is deterministic and predictable. At most
    `_REST_MAX_REFS` calls are made; refs past the cap are reported with the
    cap as their reason.

    `deadline` is a `time.monotonic()` value — the one tracker budget, already
    partly spent by a refused GraphQL call. With less than
    `_REST_MIN_CALL_TIMEOUT` left, no call is started and every checked ref
    reads incomplete. Otherwise each call gets what is left (never less than
    that floor), a queued call is never STARTED once the deadline has passed,
    and the wait ends at the deadline plus one floor — the latest a started
    call can finish — so a result that arrives is used, not discarded.
    """
    by_issue: Dict[Tuple[str, str, int], List[str]] = {}
    for ref, (owner, name, number) in sorted(targets.items()):
        key = (owner.lower(), name.lower(), number)
        by_issue.setdefault(key, []).append(ref)
    slugs = {(owner.lower(), name.lower(), number): (owner, name)
             for owner, name, number in targets.values()}
    primary_key = (primary[0].lower(), primary[1].lower()) if primary else None
    ordered = sorted(by_issue, key=lambda key: (key[:2] != primary_key, key))
    checked, overflow = ordered[:_REST_MAX_REFS], ordered[_REST_MAX_REFS:]

    outcome: Dict[str, Dict[str, Any]] = {}
    for key in overflow:
        for ref in by_issue[key]:
            outcome[ref] = {"state": "unverifiable", "reason": _REASON_REST_CAP}
    results = _run_rest_lookups(
        {key: (*slugs[key], key[2]) for key in checked}, deadline
    )
    for key in checked:
        for ref in by_issue[key]:
            outcome[ref] = dict(results[key])
    return outcome


def _run_rest_lookups(
    lookups: Dict[Any, Tuple[str, str, int]], deadline: float
) -> Dict[Any, Dict[str, Any]]:
    """Run each `(owner, name, number)` lookup in a bounded thread pool and
    return one outcome per key; anything not finished in time is incomplete.
    """
    incomplete = {"state": "unverifiable", "reason": _REASON_CALL_INCOMPLETE}
    results: Dict[Any, Dict[str, Any]] = {key: incomplete for key in lookups}
    if not lookups or deadline - time.monotonic() < _REST_MIN_CALL_TIMEOUT:
        return results

    def fetch(owner: str, name: str, number: int) -> Dict[str, Any]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return incomplete
        stdout = _run_capture(
            ["gh", "api", f"repos/{owner}/{name}/issues/{number}",
             *_GH_API_HOST_ARGS],
            timeout=max(remaining, _REST_MIN_CALL_TIMEOUT),
        )
        if stdout is None:
            return incomplete
        node = _node_from_rest(_parse_json(stdout))
        if node is None:
            return {"state": "unverifiable", "reason": _REASON_NOT_RESOLVED}
        return _ref_outcome(node)

    executor = ThreadPoolExecutor(max_workers=min(_REST_MAX_WORKERS, len(lookups)))
    futures = {}
    try:
        try:
            for key, lookup in lookups.items():
                futures[executor.submit(fetch, *lookup)] = key
        except RuntimeError:
            # A worker thread could not be started (a container's thread or
            # pid limit). What was submitted still runs; the rest stay
            # incomplete rather than crashing `show`.
            pass
        remaining = max(0.0, deadline - time.monotonic())
        finished, _ = wait(futures, timeout=remaining + _REST_MIN_CALL_TIMEOUT)
        for future in finished:
            if future.exception() is None:
                results[futures[future]] = future.result()
    finally:
        # Queued lookups never start once the deadline has passed; a call
        # already running is bounded by its own subprocess timeout.
        executor.shutdown(wait=False, cancel_futures=True)
    return results


def _node_from_rest(payload: Any) -> Optional[Dict[str, Any]]:
    """A REST issue or pull-request body in the GraphQL node shape, or None.

    Pure. The point is that `_ref_outcome` stays the ONE authority on what a
    closed ref means, so the REST path cannot drift from the GraphQL path on
    closed-is-not-done.

    - Error bodies (404 `{"message": "Not Found", ...}`, a 403 for a repository
      this session cannot reach), non-dicts, and a missing or non-str `state`
      return None: the ref is unverifiable, never `open`.
    - A pull request is told apart by the PRESENCE of `pull_request`. Its node
      ALWAYS carries the `merged` key, because `_ref_outcome` recognises a
      closed-unmerged PR by that key's presence; `merged_at` set means merged.
    - Casing: REST says `closed` / `not_planned`, GraphQL says `CLOSED` /
      `NOT_PLANNED`. Uppercased here for parity with GraphQL; `_ref_outcome`
      lowercases before comparing, so either would map the same.
    """
    if not isinstance(payload, dict):
        return None
    state = payload.get("state")
    if not isinstance(state, str) or not state:
        return None
    reason = payload.get("state_reason")
    node: Dict[str, Any] = {
        "state": state.upper(),
        "stateReason": reason.upper() if isinstance(reason, str) else None,
    }
    if "pull_request" in payload:
        pull = payload.get("pull_request")
        merged = isinstance(pull, dict) and bool(pull.get("merged_at"))
        node["merged"] = merged
        if merged:
            node["state"] = "MERGED"
    return node


# Kinds `_classify_ref` returns. OPAQUE is a ref with no numeric tail at all
# (a Linear key, free text): not this tracker's to judge, so it keeps the
# default reason. NOT_A_REF ends in digits but is neither a number nor a link
# (`12/`, `foo/12`), or is over-long. LINK is a link this tracker cannot
# address (another host, a github.com page that is no issue or pull request).
_KIND_BARE = "bare"
_KIND_GITHUB = "github"
_KIND_LINK = "link"
_KIND_NOT_A_REF = "not_a_ref"
_KIND_OUT_OF_RANGE = "out_of_range"
_KIND_OPAQUE = "opaque"


class _RefKind(NamedTuple):
    """What a ref is. `number` is set for BARE and GITHUB; `owner` and `name`
    for GITHUB only, exactly as written in the link (not yet compared)."""

    kind: str
    number: Optional[int] = None
    owner: str = ""
    name: str = ""


def _classify_ref(ref: Any) -> _RefKind:
    """THE ONE READING of a ref, shared by the read path (`resolve_refs`), the
    write path (`_normalise_ref`) and `_abandoned_flags`, so they cannot drift.
    Pure, and linear in the ref's length.

    - BARE: `N` or `#N`.
    - GITHUB: a github.com issue or pull link (`_GITHUB_REF_URL`), with the
      owner and name as written; the caller decides whether they are this
      repository.
    - OUT_OF_RANGE: either of those with a number past 10 digits or 2**31-1.
    - LINK: any other link (a scheme, or a dotted host before the first `/`)
      whose last segment is digits — another tracker's URL.
    - NOT_A_REF: any other string whose last segment is digits, and any ref
      longer than `_REF_MAX_LENGTH`, which is refused before any regex runs.
    - OPAQUE: everything else, including non-strings.
    """
    if not isinstance(ref, str):
        return _RefKind(_KIND_OPAQUE)
    text = ref.strip()
    if len(text) > _REF_MAX_LENGTH:
        return _RefKind(_KIND_NOT_A_REF)
    bare = _BARE_REF.match(text)
    if bare:
        number = _bounded_issue_number(bare.group(1))
        return (_RefKind(_KIND_BARE, number) if number is not None
                else _RefKind(_KIND_OUT_OF_RANGE))
    link = _GITHUB_REF_URL.match(text)
    if link:
        number = _bounded_issue_number(link.group(3))
        if number is None:
            return _RefKind(_KIND_OUT_OF_RANGE)
        return _RefKind(_KIND_GITHUB, number, link.group(1), link.group(2))
    # ASCII decimal only: isdigit also accepts superscripts such as '²', and
    # isdecimal accepts other scripts' digits, which are no issue number.
    tail = text.lstrip("#").rstrip("/").rsplit("/", 1)[-1]
    if not (tail.isascii() and tail.isdecimal()):
        return _RefKind(_KIND_OPAQUE)
    return _RefKind(_KIND_LINK if _looks_like_link(text) else _KIND_NOT_A_REF)


def _bounded_issue_number(digits: str) -> Optional[int]:
    """`digits` as an issue number, or None when it is out of range.

    The length is checked BEFORE `int()`: past 4300 digits `int()` raises
    ValueError (CPython's int-string limit), and past 2**31-1 the number is
    outside GraphQL's Int, which would fail the whole batched query.
    """
    if len(digits) > _ISSUE_NUMBER_MAX_DIGITS:
        return None
    number = int(digits)
    return number if number <= _ISSUE_NUMBER_MAX else None


def _looks_like_link(text: str) -> bool:
    """A URL scheme (`https://`), or a first segment that is a dotted host
    ending in a letters-only label (`jira.example.com/...`). Not a regex, so
    a long dotted string cannot backtrack; `v1.2/12` is not a link."""
    if _URL_SCHEME.match(text):
        return True
    head, slash, _ = text.partition("/")
    if not slash or any(char.isspace() for char in head):
        return False
    host = head.rsplit("@", 1)[-1].split(":", 1)[0]
    labels = host.split(".")
    return (len(labels) >= 2 and all(labels)
            and labels[-1].isalpha() and len(labels[-1]) >= 2)


def _same_repo(kind: _RefKind, owner: str, name: str) -> bool:
    """A classified ref addresses an issue or pull request of `owner/name`:
    a bare `N` or `#N`, or a github.com link whose owner and name match
    (case-insensitively, as GitHub does). THE one comparison of a ref with a
    repository, shared by the read, write and branch-linkage paths."""
    if kind.kind == _KIND_BARE:
        return True
    return kind.kind == _KIND_GITHUB and (
        (kind.owner.lower(), kind.name.lower()) == (owner.lower(), name.lower())
    )


def _ref_targets_repo(ref: Any, owner: str, name: str) -> bool:
    """`_same_repo` for a raw ref."""
    return _same_repo(_classify_ref(ref), owner, name)


_UNPARSEABLE = object()


def _parse_json(text: str) -> Any:
    """`json.loads`, or `_UNPARSEABLE`. RecursionError as well as ValueError:
    deeply nested JSON raises the former, and the body comes from a host this
    code does not control."""
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return _UNPARSEABLE


# A closed ref is NOT evidence the work was done. GitHub closes an issue for
# more than one reason and two of them mean the OPPOSITE. Measured live over a
# sample of this repo's most recent closed issues: COMPLETED and NOT_PLANNED
# both occur. DUPLICATE is documented, did NOT occur in that sample, and is
# handled anyway — handled-and-unobserved, which is the part a later reader
# would otherwise round off to "unused".
# A PR carries the same distinction without a second field: MERGED is done,
# CLOSED is abandoned, and those two arrived together and were collapsed into
# one bucket on the line that used to be here.
_ABANDONED_REASONS = {"not_planned", "duplicate"}


def _ref_outcome(node: Dict[str, Any]) -> Dict[str, Any]:
    """`done`, `abandoned`, `closed` or `open` for one resolved ref.

    `closed` is the honest third bucket, not a fallback: an issue closed before
    GitHub had `stateReason` returns None for it, and a closed-with-no-reason
    ref cannot be called done or abandoned without inventing the answer.
    """
    state = str(node.get("state") or "").lower()
    if state == "merged":
        return {"state": "done"}
    if state != "closed":
        return {"state": "open"}
    reason = str(node.get("stateReason") or "").lower()
    if reason in _ABANDONED_REASONS:
        return {"state": "abandoned", "reason": reason}
    if reason == "completed":
        return {"state": "done"}
    # A PR closed unmerged has no stateReason and is abandoned by definition;
    # an issue with no reason is genuinely undetermined.
    # PRESENCE, not truth: the case this catches is `merged: False`, which is
    # falsy, so `node.get("merged")` would break exactly the closed-unmerged PR
    # and nothing else. The key is selected only on the PullRequest fragment, so
    # its presence is what separates a closed PR from a closed issue.
    if "merged" in node:
        return {"state": "abandoned", "reason": "closed unmerged"}
    return {"state": "closed"}


def _repo_slug(project_path: Any = None) -> Optional[Tuple[str, str]]:
    """Owner and name of the configured tracker repository, or None.

    A chain, cheapest and most local first: the network-free rungs of
    `_local_repo_slug`, then `gh repo view`. The last rung is a GraphQL call,
    and where GraphQL is refused (Claude Code cloud sessions answer 403 with an
    EMPTY stdout) it yields None — which is why it is no longer the first rung.
    Its cost is a constant rather than a per-ref one. None means no tracker is
    configured, which is a fully supported state.

    A `project_path` that is given but unusable (not an absolute path to an
    existing directory) yields None outright, before any rung: there is no
    project for `gh repo view` to run in, and running it in the process CWD
    would read another project. When a usable path is given, `gh repo view`
    runs IN it (`cwd=project_path`); only with no `project_path` at all does
    it run in the process CWD.
    """
    if _git_anchor(project_path) is None:
        return None
    local = _local_repo_slug(project_path)
    if local is not None:
        return local
    return _gh_repo_view_slug(project_path)


def _local_repo_slug(project_path: Any = None) -> Optional[Tuple[str, str]]:
    """The repository slug from the NETWORK-FREE rungs only, or None.

    1. `GH_REPO`, the same override `gh` itself honours first, so a fork
       checkout that points it upstream queries the repository it means.
    2. The `origin` remote (`_origin_repo_slug`).

    A `project_path` that is given but unusable yields None before either rung.
    """
    if _git_anchor(project_path) is None:
        return None
    from_env = _slug_from_gh_repo(os.environ.get("GH_REPO"))
    if from_env is not None:
        return from_env
    return _origin_repo_slug(project_path)


def _origin_repo_slug(project_path: Any = None) -> Optional[Tuple[str, str]]:
    """The slug of the `origin` remote of `project_path`, or None. No network.

    Read by the memory id's own reader (`project_identity.read_origin`) on
    the repository's common dir: the FIRST `remote.origin.url` of its own
    config file, raw (`git remote get-url` applies `url.<base>.insteadOf`,
    so a rewrite rule could point the slug at another repository), so the
    slug and the id always read the same url. Any other answer (no origin,
    an included or empty url, git unavailable) gives no slug. With no
    `project_path` (None) git runs in the process CWD — the anchor
    `gh repo view` always had.

    The write path (`_normalise_ref`) uses THIS rung alone, never `GH_REPO`:
    a stored ref outlives the environment variable, so collapsing a link
    against a transient override would re-target it once the override is gone.
    The remote URL can carry a credential, so it is parsed and dropped: it
    never reaches output.
    """
    anchor = _git_anchor(project_path)
    if anchor is None:
        return None
    # A private name of the sibling module, imported at call time. A rename
    # there fails here on the first call, which tests/test_backlog.py makes
    # against a real repository
    # (`test_the_origin_slug_is_this_projects_whatever_git_dir_says`).
    from shared.project_scope import _rev_parse_path

    try:
        start = Path(project_path) if anchor else Path.cwd()
    except OSError:
        return None
    # The common-dir reader the identity roots use: no `--path-format` (git
    # 2.31+), a relative answer resolved against `start`, bytes decoded with
    # `os.fsdecode`.
    common = _rev_parse_path(start, "--git-common-dir")
    if common is None:
        return None
    identity = _project_identity()
    origin = identity.read_origin(common)
    if origin.state != identity.ORIGIN_PRESENT:
        return None
    return _slug_from_remote_url(origin.value)


def _git_anchor(project_path: Any) -> Optional[List[str]]:
    """`git` arguments anchoring a call on `project_path`: `[]` for None (the
    process CWD), `["-C", path]` for an absolute str naming an existing
    directory, and None — refuse — for anything else. A relative path would
    silently resolve against the CWD; and a path that does not exist (a
    moved or deleted project) would make every rung fail and leave only
    `gh repo view`, which must not then read the CWD's repository instead.
    `os.path.isdir` also answers False for a path holding a NUL byte, which
    could never reach an argv. Existence only, not a `.git` test: `git -C`
    also accepts a repository's subdirectory and a worktree."""
    if project_path is None:
        return []
    if (isinstance(project_path, str) and project_path
            and Path(project_path).is_absolute() and os.path.isdir(project_path)):
        return ["-C", project_path]
    return None


def _slug_from_gh_repo(value: Any) -> Optional[Tuple[str, str]]:
    """`GH_REPO` in gh's `[HOST/]OWNER/REPO` form, github.com only, or None.

    A bare `OWNER/REPO` means github.com, as it does to `gh`. Any other host
    falls through: a slug read for a host this resolver does not query would
    send every ref to the wrong tracker.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    parts = value.strip().split("/")
    if len(parts) == 3:
        host, owner, name = parts
        if host.lower() != _GITHUB_HOST:
            return None
    elif len(parts) == 2:
        owner, name = parts
    else:
        return None
    return (owner, name) if _valid_slug(owner, name) else None


def _slug_from_remote_url(url: Any) -> Optional[Tuple[str, str]]:
    """`(owner, name)` from a github.com remote URL, or None. Pure, no git.

    DERIVED FROM THE MEMORY ID, so the two cannot disagree: the remote is
    read by `project_identity.normalize_remote_url`, and only an id that is
    `github.com/<owner>/<repo>` gives a slug. Every spelling, port, `.git`
    form, host fold (www.github.com, ssh.github.com) and refusal
    (a backslash, more than one `@`) is the id's; a leading-zero port is
    read as git reads it, in decimal (`:022` is port 22, which git passes to
    ssh as `-p 022`), so it gives the slug its port would.
    Names come back lower-cased, as the id holds them; GitHub resolves them
    case-insensitively. Any other id (GitHub Enterprise, another forge, a
    decline) returns None and the chain falls through to `gh repo view`.
    The slug must also pass `_valid_slug`, because it becomes a REST path.
    """
    if not isinstance(url, str):
        return None
    identifier = _project_identity().normalize_remote_url(url)
    if identifier is None:
        return None
    host, _, path = identifier.partition("/")
    owner, _, name = path.partition("/")
    if host != _GITHUB_HOST or not name or "/" in name:
        return None
    return (owner, name) if _valid_slug(owner, name) else None


def _project_identity():
    """The pact-memory identity module, imported lazily as `_memory_api` is.
    It loads no store and runs no git at import."""
    scripts_parent = Path(__file__).resolve().parents[2] / "skills" / "pact-memory"
    if str(scripts_parent) not in sys.path:
        sys.path.insert(0, str(scripts_parent))
    from scripts import project_identity

    return project_identity


def _valid_slug(owner: Any, name: Any) -> bool:
    """The owner is a GitHub owner name (`project_identity.is_github_owner`:
    letters, digits, hyphens and underscores, starting with a letter or
    digit, at most 39) and the name a
    GitHub repository name (`project_identity.is_github_name`: the
    characters a repository slug may contain, anchored at the true end of
    the string, never dots alone).

    The slug is interpolated into a GraphQL string literal AND into a REST URL
    path, so it is confirmed to hold nothing else; `.` and `..` would be
    path traversal in a URL. The memory id applies the same rule, so a
    github.com id and its slug agree.
    """
    identity = _project_identity()
    return identity.is_github_owner(owner) and identity.is_github_name(name)


def _gh_repo_view_slug(project_path: Optional[str] = None) -> Optional[Tuple[str, str]]:
    """The last rung: ask `gh repo view` (a GraphQL call; may need network).

    Run IN `project_path` when one is given, never the process CWD: gh reads
    the repository it is run in, and the CWD may be an unrelated checkout.

    GITHUB.COM ONLY. `gh repo view` resolves the repository from the git
    remotes, which may be a GitHub Enterprise host; every tracker call pins
    `--hostname github.com`, so a GHE slug would query an unrelated github.com
    repository of the same name. The `url` field names the host, and only
    `github.com` is accepted.
    """
    command = ["gh", "repo", "view", "--json", "nameWithOwner,url"]
    stdout = (_run_capture(command) if project_path is None
              else _run_capture(command, cwd=project_path))
    if stdout is None:
        return None
    payload = _parse_json(stdout)
    # A payload that parsed to an array reached `.get` and a numeric
    # nameWithOwner reached `.partition`, both AttributeError, neither caught.
    if not isinstance(payload, dict):
        return None
    if not _is_github_url(payload.get("url")):
        return None
    slug = payload.get("nameWithOwner")
    if not isinstance(slug, str):
        return None
    owner, _, name = slug.partition("/")
    # The slug reaches us from the local git remote, so it is interpolated
    # into a GraphQL document only after it is confirmed to hold nothing but
    # the characters a repository slug may contain. A slug carrying a quote or
    # a brace would otherwise reshape the query.
    return (owner, name) if _valid_slug(owner, name) else None


def _is_github_url(url: Any) -> bool:
    """`url` is an http(s) URL on github.com itself (not a subdomain, not GHE).

    A backslash or an `@` is refused outright, as for remotes: GitHub's
    web URL never carries userinfo, and `urlsplit` reads
    `https://evil.com@github.com/...` as github.com.
    """
    if not isinstance(url, str) or "\\" in url or "@" in url:
        return False
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ""
    except ValueError:
        return False
    return parts.scheme.lower() in {"https", "http"} and host.lower() == _GITHUB_HOST


def _run_capture(
    command: Sequence[str], timeout: float = _TRACKER_TIMEOUT_SECONDS,
    *, cwd: Optional[str] = None,
) -> Optional[str]:
    """Run a `gh` or `git` command; return its stdout, or None when there is none.

    Non-zero exit is NOT a failure here: `gh api graphql` prints the resolved
    fields even when one ref in the batch was bad, and a REST error body is
    still a body. Only an empty stdout, a missing binary, a timeout, or an
    argv the OS refuses (an OSError, or a ValueError for a NUL byte, which can
    come from a hand-edited `project_path`) is a failure.

    Output is decoded with `errors="replace"`, so a non-UTF-8 byte (say in a
    remote URL) cannot raise UnicodeDecodeError out of `show`. `GH_HOST` is
    removed from the child's environment: the tracker is github.com, and
    `gh repo view` would otherwise resolve against another host. Every
    command also runs without GIT_DIR, GIT_WORK_TREE, GIT_COMMON_DIR and
    GIT_OBJECT_DIRECTORY, as the roots' git calls do, so `git` and `gh repo view` (which reads the
    git remotes) answer for the repository they are anchored on, not one
    the session's environment names.

    `timeout` exists for the per-ref REST calls, which share ONE deadline and
    so each get what is left of it. Every other caller takes the default.
    `cwd` anchors a command that reads the repository it runs in
    (`gh repo view`) on the project instead of the process CWD.
    """
    from shared.project_scope import git_env_without_location

    env = git_env_without_location()
    env.pop("GH_HOST", None)
    try:
        result = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            env=env,
            cwd=cwd,
        )
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None
    return result.stdout if result.stdout.strip() else None


# ---------------------------------------------------------------------------
# Reconcile — reports drift, repairs nothing
# ---------------------------------------------------------------------------

def reconcile(
    data: Dict[str, Any], store: Any = None, include_settled: bool = False
) -> List[str]:
    """Every drift class, as a list of flags. Writes nothing, changes nothing.

    Drift is reported and never silently repaired: an automatic fix is the
    orchestrator overwriting the user's recorded intent on the strength of an
    inference. Propose, and let the user decide.
    """
    items = _items(data)
    # `--all` DISPLAYS settled items, so their file-local flags contradict
    # nothing and belong. Default False keeps the suppression the default view needs.
    flags = list(file_local_flags(
        data, include_settled=include_settled, subject_pool="items"
    ))
    flags.extend(_ref_flags(items, project_path=data.get("project_path")))
    flags.extend(_plan_flags(items, data.get("project_path")))
    flags.extend(_memory_flags(items, store))
    flags.extend(_staleness_flags(items))
    flags.extend(_abandoned_flags(items, data.get("project_path")))
    return flags


def _ref_flags(
    items: List[Dict[str, Any]], *, project_path: Any = None
) -> List[str]:
    """An item with NO ref is never flagged. An item whose ref will not resolve
    is flagged unverifiable. Absent and unresolvable are different states.

    SETTLED IS FILTERED ONCE, HERE, before the resolver is called — the same
    shape `_plan_flags` and `_memory_flags` use. A single `live` list feeds
    both the ref set and the emitting loop, so a settled item reaches
    neither. Filtering only the ref set would not be enough: two items can
    share one ref, so a live item keeps that ref in the query and the loop
    would still flag the settled one.
    The skip used to sit inside the per-item branch chain, after the ref had
    been queried and after the `unverifiable` branch had already fired — so a
    settled item could still flag, and `show` printed that flag while hiding
    the item itself, naming a title the same report had just omitted.
    Filtering the items means settled refs are not queried either, so the
    query stops growing with the project's whole history.

    A settled item in an all-settled backlog therefore produces no tracker
    call at all, and a broken tracker is silent. That is accepted: the states
    this filter suppresses are ones the user already decided not to act on, so
    nothing is lost that anyone would have used, and one live ref restores the
    signal.
    """
    live = [item for item in items if item.get("status") not in SETTLED]
    # STR ONLY: `sorted` over a mixed set raises TypeError, and `validate`
    # does not type-check `ref`, so a non-str ref is neither reported nor
    # survivable. Dropped here the same way `_memory_ids` drops a non-str id.
    refs = sorted({item["ref"] for item in live
                   if isinstance(item.get("ref"), str) and item["ref"]})
    if not refs:
        return []
    states = resolve_refs(refs, project_path=project_path)
    flags = []
    for item in live:
        ref = item.get("ref")
        if not ref:
            continue
        state = states.get(ref, {})
        if state.get("state") == "unverifiable":
            flags.append(
                f"{_label(item)}: ref {ref} is unverifiable "
                f"({state.get('reason', 'no reason given')})"
            )
        elif state.get("state") == "done":
            flags.append(
                f"{_label(item)}: ref {ref} is closed as completed but the item "
                f"is {item.get('status')!r} — probably done"
            )
        elif state.get("state") == "abandoned":
            flags.append(
                f"{_label(item)}: ref {ref} was closed WITHOUT the work being "
                f"done ({state.get('reason', 'abandoned')}) but the item is "
                f"{item.get('status')!r} — probably abandoned, NOT done"
            )
        elif state.get("state") == "closed":
            flags.append(
                f"{_label(item)}: ref {ref} is closed with no stated reason, so "
                f"whether the work was done is unknown; the item is "
                f"{item.get('status')!r}"
            )
    return flags


def _plan_flags(items: List[Dict[str, Any]], project_path: Any) -> List[str]:
    if not isinstance(project_path, str) or not project_path:
        return []
    root = Path(project_path)
    return [
        f"{_label(item)}: plan {item['plan']!r} does not resolve under {root}"
        for item in items
        # A SETTLED item's attachments are not drift. The work is not
        # happening, so a dead plan pointer is not something to chase.
        if item.get("status") not in SETTLED
        and item.get("plan") and not _plan_resolves(root, str(item["plan"]))
    ]


def _plan_resolves(root: Path, plan: str) -> bool:
    """The plan exists AND stays under the project root.

    validate() already refuses an ABSOLUTE plan, which leaves `../` — and a
    bare exists() on an escaped path answers questions about files outside the
    project.

    CONTAINMENT GATES THE ANSWER, NOT THE ACCESS. `resolve()` runs first and
    walks the path, statting components, so a traversal DOES touch the
    filesystem. What containment prevents is the RESULT ever depending on a
    file outside the root: it is evaluated before `.exists()`, and `and`
    short-circuits, so an escaping path reports as not resolving without that
    file being probed.
    """
    try:
        base = loopfree_resolve(root)
        target = loopfree_resolve(base / plan)
    except (OSError, RuntimeError, ValueError):
        return False
    return (target == base or base in target.parents) and target.exists()


def _memory_ids(item: Dict[str, Any]) -> List[str]:
    """This item's memory ids, or an empty list. THE ONLY way this module reads
    them.

    The same unchecked-field hazard as `_items`, one level down. `memory`
    reaches here from a file that PARSED but need not CONFORM, so it can be a
    truthy non-iterable — iterating one raises TypeError, not a
    BacklogFileError — or a truthy iterable that is not a list of ids: a str
    iterates CHARACTERS and a dict iterates KEYS, and both then read as
    perfectly good ids from a field that holds none.

    The str filter was on ONE of the two call sites and not the other, so the
    same file could contribute an id to the resolve batch and a flag naming a
    different one. One accessor makes the two agree.

    A non-list `memory` returns empty rather than flagging, because `validate`
    already reports it by name and a second report would say it twice.
    """
    memory = item.get("memory")
    if not isinstance(memory, list):
        return []
    return [identifier for identifier in memory if isinstance(identifier, str)]


def _memory_flags(
    items: List[Dict[str, Any]], store: Any = None
) -> List[str]:
    # Same rule as the plan pointers and the refs: a settled item's links are
    # not drift. Measured before any filter existed here — a dropped item and
    # a done item were both flagged for a dead memory id.
    #
    # ONE list, read by BOTH the id set and the loop. Filtering only the id
    # set would not be enough: two items can share a memory id, so a live
    # item keeps that id in `wanted` and the loop would still flag the
    # settled one against it.
    live = [item for item in items if item.get("status") not in SETTLED]
    wanted = sorted({
        identifier
        for item in live
        for identifier in _memory_ids(item)
    })
    if not wanted:
        return []
    records = resolve_memory_ids(wanted, store)
    flags = []
    for item in live:
        for identifier in _memory_ids(item):
            record = records.get(identifier)
            if record is _UNVERIFIABLE:
                flags.append(
                    f"{_label(item)}: memory id {identifier} is unverifiable "
                    f"(the memory store could not be opened) — NOT a missing record"
                )
                continue
            if record is None:
                flags.append(f"{_label(item)}: memory id {identifier} no longer resolves")
                continue
            if _is_newer(record.get("updated_at"), item.get("touched")):
                flags.append(
                    f"{_label(item)}: memory record {identifier} changed after it "
                    f"was linked ({record.get('updated_at')} > {item.get('touched')})"
                )
    return flags


def _staleness_flags(items: List[Dict[str, Any]]) -> List[str]:
    # DAYS ON BOTH SIDES, the sibling of the same fix in _is_newer. `touched` is
    # stored as a date, so it parses to midnight — the EARLIEST moment it could
    # mean — while the cutoff carried a real time. An item touched on the cutoff
    # day therefore compared older than it was and flagged at roughly 13 days
    # against a 14-day threshold.
    #
    # THE EDGE THIS PICKS: an item touched exactly _STALE_AFTER days ago does
    # NOT flag; one touched a day earlier does. Both arms share that edge, the
    # cutoff and the touched-parse — hoisted ONCE so the two flags cannot drift
    # apart, and disjoint BY STATUS (one status per item), so nothing dedups.
    # The active arm means the work stalled; the planned arm means nobody
    # ordered it — an unranked item is exactly the population `_rank_of` sends
    # to `inf`, and a RANKED planned item never flags because its rank is the
    # signal that someone ordered it deliberately.
    cutoff = (datetime.now(timezone.utc) - _STALE_AFTER).date()
    flags = []
    for item in items:
        status = item.get("status")
        touched = as_datetime(item.get("touched"))
        if touched is None or touched.date() >= cutoff:
            continue
        if status == "active":
            flags.append(
                f"{_label(item)}: active and untouched since {item.get('touched')}"
            )
        elif status == "planned" and not isinstance(item.get("rank"), (int, float)):
            flags.append(
                f"{_label(item)}: planned and unranked, "
                f"untouched since {item.get('touched')}"
            )
    return flags


def _abandoned_flags(
    items: List[Dict[str, Any]], project_path: Any = None
) -> List[str]:
    """An `active` item with no branch and no worktree carrying its ref.

    Only items that HAVE a ref are checked, so a ref-less item is never flagged
    here either.

    `project_path` anchors git to THIS project. Without it git read whichever
    repository the process CWD happened to sit in, so running from outside the
    project evaluated the heuristic against a different repo's branches and
    emitted wrong flags with nothing to show they were wrong. Threaded down
    from reconcile the way _plan_flags already receives it, rather than calling
    project_root(), which raises and would turn a drift report into a refusal.
    """
    # A RECENTLY TOUCHED ITEM IS NOT ABANDONED, whatever its branch is called.
    # The linkage below only sees a branch that carries the ref's digits, and
    # a branch named without its issue number reads as no branch at all. Where
    # that naming is common — and in some repositories it is the majority —
    # live work reports as abandoned. `_STALE_AFTER` already encodes this
    # notion of neglect; a second threshold would be a second thing to keep in
    # step. Filtered HERE rather than in the loop below so the early return
    # still spares the git calls when nothing qualifies.
    cutoff = (datetime.now(timezone.utc) - _STALE_AFTER).date()
    tracked = []
    for item in items:
        if item.get("status") != "active" or not item.get("ref"):
            continue
        touched = as_datetime(item.get("touched"))
        if touched is not None and touched.date() >= cutoff:
            continue
        tracked.append(item)
    if not tracked:
        return []
    # ponytail: the linkage is the ref's digits appearing in a branch or
    # worktree name, which is how this project names them. Add an explicit
    # `branch` field to the item shape if a backlog ever needs a firmer link.
    names = _branch_and_worktree_names(project_path)
    if names is None:
        return []
    # Only a link needs the slug, and reading it costs a git call.
    slug = (_local_repo_slug(project_path)
            if any(_classify_ref(item.get("ref")).kind == _KIND_GITHUB
                   for item in tracked)
            else None)
    flags = []
    for item in tracked:
        token = _branch_token(item.get("ref"), slug)
        if not any(token in name for name in names):
            flags.append(
                f"{_label(item)}: active, but no branch or worktree carries "
                f"{item.get('ref')} — work may have been abandoned"
            )
    return flags


def _branch_token(ref: Any, slug: Optional[Tuple[str, str]]) -> str:
    """What a branch or worktree name must contain to carry `ref`: its issue
    number when the ref addresses THIS repository (a bare number, or a link
    whose owner and name match `slug`), else the ref itself. A link to another
    repository or tracker keeps its full text, so its digits are never matched
    against this project's branch names by coincidence."""
    kind = _classify_ref(ref)
    if kind.kind == _KIND_BARE or (slug is not None and _same_repo(kind, *slug)):
        return str(kind.number)
    return str(ref)


def _branch_and_worktree_names(project_path: Any = None) -> Optional[List[str]]:
    # AN ABSOLUTE PATH TO AN EXISTING DIRECTORY ONLY — `_git_anchor`, the gate
    # the slug chain uses. The dangerous value is a truthy RELATIVE string:
    # `"."` resolves to the process CWD and git reports THAT repository's
    # branches, producing abandoned-work flags computed against the wrong
    # project. None is refused here too: `_git_anchor` maps it to the CWD
    # (`[]`), which this reader must never read. Anything refused degrades to
    # None, which `_abandoned_flags` reads as no flags, with no git call.
    at = _git_anchor(project_path)
    if not at:
        return None
    branches = _run_capture(["git", *at, "branch", "--format=%(refname:short)"])
    memory_api = _memory_api()
    # The worktrees are this project's only by the roots' rule
    # (`_lists_first`): git lists them first under this folder, under the
    # git dir, or under the folder whose `.git` is the git dir. So a folder
    # whose `.git` file names another folder's `.git` directory shares that
    # git dir, and its worktree folders are this project's too. A listing
    # read that raises gives no listing, as a git that failed does.
    try:
        worktrees = memory_api.project_identity.worktree_records(at)
        ours = isinstance(worktrees, list) and _lists_first(
            worktrees, project_path, memory_api.main_repo_common_dir(project_path)
        )
    except (OSError, RuntimeError, ValueError):
        ours = False
    if not ours:
        worktrees = None
    if branches is None and worktrees is None:
        return None
    # NAMES ONLY. The porcelain also carries `HEAD <sha>` — once PER WORKTREE —
    # and absolute paths, and the caller matches by SUBSTRING. So a ref's digits
    # could be satisfied by chance hex or by a parent directory, the token was
    # "found", and the abandoned-work flag this heuristic exists to emit was
    # silently suppressed. `detached`, `locked`, `bare` and `prunable` carry no
    # name and drop out with them.
    names = (branches or "").splitlines()
    for field in (field for record in (worktrees or []) for field in record):
        if field.startswith("worktree "):
            names.append(Path(field[len("worktree "):]).name)
        elif field.startswith("branch "):
            names.append(field[len("branch "):].removeprefix("refs/heads/"))
    return names


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _cli_examples(*lines: str) -> str:
    return "Examples:\n" + "\n".join(f"  {line}" for line in lines)


class _UsageErrorParser(argparse.ArgumentParser):
    """Exits `_EXIT_USAGE` on a malformed command line, not argparse's default 2.

    Subclassed rather than caught in `main()` so the code is carried by the
    parser itself: `add_subparsers` propagates this class to every subparser,
    and a caller holding `build_parser()` gets it too.
    """

    _teach_example = ""

    def error(self, message):
        extra = (
            f"\n\nExamples:\n  {self._teach_example}\n"
            if self._teach_example
            else "\n"
        )
        self.exit(
            _EXIT_USAGE,
            f"{self.format_usage()}{self.prog}: error: {message}{extra}",
        )


def build_parser() -> argparse.ArgumentParser:
    """Argument grammar, separated so it is testable without running anything."""
    prog = sys.argv[0]
    fmt = argparse.RawDescriptionHelpFormatter
    # Interpreter-prefixed so a pasted example executes verbatim: the script
    # has no shebang or exec bit, so the bare path is not shell-executable.
    show_ex = f'python3 "{prog}" show'
    archive_ex = f'python3 "{prog}" archive item-id'
    add_ex = f'python3 "{prog}" add "title"'
    set_ex = f'python3 "{prog}" set item-id --status done'
    repair_ex = f'python3 "{prog}" repair'

    parser = _UsageErrorParser(
        prog=prog,
        description="PACT cross-session backlog — the user's ordered intent, "
        "reconciled against git, the tracker and pact-memory.",
        formatter_class=fmt,
        epilog=_cli_examples(show_ex, archive_ex, add_ex, set_ex, repair_ex),
    )
    parser._teach_example = show_ex
    parser.add_argument(
        "--backlog-dir",
        help="Override the store directory. Testing seam; omit in normal use.",
    )
    sub = parser.add_subparsers(dest="command")
    sub.required = True

    show = sub.add_parser(
        "show",
        help="Report every item with its drift flags",
        formatter_class=fmt,
        epilog=_cli_examples(show_ex),
    )
    show._teach_example = show_ex
    view = show.add_mutually_exclusive_group()
    view.add_argument(
        "--all",
        action="store_true",
        help="Show every item, including done and dropped",
    )
    view.add_argument(
        "--archived",
        action="store_true",
        help="Show the archive instead of the live list",
    )
    show.add_argument(
        "--no-reconcile",
        action="store_true",
        help="Skip the tracker, pact-memory and git checks",
    )

    archive = sub.add_parser(
        "archive",
        help="Move settled items into the archive",
        formatter_class=fmt,
        epilog=_cli_examples(archive_ex),
    )
    archive._teach_example = archive_ex
    archive.add_argument("item_ids", nargs="+")

    add = sub.add_parser(
        "add",
        help="Add an item",
        formatter_class=fmt,
        epilog=_cli_examples(add_ex),
    )
    add._teach_example = add_ex
    add.add_argument("title")
    _add_item_arguments(add)

    update = sub.add_parser(
        "set",
        help="Change fields on an existing item",
        formatter_class=fmt,
        epilog=_cli_examples(set_ex),
    )
    update._teach_example = set_ex
    update.add_argument("item_id")
    _add_item_arguments(update)
    update.add_argument("--title")

    fix = sub.add_parser(
        "repair",
        help="Move a corrupt backlog aside and start fresh",
        formatter_class=fmt,
        epilog=_cli_examples(repair_ex),
    )
    fix._teach_example = repair_ex
    fix.add_argument(
        "--force",
        action="store_true",
        help="Move the file aside even when it is readable, or could not be read",
    )
    return parser


def _add_item_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--status", choices=sorted(STATUSES))
    parser.add_argument("--rank", type=int)
    parser.add_argument("--ref", help="Opaque tracker reference, or 'none' to clear")
    parser.add_argument("--plan", help="Repo-relative path to a plan document")
    parser.add_argument(
        "--note",
        help="One line in the orchestrator's voice, never the user's first "
             f"person. Longer than {NOTE_MAX_CHARS} characters is refused, not "
             "shortened.",
    )
    parser.add_argument(
        "--memory",
        action="append",
        help=f"pact-memory record id; repeatable up to {MEMORY_MAX_IDS}",
    )
    for field in ("blocked-by", "batch-with", "exclusive-with"):
        parser.add_argument(
            f"--{field}",
            action="append",
            help=f"Item id for {field}; the single value 'none' clears it",
        )


class _HeldWarnings(logging.Filter):
    """Holds the IDENTITY-RESOLUTION warnings logged on the memory skill's
    resolver logger (`scripts.memory_api`'s `logger`) while one command runs:
    a decline of the canonical id, an ignored override, a HOME landing, a
    remote-helper folder name (`memory_api.is_identity_record`). The backlog
    keys on the pre-change folder name, so none of them says anything about a
    write that succeeds: a success drops them all. A command that does not
    succeed prints them in the order they were logged (`replay`), so a
    refusal still shows what the memory skill observed. Every OTHER record on
    that logger passes at once: a warning from the memory store a command
    opens (a show that checks memory ids reads it) is about that store, not
    the identity, so it is never held or dropped."""

    def __init__(self) -> None:
        super().__init__()
        memory_api = _memory_api()
        self.records: List[logging.LogRecord] = []
        self.replayed = False
        self.logger = memory_api.logger
        self.is_identity = memory_api.is_identity_record

    def filter(self, record: logging.LogRecord) -> bool:
        if not self.is_identity(record):
            return True
        self.records.append(record)
        return False

    def __enter__(self) -> "_HeldWarnings":
        self.logger.addFilter(self)
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.logger.removeFilter(self)

    def drop(self) -> None:
        """Discard the held warnings for a refusal they cannot explain (an
        unknown item id, a field the file rules refuse): printed first, they
        would point the reader at the identity instead of the cause. Acts
        once, as `replay` does, so the later replay does nothing."""
        if self.replayed:
            return
        self.replayed = True
        self.__exit__()
        self.records = []

    def replay(self) -> None:
        """Print the held warnings as the memory skill would have. Acts once
        per command: a later call does nothing."""
        if self.replayed:
            return
        self.replayed = True
        self.__exit__()
        records, self.records = self.records, []
        # ONE PRINT PER WARNING: the backlog's own detection
        # (`detect_project_basename`) repeats a decline a memory store the
        # command opened already logged.
        printed = set()
        for record in records:
            key = (
                (record.levelno, record.getMessage())
                if isinstance(record, logging.LogRecord) else id(record)
            )
            if key not in printed:
                printed.add(key)
                self.logger.handle(record)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    backlog_dir = Path(args.backlog_dir) if args.backlog_dir else None
    # ONE DETECTION PASS PER COMMAND: the memory skill's guard, the root,
    # the roots, a refusal's root check and a memory store the command opens
    # read the same git answers, each asked once, so a refusal names the
    # cause the guard decided on.
    # A REFUSAL REPLAYS AT ITS OWN PRINT (`_main`), so the decline precedes
    # the refusal text, or drops the warnings when they cannot explain it
    # (`_handle_write_or_show`). Here a raised command, or a failing one that
    # did neither, replays; `replay` and `drop` act once between them.
    with _HeldWarnings() as held, _memory_api().detection_pass():
        try:
            code = _main(args, backlog_dir, held)
        except BaseException:
            held.replay()
            raise
        if code != _EXIT_OK:
            held.replay()
    return code


def _main(args: argparse.Namespace, backlog_dir: Optional[Path], held: _HeldWarnings) -> int:
    try:
        path = store_path(backlog_dir)
        if args.command == "repair":
            return _handle_repair(path, args.force)
        return _handle_write_or_show(args, path, held)
    except BacklogFileError as exc:
        held.replay()
        # THE ADVICE DEPENDS ON THE SUBCLASS, because `repair` REFUSES an
        # unreadable file without --force. Promising a repair that declines is
        # worse than saying nothing: the user runs it, gets a refusal, and
        # learns only that two of our messages disagree. Exit code stays 3 for both —
        # the distinction the caller needs is already in `exc`, so a second
        # code would add a branch every consumer must learn for no new fact.
        advice = (
            "Nothing was changed. `repair` will REFUSE this — it moves aside "
            "files it can read and found corrupt, and it never read this one. "
            "Fix the access problem the message names, or pass --force to move "
            "it aside unread; it is kept, not deleted."
            if isinstance(exc, BacklogUnreadableError)
            else "Nothing was changed. Run `repair` to move it aside and rebuild."
        )
        print(f"backlog is unreadable: {exc}\n{advice}", file=sys.stderr)
        return _EXIT_UNREADABLE
    except BacklogWriteError as exc:
        held.replay()
        print(f"refused: {exc}", file=sys.stderr)
        return _EXIT_REFUSED
    except Exception as exc:
        # The project name's last rung reads the user's memory settings; an
        # override that names no directory is the caller's to fix, not a crash.
        # The class is looked up here, not in the `except` clause: a lookup
        # that fails there would replace the exception being handled.
        if not _is_memory_dir_override_error(exc):
            raise
        held.replay()
        print(f"refused: {exc} Nothing was written.", file=sys.stderr)
        return _EXIT_REFUSED


def _handle_repair(path: Path, force: bool = False) -> int:
    if not path.exists():
        print(f"nothing to repair: {path} does not exist")
        return _EXIT_OK
    aside, message = repair(path, force)
    print(message)
    print(f"a fresh backlog will be created at {path} on the next write")
    return _EXIT_OK


def _handle_write_or_show(args: argparse.Namespace, path: Path, held: _HeldWarnings) -> int:
    """Run `show` or a write. A refusal printed here is about the file's own
    content (an unknown item, a field the rules refuse), which no identity
    warning explains, so it drops the held warnings (`held.drop`); a
    refusal raised to `_main` prints them first."""
    data = load_or_create(path)
    # Schema problems are file-local, so they show even with --no-reconcile.
    schema = [f"schema: {problem}" for problem in validate(data)]

    if args.command == "show":
        if args.archived:
            # The external reconcile arms filter settled items BY CONSTRUCTION,
            # so they could only ever report on live items — the wrong subject
            # for this view — while still paying the tracker subprocess.
            # Skipping them is deliberate, not a shortcut.
            flags = file_local_flags(data, include_settled=True, subject_pool="archive")
            print(_render(data, schema + flags, show_archived=True))
        else:
            flags = [] if args.no_reconcile else reconcile(data, include_settled=args.all)
            print(_render(data, schema + flags, show_all=args.all))
        return _EXIT_OK

    if args.command == "add":
        item = add_item(
            data, args.title, **_field_updates(args, data.get("project_path"))
        )
        done_echo = [f"add ok: {item['id']} {item['title']}"]
    elif args.command == "archive":
        moved = archive_items(data, args.item_ids)
        done_echo = [f"archive ok: {item['id']} {item['title']}" for item in moved]
    else:
        item = find_item(data, args.item_id)
        if item is None:
            held.drop()
            if any(i.get("id") == args.item_id for i in _archived(data)):
                print(
                    f"refused: item {args.item_id!r} is archived. "
                    f"Nothing was written.",
                    file=sys.stderr,
                )
            else:
                print(f"refused: no item with id {args.item_id!r}", file=sys.stderr)
            return _EXIT_REFUSED
        update_item(
            item, title=args.title,
            **_field_updates(args, data.get("project_path")),
        )
        done_echo = [f"set ok: {item['id']} {item['title']}"]

    problems = save(data, path)
    if problems:
        held.drop()
        print("refused, nothing written:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return _EXIT_REFUSED

    for line in done_echo:
        print(line)
    return _EXIT_OK


def _field_updates(
    args: argparse.Namespace, project_path: Any = None
) -> Dict[str, Any]:
    """Namespace to item fields. `none` clears; an unpassed flag leaves the
    field alone. The clear rides _CLEAR rather than None, because None is
    already how an unpassed flag reaches _apply_fields.

    A LIST FIELD CLEARS THE SAME WAY, because `action="append"` cannot produce
    an empty list and omitting the flag means "leave it" — so without this,
    removing a dependency meant hand-editing a file whose whole design says
    the user never hand-edits it.

    THE REF IS NORMALISED HERE, the single choke point both `add` and `set`
    route through — see `_normalise_ref`. `project_path` is the backlog's own,
    so the repository a URL is compared against is this project's.
    """
    ref = getattr(args, "ref", None)
    if ref is not None and len(ref) > _REF_MAX_LENGTH:
        # REFUSED, never truncated: a truncated ref is a different ref.
        raise BacklogWriteError(
            f"the ref is {len(ref)} characters long; the limit is "
            f"{_REF_MAX_LENGTH}. Nothing was written."
        )
    normalised_ref = None if ref is None else (
        _CLEAR if ref.lower() == "none" else _normalise_ref(ref, project_path)
    )
    return {
        "status": getattr(args, "status", None),
        "rank": getattr(args, "rank", None),
        "ref": normalised_ref,
        "plan": getattr(args, "plan", None),
        "note": getattr(args, "note", None),
        "memory": getattr(args, "memory", None),
        "blocked_by": _list_field(args, "blocked_by"),
        "batch_with": _list_field(args, "batch_with"),
        "exclusive_with": _list_field(args, "exclusive_with"),
    }


def _normalise_ref(ref: str, project_path: Any = None) -> str:
    """The ref as stored: the bare number when it certainly addresses THIS
    repository, else byte-identical.

    Collapses only `N`, `#N`, and a github.com issue or pull link whose owner
    and name match this repository's `origin` slug (`_classify_ref` decides
    what the ref is, as it does on the read side). Everything else — a link to
    another repository, a Jira or Linear URL ending in digits, `owner/repo#N`,
    a Linear key, an out-of-range number, an arbitrary string — is stored
    verbatim, because the qualifier IS the meaning: collapsing it would
    silently re-target the ref at this repository's issue of the same number.
    The read side looks a link to another github.com repository up in THAT
    repository.

    NO NETWORK ON A WRITE, AND NO GH_REPO: the slug comes from the `origin`
    remote only (`_origin_repo_slug`), never `gh repo view`, and never the
    transient `GH_REPO`, which a stored ref outlives. When the origin slug
    cannot be read, a link is stored verbatim. Write-time only; existing
    stores normalise on their next touch, never by migration.

    STORES WRITTEN BEFORE THIS RULE may already hold bare numbers collapsed
    from links to OTHER repositories or trackers: the old write path took any
    URL's trailing digits. The qualifier is gone, so no read can recover it —
    such a ref is checked as this repository's issue of that number, and a
    done or abandoned verdict on it is worth re-checking by hand.
    """
    kind = _classify_ref(ref)
    if kind.kind == _KIND_BARE:
        return str(kind.number)
    if kind.kind != _KIND_GITHUB:
        return ref
    slug = _origin_repo_slug(project_path)
    if slug is None or not _ref_targets_repo(ref, *slug):
        return ref
    return str(kind.number)


def _list_field(args: argparse.Namespace, name: str) -> Any:
    """A repeated flag's value: _CLEAR for `none`, the list otherwise.

    MIXING `none` WITH AN ID IS REFUSED rather than resolved. `--blocked-by
    none --blocked-by x1` reads as "clear then add" to one person and "add,
    and one of them is literally none" to another, and either silently does
    something the other did not ask for. Refusing costs one retype; guessing
    costs a relationship the user did not mean to change.
    """
    values = getattr(args, name, None)
    if values is None:
        return None
    clears = [v for v in values if v.lower() == "none"]
    if clears and len(values) > 1:
        raise BacklogWriteError(
            f"--{name.replace('_', '-')} takes ids OR the single value "
            f"'none' to clear, not both. Nothing was written."
        )
    return _CLEAR if clears else values


def _render(
    data: Dict[str, Any],
    flags: Sequence[str],
    show_all: bool = False,
    show_archived: bool = False,
) -> str:
    """The `show` report. BOUNDS THE REPORT, NOT THE STORE.

    SETTLED items are omitted by default because `show` is read every time and
    its readability is what degrades, while keeping every item costs about a
    millisecond. Hiding `dropped` is not a bonus alongside hiding `done` — it
    is the half that makes the status do its job, because the case for adding
    it was that a mistaken item clutters the ranked list forever, and that
    stays true if `show` keeps displaying it.

    THE HIDDEN COUNT IS NOT OPTIONAL: an omission the reader cannot see is a
    lie by another route, the same defect as a message naming a cause it did
    not establish. It names the categories SEPARATELY rather than summing —
    four done items is a working project and four dropped ones is a project
    that keeps abandoning things, and those want different responses.

    `show_archived` renders the ARCHIVE instead of the live list — the same
    comparator and line format over `_archived(data)`, with the header naming
    the view. The live views carry the archived-count line whenever the
    archive is non-empty, so the archive is named on every report: an archive
    nothing mentions is a file nobody reads, and its rot is silent.
    """
    header = f"{data.get('project')} — {data.get('project_path')}"
    if show_archived:
        header += " (archive)"
    lines = [header]
    shown = _archived(data) if show_archived else _items(data)
    hidden = {}
    if not show_all and not show_archived:
        hidden = {
            status: sum(1 for i in shown if i.get("status") == status)
            for status in sorted(SETTLED)
        }
        hidden = {status: n for status, n in hidden.items() if n}
        shown = [i for i in shown if i.get("status") not in SETTLED]
    items = sorted(
        shown,
        # Four keys, not three: SETTLED items sort last regardless of rank,
        # because rank orders WORK TO DO and a settled item has none. Without
        # the first key a dropped item with rank 1 outranks a planned item
        # with rank 2. The fourth decides a rank tie by AGE — date-only ISO
        # strings sort lexicographically, which is chronologically — so the
        # oldest item wins rather than the tie falling silently through to
        # file order. A missing or NON-STRING `added` keys as "" and sorts
        # FIRST in its tie group: the loud choice, surfacing a non-conforming
        # item instead of burying it — and the isinstance test, not `or ""`,
        # because a truthy non-string (an int from a hand-edit) would
        # TypeError the comparison against a string sibling. Beyond equal
        # full keys, stable file order stands.
        key=lambda item: (
            item.get("status") in SETTLED,
            item.get("status") != "active",
            _rank_of(item),
            item.get("added") if isinstance(item.get("added"), str) else "",
        ),
    )
    # The id is emitted for the AGENT, which needs it as the argument to `set`.
    # `add` echoes it once at creation, and that echo is gone by the next
    # session — so without it here a later session, which is the only kind this
    # backlog exists for, has no route to any id at all. The rule that it is
    # never cited to the USER lives in commands/next.md and is unaffected.
    for item in items:
        lines.append(
            f"  [{item.get('status')}] {item.get('title')}"
            + (f"  ref={item.get('ref')}" if item.get("ref") else "")
            + (f"  plan={item.get('plan')}" if item.get("plan") else "")
            + f"  [id={item.get('id')}]"
        )
        if item.get("note"):
            lines.append(f"      note: {item['note']}")
    if not items:
        lines.append("  (no items)")
    if hidden:
        # A category absent at zero, and the whole line absent when nothing is
        # hidden — the one omission here that is honest, because the reader is
        # missing nothing.
        # NO NOUN: "1 done and 1 dropped items" is wrong and "item" is wrong
        # at two categories of one each, so the count word is the trap. Naming
        # the statuses alone has nothing to agree with.
        parts = " and ".join(f"{n} {status}" for status, n in hidden.items())
        lines.append(f"  {parts} hidden (--all to show)")
    if not show_archived:
        # The archive's permanent presence on the read path: counted and its
        # flag advertised in BOTH live views whenever it is non-empty, absent
        # entirely when empty. Same no-noun trick as the hidden line.
        archived = _archived(data)
        if archived:
            lines.append(f"  {len(archived)} archived (--archived to show)")
    lines.append("")
    lines.append(f"{len(flags)} flag(s):" if flags else "no drift found")
    lines.extend(f"  {flag}" for flag in flags)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _as_text(value: Any) -> Optional[str]:
    return None if value is None else str(value)


def _is_newer(candidate: Any, baseline: Any) -> bool:
    """Strictly LATER CALENDAR DAY, not later instant.

    `touched` is stored as a date, so it parses to midnight UTC, while a memory
    record's `updated_at` carries a real time. Comparing them as instants made
    ANY record updated later the same day compare greater — so an item linked
    this morning reported "the record changed after it was linked" on its very
    next reconcile. The natural workflow makes that the common case rather than
    the edge one: you link a record and keep working on the same material, so
    the flag fired on exactly the items under active work.

    Comparing days costs the within-day signal, which is the cheapest one to
    lose: a same-day change is one the user was present for, and a change on any
    later day still flags. The alternative was storing `touched` at full
    precision, which changes the stored shape and would have to take `added`
    with it for consistency — a schema change to recover a signal nobody needs.
    """
    left, right = as_datetime(candidate), as_datetime(baseline)
    return left is not None and right is not None and left.date() > right.date()


def _rank_of(item: Dict[str, Any]) -> float:
    rank = item.get("rank")
    return float(rank) if isinstance(rank, (int, float)) else float("inf")


def _label(item: Dict[str, Any]) -> str:
    return str(item.get("title") or item.get("id") or "?")


if __name__ == "__main__":
    raise SystemExit(main())
