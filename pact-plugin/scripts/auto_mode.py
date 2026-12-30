#!/usr/bin/env python3
"""Deterministic core of PACT-native auto-mode: policy, state, selection, gate.

Location: pact-plugin/scripts/auto_mode.py

Summary: The only writer of auto-mode state and the only source of gate
allow/deny decisions. The orchestrator command (/PACT:auto-mode) follows
PACT's workflow commands and calls this script for every deterministic
decision. All facts (policy, repository, GitHub, local checks) are read fresh
or fail closed, except a failed PR-state read: a merge-ready issue's PR whose
`gh pr view <n> --json state,mergedAt` read fails is recorded as `UNKNOWN`,
leaving the issue unsettled and retryable rather than denying. A non-JSON
exit 1 is unreadable too, never a decision.

Usage:
  python3 "{plugin_root}/scripts/auto_mode.py" <subcommand> [flags]

Globals (accepted before or after the subcommand):
  --repo <path>        repository path (default: cwd); job worktree accepted
  --state-dir <path>   state root override (default:
                       ~/.claude/pact-auto-mode/<host>/<owner>/<repo>/)
  --policy-ref <ref>   read the policy from a git ref instead of the live
                       default-branch tip (tests/offline seam; requires
                       PACT_AUTO_MODE_ALLOW_POLICY_REF=1)

Subcommands: policy, begin, end, heartbeat, select, job, job-end, check,
review, gate, park, answer, status, dry-run, digest.

Output: exactly one JSON object on stdout; stderr is diagnostics only.

Exit codes:
  0  done, decision allow, or no item (action: none)
  1  deny or refusal; JSON carries reasons[]
  2  command-line misuse; JSON {"error": "usage", "detail": ...}
  3  unreadable/unwritable fact or state; JSON {"error": <code>, "detail": ...}

Decision reasons (exit 1): moved_head, moved_base, missing_recorded_base,
missing_recorded_pr, missing_gate_allow, stale_gate_allow, non_default_base,
pr_not_open, boundary:<class>, check_failed, review_not_merge_ready,
receipt_missing, policy_malformed, policy_changed, untrusted_author,
motion_disabled, cap_reached, parked_skip, lease_held, lease_lost.

Select outcomes (exit 0): action none carries reason nothing_actionable,
parked_skip, or cap_reached (parked_skip and cap_reached are also exit-1
reasons when cmd_job refuses);
skipped entries carry reasons such as non_default_base, parked_skip,
untrusted_author. Stale merge-ready entries in status/digest carry moved_head,
moved_base, non_default_base, policy_changed, gate_denied.

Exit-3 error codes: policy_unreadable, gh_unreadable, main_health_unreadable,
security_source_unreadable, report_unreadable, ledger_corrupt,
state_unwritable, ref_unreadable (and unexpected_error for a crash, which the
orchestrator treats as unreadable).

Policy safety: policy is read only from the live default-branch tip via the
GitHub contents API (or the env-gated tests/offline --policy-ref seam); a
change under review can never loosen the rule that judges it. Receipts pin
head, live base-branch tip, and policy_sha. The gate always evaluates the
boundary classifier.
"""

from __future__ import annotations

import argparse
import base64
import bisect
import difflib
import fcntl
import fnmatch
import getpass
import hashlib
import json
import os
import posixpath
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import tomllib
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

# `shared.paths` is loaded by explicit append so stdlib names keep priority on
# sys.path (see check_pin_caps.py's import note).
_HOOKS_DIR = Path(__file__).resolve().parent.parent / "hooks"
if str(_HOOKS_DIR) not in sys.path:
    sys.path.append(str(_HOOKS_DIR))

from shared.paths import get_auto_mode_dir  # noqa: E402
from shared.project_scope import git_env_without_location  # noqa: E402

CANONICAL_MOTIONS = ("main-red", "bugs", "security", "backlog", "stack", "climb", "create")
LEASE_TTL_SECONDS = 3 * 60 * 60
LEASE_TTL = timedelta(seconds=LEASE_TTL_SECONDS)
CHECK_TIMEOUT_HEADROOM_SECONDS = 30

STAGES = ("planned", "implemented", "reviewed")
JOB_OUTCOMES = ("merge-ready", "parked", "denied", "abandoned")
PARK_NEEDS = ("owner", "boundary", "access", "later")
REVIEW_VERDICTS = ("merge-ready", "changes-requested")
SECURITY_SOURCES = ("issues", "alerts", "off")

PINNED_POLICY_PATH = ".pact/auto-mode.toml"

BOUNDARY_CLASS_ORDER = (
    "permissions",
    "data_deletion_or_migration",
    "secrets",
    "billing",
    "releases",
    "major_updates",
    "fewer_tests",
    "ci_scripts_instructions",
    "judges",
    "policy_extra",
    "unclassified",
)

GATE_REASON_ORDER = (
    "moved_head",
    "moved_base",
    "missing_recorded_base",
    "policy_changed",
    "untrusted_author",
    "receipt_missing",
    "check_failed",
    "review_not_merge_ready",
)

POLICY_TOP_KEYS = frozenset(
    {
        "schema_version",
        "motions",
        "open_pr_cap",
        "trusted_authors",
        "checks",
        "judges",
        "boundary_extra_paths",
        "rules",
        "security_source",
        "security_label",
        "motion_labels",
        "climb_targets",
        "main_red_local_checks",
    }
)
POLICY_REQUIRED_KEYS = frozenset(
    {
        "schema_version",
        "motions",
        "open_pr_cap",
        "trusted_authors",
        "checks",
        "judges",
        "boundary_extra_paths",
        "rules",
    }
)
CHECK_KEYS = frozenset({"name", "run", "paths", "timeout_seconds"})
CLIMB_TARGET_KEYS = frozenset({"id", "title"})
MOTION_LABEL_KEYS = frozenset({"bugs", "security", "backlog", "stack"})

PERMISSION_GLOBS = (
    ".claude/settings*.json",
    ".claude-plugin/**",
    "pact-plugin/.claude-plugin/**",
    "**/CODEOWNERS",
    "**/permissions*.{json,yaml,yml,toml}",
    "**/*.rego",
    "**/iam/**",
    "**/policies/**",
)

DATA_DELETION_PATH_GLOBS = (
    "**/migrations/**",
    "**/*.sql",
    "pact-plugin/skills/pact-memory/scripts/**",
    "pact-plugin/hooks/shared/backlog*.py",
    "pact-plugin/scripts/archive_pin.py",
    "pact-plugin/scripts/memory_repair/**",
    "pact-plugin/scripts/memory_reachability.py",
)

SECRET_PATH_GLOBS = (
    "**/.env",
    "**/.env.*",
    "**/*.pem",
    "**/*.key",
    "**/*.p12",
    "**/*.pfx",
    "**/secrets/**",
    "**/credentials/**",
    "pact-plugin/telegram/**",
    "pact-plugin/hooks/git_commit_check.py",
    "pact-plugin/skills/pact-security-patterns/**",
)

RELEASE_PATHS = frozenset(
    {
        "CHANGELOG.md",
        ".github/workflows/release.yml",
        ".github/scripts/check-release-notes.sh",
        ".claude-plugin/marketplace.json",
        "pact-plugin/.claude-plugin/plugin.json",
        "README.md",
        "pact-plugin/README.md",
    }
)

# _is_major_update_manifest parses any *requirements*.txt/.in or
# constraints*.txt/.in basename anywhere, or any .txt/.in file under a
# requirements/ directory segment, except bench task fixture paths
# (bench/tasks/*/fixture/**); the broad *requirements*.txt match, including
# names like requirementsy.txt, is accepted breadth. These exact paths remain
# explicit allowlist entries.
MAJOR_UPDATE_EXACT_PATHS = frozenset(
    {"bench/constraints.txt", "pact-plugin/telegram/requirements.txt"}
)
MAJOR_UPDATE_BASENAMES = frozenset(
    {
        "pyproject.toml",
        "constraints-ci.in",
        "constraints-ci.txt",
        "package.json",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "pnpm-lock.yaml",
        "pnpm-workspace.yaml",
        "yarn.lock",
        "Cargo.toml",
        "Cargo.lock",
        "go.mod",
        "go.sum",
        "poetry.lock",
        "uv.lock",
        "Pipfile.lock",
        "Pipfile",
    }
)

_RELEASE_PATHS_CASEFOLDED = frozenset(path.casefold() for path in RELEASE_PATHS)
_MAJOR_UPDATE_EXACT_PATHS_CASEFOLDED = frozenset(
    path.casefold() for path in MAJOR_UPDATE_EXACT_PATHS
)
_MAJOR_UPDATE_BASENAMES_CASEFOLDED = frozenset(
    name.casefold() for name in MAJOR_UPDATE_BASENAMES
)
_PINNED_POLICY_PATH_CASEFOLDED = PINNED_POLICY_PATH.casefold()

TEST_PATH_GLOBS = (
    "**/test_*.py",
    "**/*_test.py",
    "**/tests/**",
    "bench/tests/**",
    "pact-plugin/skills/*/test_*.py",
    "**/*_test.go",
    "**/*.test.ts",
    "**/*.test.tsx",
    "**/*.test.js",
    "**/*.test.jsx",
    "**/*.test.mjs",
    "**/*.test.cjs",
    "**/*.spec.ts",
    "**/*.spec.tsx",
    "**/*.spec.js",
    "**/*.spec.jsx",
    "**/*.spec.mjs",
    "**/*.spec.cjs",
    "**/__tests__/**",
    "**/*_spec.rb",
    "**/*_test.rb",
    "**/*Test.java",
    "**/*Tests.java",
    "**/*Test.cs",
    "**/*Tests.cs",
    "**/*Test.php",
)

# Java/C#/PHP test suffixes are case-sensitive: Contest.java / Contest.cs /
# Apptest.php are not tests even though the boundary matcher defaults to
# case-insensitive globs.
_CASE_SENSITIVE_TEST_PATH_GLOBS = frozenset(
    {
        "**/*Test.java",
        "**/*Tests.java",
        "**/*Test.cs",
        "**/*Tests.cs",
        "**/*Test.php",
    }
)

CI_SCRIPT_JUDGE_GLOBS = (
    ".github/**",
    ".claude/**",
    ".cursor/**",
    ".venv",
    ".venv/**",
    "**/.venv",
    "scripts/**",
    "pact-plugin/scripts/**",
    "pact-plugin/hooks/**",
    "pact-plugin/.mcp.json",
    ".mcp.json",
    "pact-plugin/tests/**",
    "pact-plugin/conftest.py",
    "pact-plugin/pyrightconfig.json",
    "pyrightconfig.json",
    # Top-level modules/packages under pact-plugin shadow stdlib or installed
    # imports (pact-plugin/pytest.py wins `python -m pytest` from that cwd);
    # anything there is executable input when a policy check runs.
    "pact-plugin/*.py",
    "pact-plugin/*/__init__.py",
    "pact-plugin/**/__init__.py",
    "*.py",
    "*/__init__.py",
    "tests/**/__init__.py",
    "**/tests/__init__.py",
    "**/tests/**/__init__.py",
    "pyproject.toml",
    "constraints-ci.in",
    "constraints-ci.txt",
    "pact-plugin/telegram/requirements.txt",
    "bench/constraints.txt",
    # pytest/python auto-loaded code and config in the trees checks execute in.
    # Ruff discovers ruff.toml / .ruff.toml / pyproject.toml per linted path;
    # pytest 9.2 discovers pytest.toml / .pytest.toml / pytest.ini / .pytest.ini
    # / pyproject.toml / tox.ini / setup.cfg walking up from cwd and stops at
    # the first found. pytest 9.2 with a path argument (e.g. `pytest tests/`)
    # also selects a config found in the argument path (`tests/pytest.ini`,
    # `tests/pyproject.toml`) and moves rootdir there, so nested pytest config
    # files under tests trees are boundary globs. Nested pytest configs are
    # limited to pact-plugin, tests trees, and the bench test trees so bench
    # task fixture-root pyproject files do not become boundary.
    "conftest.py",
    "tests/conftest.py",
    "tests/**/conftest.py",
    "**/tests/conftest.py",
    "**/tests/**/conftest.py",
    "tests/**/pytest.ini",
    "tests/**/.pytest.ini",
    "tests/**/pytest.toml",
    "tests/**/.pytest.toml",
    "tests/**/tox.ini",
    "tests/**/setup.cfg",
    "tests/**/pyproject.toml",
    "**/tests/**/pytest.ini",
    "**/tests/**/.pytest.ini",
    "**/tests/**/pytest.toml",
    "**/tests/**/.pytest.toml",
    "**/tests/**/tox.ini",
    "**/tests/**/setup.cfg",
    "**/tests/**/pyproject.toml",
    "tests/**/pytest.py",
    "**/tests/**/pytest.py",
    "bench/tasks/conftest.py",
    "bench/tasks/pytest.py",
    "bench/tests/**/conftest.py",
    "bench/tests/**/pytest.py",
    "bench/tests/**/pytest.ini",
    "bench/tests/**/.pytest.ini",
    "bench/tests/**/pytest.toml",
    "bench/tests/**/.pytest.toml",
    "bench/tests/**/tox.ini",
    "bench/tests/**/setup.cfg",
    "bench/tests/**/pyproject.toml",
    "bench/tasks/*/hidden_tests/**/conftest.py",
    "bench/tasks/*/hidden_tests/**/pytest.py",
    "bench/tasks/*/hidden_tests/**/pytest.ini",
    "bench/tasks/*/hidden_tests/**/.pytest.ini",
    "bench/tasks/*/hidden_tests/**/pytest.toml",
    "bench/tasks/*/hidden_tests/**/.pytest.toml",
    "bench/tasks/*/hidden_tests/**/tox.ini",
    "bench/tasks/*/hidden_tests/**/setup.cfg",
    "bench/tasks/*/hidden_tests/**/pyproject.toml",
    ".gitattributes",
    "**/.gitattributes",
    ".gitignore",
    "**/.gitignore",
    ".ignore",
    "**/.ignore",
    "pytest.ini",
    "pytest.toml",
    ".pytest.toml",
    ".pytest.ini",
    "ruff.toml",
    ".ruff.toml",
    "setup.cfg",
    "tox.ini",
    "sitecustomize.py",
    "usercustomize.py",
    "*.pth",
    "pact-plugin/**/conftest.py",
    "pact-plugin/**/pytest.ini",
    "pact-plugin/**/pytest.toml",
    "pact-plugin/**/.pytest.toml",
    "pact-plugin/**/.pytest.ini",
    "pact-plugin/**/ruff.toml",
    "pact-plugin/**/.ruff.toml",
    "pact-plugin/**/pyproject.toml",
    "pact-plugin/**/setup.cfg",
    "pact-plugin/**/tox.ini",
    "pact-plugin/**/sitecustomize.py",
    "pact-plugin/**/usercustomize.py",
    "pact-plugin/**/*.pth",
)

STACK_DEPENDENCY_BOT_LOGINS = ("dependabot[bot]", "renovate[bot]")

SHA_RE = re.compile(r"^[0-9a-fA-F]{40}\Z")
SLUG_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+\Z")
HOST_RE = re.compile(r"^[a-z0-9][a-z0-9.-]*\Z")

_DATA_DELETION_PATTERNS = (
    re.compile(r"DROP\s+(?:TABLE|COLUMN|DATABASE)\b", re.IGNORECASE),
    re.compile(r"TRUNCATE\s+TABLE\b", re.IGNORECASE),
    re.compile(r"DELETE\s+FROM\b", re.IGNORECASE),
    re.compile(r"delete_all", re.IGNORECASE),
    re.compile(r"destroy_all", re.IGNORECASE),
    re.compile(r"shutil\.rmtree", re.IGNORECASE),
    re.compile(r"os\.remove", re.IGNORECASE),
    re.compile(r"\.unlink\(", re.IGNORECASE),
    re.compile(r"git\s+rm\b", re.IGNORECASE),
)

_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]{0,128}PRIVATE KEY-----"),
    re.compile(
        r"(?i)(?:api[_-]?key|secret|password|access[_-]?token|access[_-]?key|private[_-]?key)\w{0,64}[\"']?\s{0,64}[:=]\s{0,64}"
        r'(?:"(?:[^"\\]|\\.){8,1024}"|'
        r"'(?:[^'\\]|\\.){8,1024}'|"
        r"(?!(?:[A-Za-z_][A-Za-z0-9_]{0,64}\.){0,64}[A-Za-z_][A-Za-z0-9_]{0,64}\s{0,64}[\(\[{])"
        r"(?=[A-Za-z0-9_+/=.!@#$%^&*~?|:\-]{0,1024}[0-9+/=!@#$%^&*~?|:\-])"
        r"[A-Za-z0-9_+/=.!@#$%^&*~?|:\-]{12,1024})"
    ),
    re.compile(r"\b(?:ghp_|gho_|github_pat_)\w{1,256}"),
    re.compile(
        r"\b"
        r"(?=[A-Z][A-Z0-9_]{0,64}[\"']?\s{0,64}[:=])"
        r"(?=(?:"
        r"[A-Z0-9_]*?(?:"
        r"CREDENTIALS(?!X)|CREDENTIAL(?!S|X)|"
        r"PASSWORD(?!LESS|ED|ING)|PASSWD|"
        r"SECRETS(?!AUCE)|SECRET(?!SAUCE|AR|ION|IVE|ED|ING|LY)|"
        r"TOKENS|TOKEN(?!IZ|ISM)|"
        r"PASSPHRASE|"
        r"(?:"
        r"(?<![A-Z])(?:KEYS|KEY)(?![A-Z])"
        r"|"
        r"(?<=[A-Z])(?<!MON)(?<!DON)(?<!TUR)(?<!HOC)(?<!JOC)"
        r"(?<!WHIS)(?<!TURN)(?<!HOT)(?<!LOW)(?<!PASS)(?<!SORT)"
        r"(?<!PRIMARY)(?<!FOREIGN)(?<!PUBLIC)(?<!SUPER)(?<!UNIQUE)"
        r"(?:KEYS|KEY(?!RING|ID))"
        r")"
        r")[A-Z0-9_]*?[\"']?\s{0,64}[:=]"
        r"|"
        r"[A-Z0-9_]*?(?<![A-Z0-9])(?<!BY_)(?:PASS|PWD|PW)[0-9]*"
        r"(?:_|[\"']?\s{0,64}[:=])"
        r"))"
        r"[A-Z][A-Z0-9_]{0,64}[\"']?\s{0,64}[:=]\s{0,64}"
        r"(?:"
        r'"(?:[^"\\]|\\.){8,1024}"|'
        r"'(?:[^'\\]|\\.){8,1024}'|"
        r"(?!(?:[A-Za-z_][A-Za-z0-9_]{0,64}\.){0,64}[A-Za-z_][A-Za-z0-9_]{0,64}\s{0,64}[\(\[{])"
        r"(?:"
        r"[A-Za-z]{12,1024}(?![A-Za-z0-9_])|"
        r"(?=[A-Za-z0-9_+/=.!@#$%^&*~?|:\-]{0,1024}[0-9+/=!@#$%^&*~?|:\-])"
        r"[A-Za-z0-9_+/=.!@#$%^&*~?|:\-]{12,1024}(?![A-Za-z0-9_])"
        r")"
        r")"
    ),
)


def _line_has_secret(line: str) -> bool:
    if (
        "PRIVATE KEY-----" in line
        and _SECRET_PATTERNS[0].search(line) is not None
    ):
        return True
    if (":" in line or "=" in line) and (
        _SECRET_PATTERNS[1].search(line) is not None
        or _SECRET_PATTERNS[3].search(line) is not None
    ):
        return True
    if any(
        token in line for token in ("ghp_", "gho_", "github_pat_")
    ) and _SECRET_PATTERNS[2].search(line) is not None:
        return True
    return False

_BILLING_RE = re.compile(
    r"(billing|payments?|stripe|subscriptions?|invoices?|checkout|pricing|charges?|refunds?)",
    re.IGNORECASE,
)

_VERSION_TOKEN_RE = re.compile(
    r"(?<![\w.])v?((?:\d+!)?\d+(?:\.\d+)*[A-Za-z0-9.+_-]*)"
)
_NO_VERSION_SPECS = frozenset({"*", "", "x", "latest", "next"})
_UNBOUNDED_MARKER = "\x00unbounded"
_VERSION_DIGIT_RUN_LIMIT = 4300
_VERSION_DIRECT_SUFFIXES = frozenset({"a", "b", "c", "rc", "dev", "post"})
_VERSION_PEP440_ALIAS_SUFFIXES = frozenset(
    {"alpha", "beta", "pre", "preview", "rev", "r"}
)
_SPEC_PROTOCOL_PREFIXES = (
    "workspace:",
    "file:",
    "link:",
    "portal:",
    "catalog:",
    "jsr:",
    "patch:",
    "git+",
    "git:",
    "github:",
    "gitlab:",
    "bitbucket:",
    "http://",
    "https://",
)
_METADATA_KEYS = frozenset(
    {
        "name",
        "description",
        "version",
        "author",
        "authors",
        "license",
        "homepage",
        "repository",
        "readme",
        "keywords",
        "dynamic",
        "type",
        "private",
        "main",
        "module",
        "types",
        "packagemanager",
        "title",
        "edition",
        "build-backend",
        "requires-python",
    }
)
_INLINE_DEP_KEYS = frozenset(
    {
        "version",
        "features",
        "optional",
        "default-features",
        "default_features",
        "workspace",
        "path",
        "git",
        "branch",
        "tag",
        "rev",
        "package",
        "registry",
        "public",
        "artifact",
        "lib",
        "extras",
        "markers",
        "python",
        "platform",
        "source",
        "url",
        "develop",
        "subdirectory",
        "allow-prereleases",
        "allow_prereleases",
    }
)
_KEY_VALUE_RE = re.compile(
    r"""^["']?([A-Za-z0-9_.@/\-]+)["']?\s*([:=])\s*(.+?)\s*$"""
)
_REQ_SPEC_RE = re.compile(
    r"""^["']?([A-Za-z0-9_.\-]+)\s*(?:\[[^\]]+\])?\s*(.*?)\s*["']?\s*$"""
)
_REQ_OP_RE = re.compile(r"^(?:==|>=|<=|~=|!=|>|<)")
_REQ_URL_RE = re.compile(
    r"""^["']?([A-Za-z0-9_.\-]+)\s*(?:\[[^\]]+\])?\s*@\s*(?P<payload>\S+)"""
)
_REQ_EXTRAS_HEAD_RE = re.compile(
    r"""^["']?[A-Za-z0-9_.\-]+\s*\[\s*([^\]]*?)\s*\]"""
)
_REQ_DIRECT_URL_SCHEMES = frozenset(
    {
        "https",
        "http",
        "ssh",
        "file",
        "git+https",
        "git+http",
        "git+ssh",
        "git+git",
        "git+file",
        "hg+https",
        "hg+http",
        "hg+ssh",
        "hg+static-http",
        "hg+file",
        "svn+https",
        "svn+http",
        "svn+ssh",
        "svn+svn",
        "svn+file",
        "bzr+https",
        "bzr+http",
        "bzr+ssh",
        "bzr+sftp",
        "bzr+ftp",
        "bzr+lp",
        "bzr+file",
    }
)
_YARN_VERSION_RE = re.compile(r"""^version\s+["']?([^\s"']+)["']?\s*$""")
_YARN_RESOLVED_RE = re.compile(
    r"""^resolved(?:\s+|:\s*)["']?([^\s"']+)["']?\s*$"""
)
_YARN_BERRY_RESOLUTION_RE = re.compile(
    r"""^resolution\s*:\s*["']?([^\s"']+)["']?\s*$"""
)
_YARN_BERRY_METADATA_RE = re.compile(
    r"^(?:languageName|linkType|conditions)\s*:\s*\S.*$"
)
_GO_REQUIRE_RE = re.compile(r"^require\s+(\S+)\s+(v\d\S*?)(?:\s+//.*)?$")
_GO_EXCLUDE_RE = re.compile(r"^exclude\s+(\S+)\s+(v\d\S*?)(?:\s+//.*)?$")
_GO_EXCLUDE_ENTRY_RE = re.compile(r"^\S+\s+v\d\S*?(?:\s+//.*)?$")
_GO_BLOCK_OPEN_RE = re.compile(
    r"^(require|replace|exclude|retract|godebug|tool)\s*\(\s*(?://.*)?$"
)
_GO_BLOCK_CLOSE_RE = re.compile(r"^\)\s*(?://.*)?$")
_GO_RETRACT_VERSION_RE = re.compile(r"^v\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.+-]+)?$")
_LINE_MANIFEST_KINDS = ("go_mod", "go_sum", "requirements")
_IMPORT_LINE_RE = re.compile(r"^(?:import\s|from\s+\S+\s+import\s)")


class UsageError(Exception):
    """Command-line misuse (exit 2)."""


class PolicyMalformedError(Exception):
    """Policy TOML/schema failure (exit 1, reasons: [policy_malformed])."""


class FactError(Exception):
    """An unreadable/unwritable fact or state (exit 3, error code)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class DenyError(Exception):
    """A refusal decision (exit 1, reasons[] plus optional payload)."""

    def __init__(self, reasons, payload=None):
        super().__init__(", ".join(reasons))
        self.reasons = list(reasons)
        self.payload = dict(payload or {})


class DiffParseError(ValueError):
    """Unified-diff text could not be parsed structurally (fail closed)."""


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso_z(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("empty timestamp")
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Small validators / identity helpers
# ---------------------------------------------------------------------------


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_sha(value) -> bool:
    return isinstance(value, str) and SHA_RE.match(value) is not None


def _validate_slug_segments(owner: str, name: str) -> None:
    for segment in (owner, name):
        if (
            not isinstance(segment, str)
            or segment in (".", "..")
            or SLUG_SEGMENT_RE.match(segment) is None
        ):
            raise FactError("gh_unreadable", f"invalid repository key segment {segment!r}")


def _validate_slug_path_segments(owner: str, name: str) -> None:
    """Validate an owner path (including nested groups) and repo name."""
    if not isinstance(owner, str):
        raise FactError("gh_unreadable", f"invalid repository key segment {owner!r}")
    for segment in (*owner.split("/"), name):
        if (
            not isinstance(segment, str)
            or segment in (".", "..")
            or SLUG_SEGMENT_RE.match(segment) is None
        ):
            raise FactError(
                "gh_unreadable",
                f"invalid repository key segment {segment!r}",
            )


def _parse_remote_url(url: str):
    """Parse host/owner-path/repo from an origin URL; None when unrecognized.

    Nested group paths keep every owner segment joined by "/", so
    host/group/sub/repo and host/other/sub/repo cannot share a state root.
    """
    url = (url or "").strip()
    if not url:
        return None
    if "://" in url:
        try:
            parts = urlsplit(url)
        except ValueError:
            return None
        host = (parts.hostname or "").lower()
        path = parts.path.strip("/")
    else:
        match = re.match(r"^(?:[^@/]+@)?([^:/]+):(.+)$", url)
        if not match:
            return None
        host = match.group(1).lower()
        path = match.group(2).strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    segments = [s for s in path.split("/") if s]
    if len(segments) < 2:
        return None
    return host, "/".join(segments[:-1]), segments[-1]


def _remote_url(repo: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            env=git_env_without_location(),
        )
    except (subprocess.TimeoutExpired, OSError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _remote_host(repo: Path) -> str:
    parsed = _parse_remote_url(_remote_url(repo))
    if parsed and HOST_RE.match(parsed[0]):
        return parsed[0]
    return "github.com"


def _host_from_url(url) -> str | None:
    """Host from an http(s) repository URL, or None when not a valid host."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    host = (parsed.hostname or "").lower()
    if not host or HOST_RE.match(host) is None:
        return None
    return host


def _norm_labels(labels) -> list[str]:
    out = []
    if isinstance(labels, list):
        for item in labels:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict) and isinstance(item.get("name"), str):
                out.append(item["name"])
    return out


def _norm_author(author) -> str:
    if isinstance(author, dict):
        login = author.get("login")
        return login if isinstance(login, str) else ""
    if isinstance(author, str):
        return author
    return ""


# ---------------------------------------------------------------------------
# Subprocess wrappers (fail closed: any unexpected failure is an exception)
# ---------------------------------------------------------------------------


def _gh_json(repo: Path, args, *, code: str = "gh_unreadable", timeout: int = 30):
    try:
        proc = subprocess.run(
            ["gh", *args],
            cwd=str(repo),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=git_env_without_location(),
        )
    except subprocess.TimeoutExpired:
        raise FactError(code, f"gh {' '.join(args)} timed out after {timeout}s")
    except (FileNotFoundError, OSError) as exc:
        raise FactError(code, f"gh {' '.join(args)} could not run: {exc}")
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().replace("\n", " ")[:300]
        raise FactError(code, f"gh {' '.join(args)} failed (rc={proc.returncode}): {detail}")
    try:
        return json.loads(proc.stdout)
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise FactError(code, f"gh {' '.join(args)} returned invalid JSON: {exc}")


def _git(repo: Path, args, *, code: str = "ref_unreadable", timeout: int = 60, text: bool = False):
    cmd = ["git", "-C", str(repo), *args]
    kwargs = {"capture_output": True, "timeout": timeout, "text": text}
    if text:
        kwargs["encoding"] = "utf-8"
        kwargs["errors"] = "replace"
    try:
        return subprocess.run(cmd, env=git_env_without_location(), **kwargs)
    except subprocess.TimeoutExpired:
        raise FactError(code, f"git {' '.join(args)} timed out after {timeout}s")
    except (FileNotFoundError, OSError) as exc:
        raise FactError(code, f"git {' '.join(args)} could not run: {exc}")


# ---------------------------------------------------------------------------
# Glob matching (repo-root-relative POSIX paths; ** matches any segments)
# ---------------------------------------------------------------------------


_MAX_GLOB_BRACE_DEPTH = 16
_MAX_GLOB_BRACE_EXPANSIONS = 256
_MAX_GLOB_BRACE_STEPS = 2048


class _GlobExpansionError(ValueError):
    """A policy glob brace pattern exceeds the bounded expansion budget."""


def _brace_expand(pattern: str) -> list[str]:
    results: list[str] = []
    steps = 0

    def expand(part: str, depth: int) -> None:
        nonlocal steps
        steps += 1
        if depth > _MAX_GLOB_BRACE_DEPTH or steps > _MAX_GLOB_BRACE_STEPS:
            raise _GlobExpansionError("brace expansion limit exceeded")
        match = re.search(r"\{([^{}]*)\}", part)
        if match is None:
            results.append(part)
            if len(results) > _MAX_GLOB_BRACE_EXPANSIONS:
                raise _GlobExpansionError("brace expansion limit exceeded")
            return
        for alternative in match.group(1).split(","):
            expand(
                part[: match.start()] + alternative + part[match.end() :],
                depth + 1,
            )

    expand(pattern, 0)
    return results


def _glob_regex_source(pattern: str) -> str:
    regex_parts = ["^"]
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            if pattern[index : index + 3] == "**/":
                regex_parts.append("(?:.*/)?")
                index += 3
                continue
            if pattern[index : index + 2] == "**":
                regex_parts.append(".*")
                index += 2
                continue
            regex_parts.append("[^/]*")
            index += 1
            continue
        if char == "?":
            regex_parts.append("[^/]")
            index += 1
            continue
        if char == "[":
            close = pattern.find("]", index + 1)
            if close == -1:
                regex_parts.append(re.escape(char))
                index += 1
                continue
            inner = pattern[index + 1 : close]
            if inner.startswith("!"):
                inner = "^" + inner[1:]
            regex_parts.append("[" + inner + "]")
            index = close + 1
            continue
        regex_parts.append(re.escape(char))
        index += 1
    regex_parts.append("$")
    return "".join(regex_parts)


def _glob_match_one(
    pattern: str, path: str, *, case_insensitive: bool = False
) -> bool:
    flags = re.DOTALL | (re.IGNORECASE if case_insensitive else 0)
    return re.match(_glob_regex_source(pattern), path, flags) is not None


def _validate_glob_pattern(pattern: str) -> str | None:
    """Return an error string when any brace expansion fails to compile."""
    try:
        expanded_patterns = _brace_expand(pattern)
    except _GlobExpansionError as exc:
        return str(exc)
    for expanded in expanded_patterns:
        try:
            re.compile(_glob_regex_source(expanded), re.DOTALL)
        except re.error as exc:
            return str(exc)
    return None


def _validate_glob_list(globs, label: str) -> str | None:
    for pattern in globs:
        detail = _validate_glob_pattern(pattern)
        if detail is not None:
            return f"{label} glob {pattern} is invalid: {detail}"
    return None


def glob_match(pattern: str, path: str, *, case_insensitive: bool = False) -> bool:
    return any(
        _glob_match_one(expanded, path, case_insensitive=case_insensitive)
        for expanded in _brace_expand(pattern)
    )


def _path_has_control_chars(path: str) -> bool:
    """True when a raw-diff path carries a newline or other control character."""
    return any(ord(char) < 0x20 or ord(char) == 0x7F for char in path)


def _boundary_matches_any(globs, path: str) -> bool:
    return any(
        glob_match(pattern, path, case_insensitive=True) for pattern in globs
    )


def _is_test_path(path: str) -> bool:
    return any(
        glob_match(
            pattern,
            path,
            case_insensitive=pattern not in _CASE_SENSITIVE_TEST_PATH_GLOBS,
        )
        for pattern in TEST_PATH_GLOBS
    )


_RUST_TEST_ATTR_WORD_RE = re.compile(r"\btest\b")
_RUST_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _rust_char_literal_end(line: str, pos: int):
    """Return the index after a closed Rust char literal at pos, or None."""
    if pos >= len(line) or line[pos] != "'":
        return None
    i = pos + 1
    if i >= len(line):
        return None
    if line[i] == "\\":
        i += 1
        if i >= len(line):
            return None
        esc = line[i]
        if esc in "'\"\\nrt0":
            i += 1
        elif esc == "x":
            if (
                i + 2 >= len(line)
                or line[i + 1] not in _RUST_HEX_DIGITS
                or line[i + 2] not in _RUST_HEX_DIGITS
            ):
                return None
            i += 3
        elif esc == "u":
            if i + 1 >= len(line) or line[i + 1] != "{":
                return None
            j = i + 2
            has_hex = False
            while j < len(line) and (
                line[j] in _RUST_HEX_DIGITS or line[j] == "_"
            ):
                if line[j] in _RUST_HEX_DIGITS:
                    has_hex = True
                j += 1
            if not has_hex or j >= len(line) or line[j] != "}":
                return None
            i = j + 1
        else:
            return None
    else:
        if line[i] == "'":
            return None
        i += 1
    if i < len(line) and line[i] == "'":
        return i + 1
    return None


def _rust_raw_string_start(line: str, pos: int):
    """Return (hash_count, after_open_quote) for a raw string at pos, or None."""
    if pos >= len(line):
        return None
    if pos > 0 and (line[pos - 1].isalnum() or line[pos - 1] in "_'"):
        return None
    if line.startswith("br", pos) or line.startswith("cr", pos):
        index = pos + 2
    elif line[pos] == "r":
        index = pos + 1
    else:
        return None
    hashes_start = index
    while index < len(line) and line[index] == "#":
        index += 1
    if index < len(line) and line[index] == '"':
        return index - hashes_start, index + 1
    return None


def _rust_raw_string_close(line: str, quote_pos: int, hashes: int):
    """Return the index after a matching raw-string close, or None."""
    if quote_pos >= len(line) or line[quote_pos] != '"':
        return None
    index = quote_pos + 1
    remaining = hashes
    while remaining and index < len(line) and line[index] == "#":
        index += 1
        remaining -= 1
    if remaining:
        return None
    return index


def _rust_scan_brackets(lines, *, skip_char_literals, state=None):
    """Tokenize bracket and attribute positions from Rust source lines."""
    tokens = []
    candidates = []
    candidate_token_indices = set()
    block_depth = 0
    in_string = False
    raw_hashes = None
    line_index = 0
    while line_index < len(lines):
        line = lines[line_index]
        pos = 0
        while pos < len(line):
            if raw_hashes is not None:
                if line[pos] == '"':
                    end = _rust_raw_string_close(line, pos, raw_hashes)
                    if end is not None:
                        raw_hashes = None
                        pos = end
                        continue
                pos += 1
                continue
            if block_depth:
                if line.startswith("/*", pos):
                    block_depth += 1
                    pos += 2
                elif line.startswith("*/", pos):
                    block_depth -= 1
                    pos += 2
                else:
                    pos += 1
                continue
            if in_string:
                if line[pos] == "\\":
                    pos += 2
                    continue
                if line[pos] == '"':
                    in_string = False
                pos += 1
                continue
            if line.startswith("//", pos):
                break
            if line.startswith("/*", pos):
                block_depth = 1
                pos += 2
                continue
            ch = line[pos]
            if ch == '"':
                in_string = True
                pos += 1
                continue
            if ch == "'" and skip_char_literals:
                end = _rust_char_literal_end(line, pos)
                if end is not None:
                    pos = end
                    continue
                pos += 1
                continue
            raw_start = _rust_raw_string_start(line, pos)
            if raw_start is not None:
                raw_hashes, pos = raw_start
                continue
            if ch == "#":
                inner = line.startswith("#![", pos)
                outer = line.startswith("#[", pos)
                if inner or outer:
                    open_len = 3 if inner else 2
                    candidates.append((line_index, pos, open_len))
                    token_index = len(tokens)
                    tokens.append((line_index, pos + open_len - 1, "["))
                    candidate_token_indices.add(token_index)
                    pos += open_len
                    continue
                pos += 1
                continue
            if ch in "([{)]}":
                tokens.append((line_index, pos, ch))
            pos += 1
        if raw_hashes is None:
            in_string = False
        line_index += 1
    if state is not None:
        state["unclosed_block_comment"] = block_depth > 0
        state["unclosed_raw_string"] = raw_hashes is not None
    return tokens, candidates, candidate_token_indices


def _rust_match_brackets(tokens, candidate_token_indices):
    """Match attribute openers to closers using the parent depth rule.

    Nested brackets consume a closer regardless of type, a non-']' closer at
    attribute depth one is ignored, and ']' at depth one closes the attribute.
    """
    matches = {}
    pending = []
    monotonic = []
    balance = 0
    for token_index, (token_line, token_col, ch) in enumerate(tokens):
        prefix_value = balance
        while monotonic and monotonic[-1][1] >= prefix_value:
            monotonic.pop()
        prev_less = monotonic[-1][0] if monotonic else -1
        monotonic.append((token_index, prefix_value))
        if ch == "]":
            while pending and pending[-1] >= prev_less:
                open_index = pending.pop()
                open_line, open_col, _ = tokens[open_index]
                matches[(open_line, open_col)] = (token_line, token_col)
        balance += 1 if ch in "([{" else -1
        if token_index in candidate_token_indices:
            pending.append(token_index)
    return matches


def _rust_bracket_matches(lines):
    """Precompute bracket matches and attribute openers in one scan.

    Matches each attribute opener with the parent depth rule. Raw strings
    skip their contents; normal strings end at line boundaries. An attribute
    that cannot close under char-literal skipping falls back to the parent's
    char-blind scan, so malformed input keeps parent parity without changing
    balanced char-literal attributes.
    """
    tokens, candidates, candidate_token_indices = _rust_scan_brackets(
        lines, skip_char_literals=True
    )
    matches = _rust_match_brackets(tokens, candidate_token_indices)
    candidate_keys = {
        (line, pos + open_len - 1) for line, pos, open_len in candidates
    }
    if not candidate_keys.issubset(matches) and any("'" in line for line in lines):
        alt_tokens, _, alt_indices = _rust_scan_brackets(
            lines, skip_char_literals=False
        )
        alt_matches = _rust_match_brackets(alt_tokens, alt_indices)
        for key in candidate_keys:
            if key not in matches and key in alt_matches:
                matches[key] = alt_matches[key]
    return matches, candidates


def _rust_attribute_code(
    lines, start_line, start_col, after_open, end_line, end_col
):
    """Return attribute text with comments removed and strings kept."""
    code_chars = list(lines[start_line][start_col:after_open])
    block_depth = 0
    in_string = False
    raw_hashes = None
    line_index = start_line
    pos = after_open
    while line_index <= end_line:
        line = lines[line_index]
        limit = end_col if line_index == end_line else len(line)
        while pos < limit:
            if raw_hashes is not None:
                if line[pos] == '"':
                    end = _rust_raw_string_close(line, pos, raw_hashes)
                    if end is not None and end <= limit:
                        code_chars.append(line[pos:end])
                        raw_hashes = None
                        pos = end
                        continue
                code_chars.append(line[pos])
                pos += 1
                continue
            if block_depth:
                if line.startswith("/*", pos):
                    block_depth += 1
                    pos += 2
                elif line.startswith("*/", pos):
                    block_depth -= 1
                    pos += 2
                else:
                    pos += 1
                continue
            if in_string:
                ch = line[pos]
                code_chars.append(ch)
                if ch == "\\" and pos + 1 < limit:
                    code_chars.append(line[pos + 1])
                    pos += 2
                    continue
                if ch == '"':
                    in_string = False
                pos += 1
                continue
            if line.startswith("//", pos):
                break
            if line.startswith("/*", pos):
                block_depth = 1
                pos += 2
                continue
            ch = line[pos]
            raw_start = _rust_raw_string_start(line, pos)
            if raw_start is not None and raw_start[1] <= limit:
                raw_hashes, after_quote = raw_start
                code_chars.append(line[pos:after_quote])
                pos = after_quote
                continue
            if ch == '"':
                in_string = True
                code_chars.append(ch)
                pos += 1
                continue
            if ch == "'":
                end = _rust_char_literal_end(line, pos)
                if end is not None and end <= limit:
                    code_chars.append(line[pos:end])
                    pos = end
                    continue
                code_chars.append(ch)
                pos += 1
                continue
            code_chars.append(ch)
            pos += 1
        if line_index == end_line:
            break
        line_index += 1
        code_chars.append("\n")
        pos = 0
        in_string = False
    return "".join(code_chars)


def _has_rust_test_marker(lines) -> bool:
    """True when diff lines carry a Rust test attribute marker.

    Uses one bracket-match scan over the line sequence; string escapes,
    comments, and char literals are skipped, and each attribute opener
    resolves its matching close without rescanning.
    """
    stripped_lines = [line.strip() for line in lines if isinstance(line, str)]
    matches, candidates = _rust_bracket_matches(stripped_lines)
    after = (0, -1)
    for line_index, start_col, open_len in candidates:
        if (line_index, start_col) < after:
            continue
        bracket_pos = start_col + open_len - 1
        end_pos = matches.get((line_index, bracket_pos))
        if end_pos is None:
            continue
        end_line, closer_col = end_pos
        attr_text = _rust_attribute_code(
            stripped_lines,
            line_index,
            start_col,
            start_col + open_len,
            end_line,
            closer_col + 1,
        )
        if _RUST_TEST_ATTR_WORD_RE.search(attr_text):
            return True
        after = (end_line, closer_col + 1)
    return False


def _rust_bracket_pairs(tokens):
    """Match bracket tokens strictly and report mismatched or unclosed ones."""
    openers = "([{"
    closers = {")": "(", "]": "[", "}": "{"}
    stack = []
    pairs = {}
    for line_index, col, ch in tokens:
        if ch in openers:
            stack.append((line_index, col, ch))
            continue
        opener = closers.get(ch)
        if opener is None:
            continue
        if not stack or stack[-1][2] != opener:
            return {}, True
        open_line, open_col, _ = stack.pop()
        pairs[(open_line, open_col)] = (line_index, col)
    if stack:
        return {}, True
    return pairs, False


def _rust_test_scope_lines(lines):
    """Return (scope line indexes, malformed) for Rust lines in test scope.

    Test scope covers attributed items whose attribute text carries the word
    `test` (for example `#[test] fn ...` or `#[cfg(test)] mod ...`), plus
    inner `#![...test...]` attributes applied to the enclosing block or file.
    Malformed bracket/comment/raw-string structure returns `(set(), True)`.
    """
    if any(not isinstance(line, str) for line in lines):
        return set(), True
    stripped = [line.strip() for line in lines]
    state = {}
    tokens, _, _ = _rust_scan_brackets(
        stripped, skip_char_literals=True, state=state
    )
    pairs, malformed = _rust_bracket_pairs(tokens)
    if (
        malformed
        or state.get("unclosed_block_comment")
        or state.get("unclosed_raw_string")
    ):
        return set(), True
    matches, candidates = _rust_bracket_matches(stripped)
    scope_lines = set()
    for line_index, start_col, open_len in candidates:
        bracket_pos = start_col + open_len - 1
        end_pos = matches.get((line_index, bracket_pos))
        if end_pos is None:
            continue
        end_line, closer_col = end_pos
        attr_text = _rust_attribute_code(
            stripped,
            line_index,
            start_col,
            start_col + open_len,
            end_line,
            closer_col + 1,
        )
        if not _RUST_TEST_ATTR_WORD_RE.search(attr_text):
            continue
        if open_len == 3:
            containing = [
                (open_pos, close_pos)
                for open_pos, close_pos in pairs.items()
                if open_pos <= (line_index, start_col) <= close_pos
            ]
            if containing:
                _, close_pos = max(containing, key=lambda item: item[0])
                scope_end = close_pos[0]
            else:
                scope_end = len(stripped) - 1
            scope_lines.update(range(line_index, scope_end + 1))
            continue
        attr_end = (end_line, closer_col)
        body_open = None
        for token_line, token_col, ch in tokens:
            if (token_line, token_col) <= attr_end:
                continue
            if ch == "{":
                body_open = (token_line, token_col)
                break
            if ch in (";", "}"):
                break
        if body_open is None:
            continue
        body_close = pairs.get(body_open)
        if body_close is None:
            return set(), True
        scope_lines.update(range(line_index, body_close[0] + 1))
    return scope_lines, False


def _rust_validate_line_positions(lines, diff_lines, positions):
    """Return validated 0-based positions or None if missing/inconsistent."""
    if not isinstance(positions, list) or len(positions) != len(diff_lines):
        return None
    validated = []
    for line, pos in zip(diff_lines, positions):
        if (
            isinstance(pos, bool)
            or not isinstance(pos, int)
            or not 0 <= pos < len(lines)
            or lines[pos] != line
        ):
            return None
        validated.append(pos)
    return validated


def _rust_map_diff_lines_to_positions(lines, diff_lines, candidates):
    """Map diff lines in order to unmatched content line positions."""
    mapped = []
    used = set()
    cursor = 0
    for line in diff_lines:
        found = None
        for index in range(cursor, len(candidates)):
            pos = candidates[index]
            if pos not in used and lines[pos] == line:
                found = pos
                cursor = index + 1
                used.add(pos)
                break
        if found is None:
            for pos in candidates:
                if pos not in used and lines[pos] == line:
                    found = pos
                    used.add(pos)
                    break
        mapped.append(found)
    return mapped


def _rust_diff_positions(
    old_lines,
    new_lines,
    deleted_lines,
    added_lines,
    deleted_positions,
    added_positions,
):
    """Associate deleted/added diff lines with old/new content line indices."""
    validated_deleted = _rust_validate_line_positions(
        old_lines, deleted_lines, deleted_positions
    )
    validated_added = _rust_validate_line_positions(
        new_lines, added_lines, added_positions
    )
    if validated_deleted is not None and validated_added is not None:
        return validated_deleted, validated_added
    matcher = difflib.SequenceMatcher(
        None, old_lines, new_lines, autojunk=False
    )
    old_unmatched = []
    new_unmatched = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("delete", "replace"):
            old_unmatched.extend(range(i1, i2))
        if tag in ("insert", "replace"):
            new_unmatched.extend(range(j1, j2))
    if validated_deleted is None:
        validated_deleted = _rust_map_diff_lines_to_positions(
            old_lines, deleted_lines, old_unmatched
        )
    if validated_added is None:
        validated_added = _rust_map_diff_lines_to_positions(
            new_lines, added_lines, new_unmatched
        )
    return validated_deleted, validated_added


def _rust_count_effective_lines_in_scope(
    lines, scope_lines, diff_lines, positions
):
    """Count effective diff lines whose mapped content line is in test scope."""
    count = 0
    for line, pos in zip(diff_lines, positions):
        if (
            isinstance(pos, bool)
            or not isinstance(pos, int)
            or pos not in scope_lines
            or not 0 <= pos < len(lines)
            or lines[pos] != line
            or not _is_effective_line(line)
        ):
            continue
        count += 1
    return count


def _is_release_path(path: str) -> bool:
    return path.casefold() in _RELEASE_PATHS_CASEFOLDED


def _is_stack_dependency_path(path: str) -> bool:
    if _is_bench_task_fixture(path, case_insensitive=True):
        return False
    name = path.rsplit("/", 1)[-1]
    return (
        name.casefold() == "pyproject.toml"
        or _is_requirements_manifest_basename(name, case_insensitive=True)
        or _is_requirements_directory_manifest(path, case_insensitive=True)
        or name.casefold()
        in {
            "package.json",
            "package-lock.json",
            "npm-shrinkwrap.json",
            "pnpm-lock.yaml",
            "pnpm-workspace.yaml",
            "yarn.lock",
            "cargo.toml",
            "cargo.lock",
            "go.mod",
            "go.sum",
            "poetry.lock",
            "uv.lock",
            "pipfile.lock",
            "pipfile",
            "constraints-ci.in",
        }
    )


def _is_bench_task_fixture(path: str, *, case_insensitive: bool = False) -> bool:
    segments = path.split("/")
    if case_insensitive:
        segments = [segment.casefold() for segment in segments]
    return (
        len(segments) >= 5
        and segments[0] == "bench"
        and segments[1] == "tasks"
        and bool(segments[2])
        and segments[3] == "fixture"
        and bool(segments[4])
    )


def _is_requirements_manifest_basename(
    name: str, *, case_insensitive: bool = False
) -> bool:
    if case_insensitive:
        name = name.casefold()
    return (
        fnmatch.fnmatchcase(name, "*requirements*.txt")
        or fnmatch.fnmatchcase(name, "*requirements*.in")
        or fnmatch.fnmatchcase(name, "constraints*.txt")
        or fnmatch.fnmatchcase(name, "constraints*.in")
    )


def _is_requirements_directory_manifest(
    path: str, *, case_insensitive: bool = False
) -> bool:
    if not isinstance(path, str):
        return False
    segments = path.split("/")
    if case_insensitive:
        segments = [segment.casefold() for segment in segments]
    if len(segments) < 2 or "requirements" not in segments[:-1]:
        return False
    name = path.rsplit("/", 1)[-1]
    if not name:
        return False
    lowered = name.lower()
    if lowered.endswith(".txt"):
        suffix_length = 4
    elif lowered.endswith(".in"):
        suffix_length = 3
    else:
        return False
    return bool(name[:-suffix_length].strip())


def _is_major_update_manifest_basename(name: str) -> bool:
    if _is_requirements_manifest_basename(name, case_insensitive=True):
        return True
    return name.casefold() in _MAJOR_UPDATE_BASENAMES_CASEFOLDED


def _is_major_update_manifest(path: str) -> bool:
    if _is_bench_task_fixture(path, case_insensitive=True):
        return False
    if path.casefold() in _MAJOR_UPDATE_EXACT_PATHS_CASEFOLDED:
        return True
    if _is_requirements_directory_manifest(path, case_insensitive=True):
        return True
    name = path.rsplit("/", 1)[-1]
    return _is_major_update_manifest_basename(name)


# ---------------------------------------------------------------------------
# Policy (TOML from the default-branch tip or --policy-ref)
# ---------------------------------------------------------------------------


def load_policy_text(text: str) -> dict:
    try:
        return tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError, RecursionError) as exc:
        raise PolicyMalformedError(f"TOML syntax error: {exc}")


def _string_list(value, label: str):
    if not isinstance(value, list):
        return None, f"{label} must be an array of strings"
    out = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            return None, f"{label} entries must be non-empty strings"
        out.append(item)
    return out, None


def validate_policy(doc) -> tuple[dict | None, str | None]:
    """Validate a parsed policy document; returns (effective, None) or (None, detail)."""
    if not isinstance(doc, dict):
        return None, "policy document must be a TOML table"
    unknown = sorted(key for key in doc if key not in POLICY_TOP_KEYS)
    if unknown:
        return None, f"unknown policy key(s): {', '.join(unknown)}"
    missing = sorted(key for key in POLICY_REQUIRED_KEYS if key not in doc)
    if missing:
        return None, f"missing required policy key(s): {', '.join(missing)}"

    schema_version = doc.get("schema_version")
    if not _is_int(schema_version) or schema_version != 1:
        return None, "schema_version must be the integer 1"

    motions = doc.get("motions")
    if not isinstance(motions, list) or not all(isinstance(m, str) for m in motions):
        return None, "motions must be an array of motion names"
    if len(set(motions)) != len(motions):
        return None, "motions must not contain duplicates"
    for motion in motions:
        if motion not in CANONICAL_MOTIONS:
            return None, f"unknown motion {motion!r}"
    order = [CANONICAL_MOTIONS.index(motion) for motion in motions]
    if order != sorted(order):
        return None, (
            "motions must keep the canonical order "
            "(main-red, bugs, security, backlog, stack, climb, create)"
        )

    open_pr_cap = doc.get("open_pr_cap")
    if not _is_int(open_pr_cap) or open_pr_cap < 0:
        return None, "open_pr_cap must be a non-negative integer"

    trusted_authors, err = _string_list(doc.get("trusted_authors"), "trusted_authors")
    if err:
        return None, err

    raw_checks = doc.get("checks")
    if not isinstance(raw_checks, list):
        return None, "checks must be an array of tables"
    checks = []
    seen_names = set()
    for index, raw in enumerate(raw_checks):
        if not isinstance(raw, dict):
            return None, f"checks[{index}] must be a table"
        extra_keys = sorted(key for key in raw if key not in CHECK_KEYS)
        if extra_keys:
            return None, f"checks[{index}] has unknown key(s): {', '.join(extra_keys)}"
        name = raw.get("name")
        run = raw.get("run")
        if not isinstance(name, str) or not name.strip():
            return None, f"checks[{index}].name must be a non-empty string"
        if name in seen_names:
            return None, f"duplicate check name {name!r}"
        seen_names.add(name)
        if not isinstance(run, str) or not run.strip():
            return None, f"checks[{index}].run must be a non-empty string"
        paths = raw.get("paths")
        if paths is not None:
            paths, err = _string_list(paths, f"checks[{index}].paths")
            if err:
                return None, err
            glob_err = _validate_glob_list(paths, f"checks[{index}].paths")
            if glob_err:
                return None, glob_err
            if not paths:
                return None, f"checks[{index}].paths must not be empty"
        timeout_seconds = raw.get("timeout_seconds", 1800)
        if not _is_int(timeout_seconds) or timeout_seconds <= 0:
            return None, f"checks[{index}].timeout_seconds must be a positive integer"
        if timeout_seconds > LEASE_TTL_SECONDS - CHECK_TIMEOUT_HEADROOM_SECONDS:
            return None, (
                f"checks[{index}].timeout_seconds must not exceed "
                f"{LEASE_TTL_SECONDS - CHECK_TIMEOUT_HEADROOM_SECONDS} "
                f"(leave {CHECK_TIMEOUT_HEADROOM_SECONDS}s headroom below the "
                f"{LEASE_TTL_SECONDS}s lease TTL)"
            )
        checks.append(
            {
                "name": name,
                "run": run,
                "paths": paths,
                "timeout_seconds": timeout_seconds,
            }
        )

    judges, err = _string_list(doc.get("judges"), "judges")
    if err:
        return None, err
    glob_err = _validate_glob_list(judges, "judges")
    if glob_err:
        return None, glob_err
    boundary_extra_paths, err = _string_list(
        doc.get("boundary_extra_paths"), "boundary_extra_paths"
    )
    if err:
        return None, err
    glob_err = _validate_glob_list(boundary_extra_paths, "boundary_extra_paths")
    if glob_err:
        return None, glob_err
    rules, err = _string_list(doc.get("rules"), "rules")
    if err:
        return None, err

    security_source = doc.get("security_source", "issues")
    if security_source not in SECURITY_SOURCES:
        return None, "security_source must be one of issues, alerts, off"
    security_label = doc.get("security_label", "type: security")
    if not isinstance(security_label, str) or not security_label.strip():
        return None, "security_label must be a non-empty string"

    raw_motion_labels = doc.get("motion_labels", {})
    if not isinstance(raw_motion_labels, dict):
        return None, "motion_labels must be a table"
    unknown_label_keys = sorted(
        key for key in raw_motion_labels if key not in MOTION_LABEL_KEYS
    )
    if unknown_label_keys:
        return None, f"motion_labels has unknown key(s): {', '.join(unknown_label_keys)}"
    label_defaults = {
        "bugs": ["type: bug", "bug"],
        "security": [security_label],
        "backlog": [],
        "stack": ["dependencies"],
    }
    motion_labels = {}
    for key in ("bugs", "security", "backlog", "stack"):
        if key in raw_motion_labels:
            values, err = _string_list(raw_motion_labels[key], f"motion_labels.{key}")
            if err:
                return None, err
            motion_labels[key] = values
        else:
            motion_labels[key] = list(label_defaults[key])

    raw_climb = doc.get("climb_targets", [])
    if not isinstance(raw_climb, list):
        return None, "climb_targets must be an array of tables"
    climb_targets = []
    climb_ids = set()
    for index, raw in enumerate(raw_climb):
        if not isinstance(raw, dict):
            return None, f"climb_targets[{index}] must be a table"
        extra_keys = sorted(key for key in raw if key not in CLIMB_TARGET_KEYS)
        if extra_keys:
            return None, f"climb_targets[{index}] has unknown key(s): {', '.join(extra_keys)}"
        target_id = raw.get("id")
        title = raw.get("title")
        if not isinstance(target_id, str) or not target_id.strip():
            return None, f"climb_targets[{index}].id must be a non-empty string"
        if re.fullmatch(r"[A-Za-z0-9._-]+", target_id) is None:
            return None, (
                f"climb_targets[{index}].id must match [A-Za-z0-9._-]+"
            )
        if target_id in climb_ids:
            return None, f"duplicate climb target id {target_id!r}"
        climb_ids.add(target_id)
        if not isinstance(title, str) or not title.strip():
            return None, f"climb_targets[{index}].title must be a non-empty string"
        climb_targets.append({"id": target_id, "title": title})

    main_red_local_checks = doc.get("main_red_local_checks", True)
    if not isinstance(main_red_local_checks, bool):
        return None, "main_red_local_checks must be a boolean"

    effective = {
        "schema_version": 1,
        "motions": list(motions),
        "open_pr_cap": open_pr_cap,
        "trusted_authors": trusted_authors,
        "checks": checks,
        "judges": judges,
        "boundary_extra_paths": boundary_extra_paths,
        "rules": rules,
        "security_source": security_source,
        "security_label": security_label,
        "motion_labels": motion_labels,
        "climb_targets": climb_targets,
        "main_red_local_checks": main_red_local_checks,
    }
    return effective, None


def _gh_repo_info(repo: Path) -> dict:
    data = _gh_json(
        repo,
        ["repo", "view", "--json", "nameWithOwner,defaultBranchRef,url"],
        code="gh_unreadable",
        timeout=30,
    )
    if not isinstance(data, dict):
        raise FactError("gh_unreadable", "gh repo view returned a non-object")
    slug = data.get("nameWithOwner")
    if not isinstance(slug, str) or slug.count("/") != 1:
        raise FactError("gh_unreadable", "gh repo view response missing nameWithOwner")
    owner, name = slug.split("/", 1)
    _validate_slug_segments(owner, name)
    default_ref = data.get("defaultBranchRef")
    branch = default_ref.get("name") if isinstance(default_ref, dict) else None
    if not isinstance(branch, str) or not branch:
        raise FactError("gh_unreadable", "gh repo view response missing defaultBranchRef.name")
    return {
        "owner": owner,
        "repo": name,
        "slug": slug,
        "default_branch": branch,
        "host": _host_from_url(data.get("url")) or _remote_host(repo),
    }


def _parse_and_validate_policy(text: str, policy_sha: str, policy_tip: str, source: str) -> dict:
    doc = load_policy_text(text)
    effective, detail = validate_policy(doc)
    if detail is not None:
        raise PolicyMalformedError(detail)
    return {
        "schema_version": effective["schema_version"],
        "policy_sha": policy_sha,
        "policy_tip": policy_tip,
        "source": source,
        "effective": effective,
    }


def _load_policy_live(ctx: "Context") -> dict:
    try:
        info = ctx.repo_info()
    except FactError as exc:
        raise FactError("policy_unreadable", f"repository/default branch unresolved: {exc}")
    owner, name, branch = info["owner"], info["repo"], info["default_branch"]
    ref_data = _gh_json(
        ctx.repo,
        ["api", f"repos/{owner}/{name}/git/ref/heads/{quote(branch, safe='/')}"],
        code="policy_unreadable",
        timeout=30,
    )
    tip = None
    if isinstance(ref_data, dict) and isinstance(ref_data.get("object"), dict):
        tip = ref_data["object"].get("sha")
    if not _is_sha(tip):
        raise FactError("policy_unreadable", "default-branch tip sha could not be resolved")
    tip = tip.lower()
    contents = _gh_json(
        ctx.repo,
        [
            "api",
            f"repos/{owner}/{name}/contents/{PINNED_POLICY_PATH}?ref={quote(tip, safe='')}",
        ],
        code="policy_unreadable",
        timeout=30,
    )
    if not isinstance(contents, dict):
        raise FactError("policy_unreadable", "policy contents response is not an object")
    if "encoding" in contents:
        encoding = contents.get("encoding")
        if not (isinstance(encoding, str) and encoding.casefold() == "base64"):
            raise FactError(
                "policy_unreadable",
                f"policy contents response has unsupported encoding: {encoding!r}",
            )
    policy_sha = contents.get("sha")
    if not _is_sha(policy_sha):
        raise FactError("policy_unreadable", "policy contents response missing a 40-hex blob sha")
    encoded = contents.get("content")
    if not isinstance(encoded, str):
        raise FactError("policy_unreadable", "policy contents response missing content")
    try:
        raw = base64.b64decode(encoded)
        text = raw.decode("utf-8")
    except Exception as exc:  # noqa: BLE001 - any decode failure is unreadable policy
        raise FactError("policy_unreadable", f"policy content could not be decoded: {exc}")
    return _parse_and_validate_policy(text, policy_sha.lower(), tip, "default-branch")


def _load_policy_ref(ctx: "Context", ref: str) -> dict:
    if (
        not isinstance(ref, str)
        or not ref.strip()
        or ref.lstrip().startswith("-")
    ):
        raise FactError("policy_unreadable", f"invalid policy ref {ref!r}")
    tip_proc = _git(
        ctx.repo,
        ["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
        code="policy_unreadable",
        text=True,
    )
    sha_proc = _git(
        ctx.repo,
        [
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{ref}:{PINNED_POLICY_PATH}",
        ],
        code="policy_unreadable",
        text=True,
    )
    if tip_proc.returncode != 0 or sha_proc.returncode != 0:
        raise FactError("policy_unreadable", f"policy or commit not found at ref {ref!r}")
    show = _git(
        ctx.repo,
        ["show", "--end-of-options", f"{ref}:{PINNED_POLICY_PATH}"],
        code="policy_unreadable",
    )
    if show.returncode != 0:
        raise FactError("policy_unreadable", f"cannot read {PINNED_POLICY_PATH} from ref {ref!r}")
    tip = tip_proc.stdout.strip()
    sha = sha_proc.stdout.strip()
    if not _is_sha(tip) or not _is_sha(sha):
        raise FactError("policy_unreadable", f"ref {ref!r} did not resolve to commit/blob SHAs")
    try:
        text = (show.stdout or b"").decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FactError("policy_unreadable", f"policy at ref {ref!r} is not valid UTF-8: {exc}")
    return _parse_and_validate_policy(text, sha.lower(), tip.lower(), f"ref:{ref}")


# ---------------------------------------------------------------------------
# State store: home-pinned root, flock, atomic state.json, append-only ledger
# ---------------------------------------------------------------------------


def _state_root_for_identity(host: str, owner: str, name: str) -> Path:
    return get_auto_mode_dir().joinpath(
        host.lower(), *owner.lower().split("/"), name.lower()
    )


def _origin_state_identity(ctx: "Context"):
    """Validate the origin URL identity used for the state root.

    The origin URL identity is authoritative for the state root even when
    `gh repo view` resolves a different repository (for example `GH_REPO` or
    a gh default repository differing from origin). Policy and observation
    follow gh, so the lease and ledger stay under the origin-keyed state root
    while gh reads target the other repository; keep the origin remote and
    the gh target aligned.

    Returns (identity, parsed) where identity is the normalized
    (host, owner, name) tuple when the parsed origin has a valid slug and
    host, else None; parsed is the raw `_parse_remote_url` result. Shared by
    both state-root resolvers so their origin validation cannot drift.
    """
    parsed = _parse_remote_url(_remote_url(ctx.repo))
    if parsed is None:
        return None, None
    host, owner, name = parsed
    try:
        _validate_slug_path_segments(owner, name)
    except FactError:
        return None, parsed
    host = host.lower()
    if not HOST_RE.match(host):
        return None, parsed
    return (host, owner.lower(), name.lower()), parsed


def _default_state_root_for(ctx: "Context") -> Path:
    """Resolve the state root, preferring a validated origin URL identity.

    A parseable origin whose slug and host validate wins over gh repo info;
    otherwise the gh path runs, with the legacy origin-URL fallback and exact
    error messages preserved when repo_info fails. Origin-first is accepted
    even when `gh repo view` resolves a different repository (for example
    `GH_REPO` or a gh default repository differing from origin): policy and
    observation follow gh, so the lease and ledger stay under the
    origin-keyed state root while gh reads target the other repository; keep
    the origin remote and the gh target aligned.
    """
    identity, parsed = _origin_state_identity(ctx)
    if identity is not None:
        host, owner, name = identity
        return _state_root_for_identity(host, owner, name)
    try:
        info = ctx.repo_info()
        host = info.get("host") or "github.com"
        owner, name = info["owner"], info["repo"]
    except FactError:
        if parsed is None:
            raise FactError(
                "gh_unreadable",
                "cannot determine repository identity for the state root "
                "(gh unavailable and no origin remote)",
            )
        host, owner, name = parsed
        _validate_slug_path_segments(owner, name)
    else:
        _validate_slug_segments(owner, name)
    host = host.lower()
    owner = owner.lower()
    name = name.lower()
    if not HOST_RE.match(host):
        raise FactError("gh_unreadable", f"invalid repository host {host!r}")
    return _state_root_for_identity(host, owner, name)


def _state_root_for(ctx: "Context") -> Path:
    if ctx.state_dir_override is not None:
        return ctx.state_dir_override
    return _default_state_root_for(ctx)


def _remote_state_root_for(ctx: "Context") -> Path | None:
    """Resolve the state root from --state-dir or the origin URL without gh.

    Shares origin-identity validation with `_default_state_root_for` so a
    parseable origin resolves to the same root the lock uses. Used by the
    early pr: + --opens-pr argument check so a pure usage error never invokes
    `gh repo view`. Returns None when the root cannot be derived from the
    override or a recognized origin remote; callers then treat the lookup as
    having no existing job rather than falling back to gh.
    """
    if ctx.state_dir_override is not None:
        return ctx.state_dir_override
    identity, _parsed = _origin_state_identity(ctx)
    if identity is None:
        return None
    host, owner, name = identity
    return _state_root_for_identity(host, owner, name)


def _lease_is_valid_shape(lease) -> bool:
    if not isinstance(lease, dict):
        return False
    for key in ("token", "run_id", "holder", "started_at", "updated_at", "expires_at"):
        if not isinstance(lease.get(key), str) or not lease[key]:
            return False
    try:
        parse_iso(lease["expires_at"])
    except (ValueError, TypeError):
        return False
    return True


def _normalize_state(data) -> dict:
    if (
        not isinstance(data, dict)
        or not _is_int(data.get("schema_version"))
        or data.get("schema_version") != 1
    ):
        raise FactError("state_unwritable", "state.json has a missing or unsupported schema_version")
    lease = data.get("lease")
    if lease is not None and not _lease_is_valid_shape(lease):
        raise FactError("state_unwritable", "state.json lease record is malformed")
    return {"schema_version": 1, "lease": lease}


def _read_state_readonly(root: Path) -> dict:
    path = root / "state.json"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"schema_version": 1, "lease": None}
    except (OSError, UnicodeDecodeError) as exc:
        raise FactError("state_unwritable", f"state.json unreadable: {exc}")
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise FactError("state_unwritable", f"state.json malformed: {exc}")
    return _normalize_state(data)


def lease_is_live(lease, now=None) -> bool:
    """True iff the lease record is present and expires after `now`."""
    if not isinstance(lease, dict):
        return False
    try:
        expires = parse_iso(lease.get("expires_at"))
    except (ValueError, TypeError):
        return False
    current = now if now is not None else utcnow()
    return expires > current


def _refresh_lease(lease: dict, now: datetime) -> None:
    lease["updated_at"] = iso_z(now)
    lease["expires_at"] = iso_z(now + LEASE_TTL)


def _lease_guard(state: dict, token: str, now: datetime | None = None) -> dict:
    now = now or utcnow()
    lease = state.get("lease")
    if not isinstance(lease, dict) or lease.get("token") != token:
        raise DenyError(["lease_lost"], {"detail": "lease token does not match the held lease"})
    if not lease_is_live(lease, now):
        raise DenyError(["lease_lost"], {"detail": "lease expired"})
    return lease


_LOCK_HELD = threading.local()


def _lock_identity(root: Path) -> str:
    return os.path.abspath(os.fspath(root))


def _held_lock_identities() -> set[str]:
    held = getattr(_LOCK_HELD, "roots", None)
    if held is None:
        held = set()
        _LOCK_HELD.roots = held
    return held


def _locked(root: Path):
    """Context manager: create the state root/lock and hold LOCK_EX."""

    class _LockContext:
        def __enter__(self):
            try:
                root.mkdir(parents=True, exist_ok=True, mode=0o700)
                fd = os.open(root / "lock", os.O_RDWR | os.O_CREAT, 0o600)
            except OSError as exc:
                raise FactError("state_unwritable", f"cannot create state lock: {exc}")
            self._file = os.fdopen(fd, "r+b")
            try:
                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX)
            except OSError as exc:
                self._file.close()
                raise FactError("state_unwritable", f"cannot lock state: {exc}")
            self._identity = _lock_identity(root)
            _held_lock_identities().add(self._identity)
            return self

        def __exit__(self, exc_type, exc, tb):
            try:
                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
            finally:
                _held_lock_identities().discard(self._identity)
                self._file.close()
            return False

    return _LockContext()


def _read_state_unlocked(root: Path) -> dict:
    return _read_state_readonly(root)


def _write_state_unlocked(root: Path, state: dict) -> None:
    temp_path = root / f".state.json.{os.getpid()}.tmp"
    fd = None

    def _discard_temp() -> None:
        nonlocal fd
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            fd = None
        try:
            temp_path.unlink()
        except OSError:
            pass

    try:
        # Create the temp file at 0600 from the start so the lease token is
        # never readable under the default umask before chmod.
        fd = os.open(
            temp_path,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
            0o600,
        )
        os.fchmod(fd, 0o600)
        handle = os.fdopen(fd, "w", encoding="utf-8")
        fd = None
        with handle:
            json.dump(state, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, root / "state.json")
    except OSError as exc:
        _discard_temp()
        raise FactError("state_unwritable", f"cannot write state.json: {exc}")
    except BaseException:
        _discard_temp()
        raise


def _append_ledger_unlocked(root: Path, row: dict) -> None:
    fd = None
    try:
        fd = os.open(
            root / "ledger.jsonl",
            os.O_WRONLY | os.O_CREAT | os.O_APPEND,
            0o600,
        )
        os.fchmod(fd, 0o600)
        handle = os.fdopen(fd, "a", encoding="utf-8")
        fd = None
        with handle:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    except UnicodeEncodeError as exc:
        raise FactError("state_unwritable", f"ledger.jsonl row is not UTF-8 encodable: {exc}")
    except OSError as exc:
        raise FactError("state_unwritable", f"cannot append to ledger.jsonl: {exc}")
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _read_ledger_unlocked(root: Path) -> list[dict]:
    path = root / "ledger.jsonl"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        raise FactError("ledger_corrupt", f"ledger.jsonl unreadable: {exc}")
    # Split only on the newline the writer emits: str.splitlines() also splits
    # on U+2028/U+2029/U+0085, which ensure_ascii=False writes raw in strings.
    if not text:
        return []
    lines = text.split("\n")
    if text.endswith("\n"):
        lines.pop()
    rows = []
    for lineno, line in enumerate(lines, start=1):
        if not line.strip():
            raise FactError("ledger_corrupt", f"ledger.jsonl line {lineno}: empty row")
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, RecursionError, ValueError) as exc:
            raise FactError("ledger_corrupt", f"ledger.jsonl line {lineno}: {exc}")
        if (
            not isinstance(row, dict)
            or not _is_int(row.get("v"))
            or row.get("v") != 1
            or not isinstance(row.get("event"), str)
            or not isinstance(row.get("at"), str)
        ):
            raise FactError("ledger_corrupt", f"ledger.jsonl line {lineno}: malformed row")
        rows.append(row)
    return rows


def read_ledger(root: Path) -> list[dict]:
    if _lock_identity(root) in _held_lock_identities():
        return _read_ledger_unlocked(root)
    lock_path = root / "lock"
    while True:
        try:
            fd = os.open(lock_path, os.O_RDONLY)
        except FileNotFoundError:
            if lock_path.exists():
                continue
            try:
                rows = _read_ledger_unlocked(root)
            except FactError as exc:
                if exc.code == "ledger_corrupt" and lock_path.exists():
                    continue
                raise
            if not lock_path.exists():
                return rows
            continue
        except OSError as exc:
            raise FactError("state_unwritable", f"cannot open state lock: {exc}")
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH)
            except OSError as exc:
                raise FactError("state_unwritable", f"cannot lock state: {exc}")
            return _read_ledger_unlocked(root)
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)


def _record_rows_with_lease(root: Path, token: str, rows) -> None:
    with _locked(root):
        state = _read_state_unlocked(root)
        now = utcnow()
        _lease_guard(state, token, now)
        at = iso_z(now)
        for row in rows:
            if isinstance(row, dict):
                row["at"] = at
                if "recorded_at" in row:
                    row["recorded_at"] = at
            _append_ledger_unlocked(root, row)
        _refresh_lease(state["lease"], now)
        _write_state_unlocked(root, state)


def _require_lease_readonly(root: Path, token: str, now: datetime | None = None) -> dict:
    state = _read_state_readonly(root)
    return _lease_guard(state, token, now)


# ---------------------------------------------------------------------------
# Ledger readers (pure)
# ---------------------------------------------------------------------------


def latest_jobs(ledger: list[dict]) -> dict[str, dict]:
    jobs: dict[str, dict] = {}
    for row in ledger:
        if row.get("event") == "job" and isinstance(row.get("job_id"), str):
            jobs[row["job_id"]] = row
    return jobs


def closed_job_ids(ledger: list[dict]) -> set[str]:
    return {
        row["job_id"]
        for row in ledger
        if row.get("event") == "job-end" and isinstance(row.get("job_id"), str)
    }


def open_jobs(ledger: list[dict]) -> list[dict]:
    """Open (in-flight) jobs, oldest first."""
    jobs = latest_jobs(ledger)
    closed = closed_job_ids(ledger)
    order = []
    seen = set()
    for row in ledger:
        job_id = row.get("job_id")
        if row.get("event") == "job" and job_id in jobs and job_id not in seen:
            seen.add(job_id)
            order.append(job_id)
    return [jobs[job_id] for job_id in order if job_id not in closed]


def all_job_item_keys(ledger: list[dict]) -> set[str]:
    return {
        row["item_key"]
        for row in ledger
        if row.get("event") == "job" and isinstance(row.get("item_key"), str)
    }


def _merge_ready_jobs(ledger: list[dict]):
    jobs = latest_jobs(ledger)
    latest_outcome: dict[str, object] = {}
    for row in ledger:
        if row.get("event") == "job-end" and isinstance(row.get("job_id"), str):
            latest_outcome[row["job_id"]] = row.get("outcome")
    for row in ledger:
        if row.get("event") != "job-end" or row.get("outcome") != "merge-ready":
            continue
        job_id = row.get("job_id")
        if not isinstance(job_id, str) or latest_outcome.get(job_id) != "merge-ready":
            continue
        job = jobs.get(job_id)
        if not job or not isinstance(job.get("item_key"), str):
            continue
        yield job


def merge_ready_prs_by_item(ledger: list[dict]) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for job in _merge_ready_jobs(ledger):
        pr = job.get("pr")
        if not (isinstance(pr, int) and not isinstance(pr, bool) and pr > 0):
            continue
        item_key = job["item_key"]
        prs = out.setdefault(item_key, [])
        if pr not in prs:
            prs.append(pr)
    return out


def merge_ready_job_item_keys(ledger: list[dict]) -> set[str]:
    """Item keys with a latest merge-ready job-end row, with or without a PR."""
    return {job["item_key"] for job in _merge_ready_jobs(ledger)}


def _valid_job_base(job: dict) -> str | None:
    base = job.get("base_sha")
    if isinstance(base, str):
        text = base.strip().lower()
        if _is_sha(text):
            return text
    return None


def _most_recent_pr_job(ledger: list[dict], pr: int) -> dict | None:
    """Most recently created job whose latest state belongs to PR ``pr``.

    Creation order is each job's first job-row occurrence in the ledger;
    ties (if any) break on the last occurrence's ledger order.
    """
    latest = latest_jobs(ledger)
    first_order: dict[str, int] = {}
    last_order: dict[str, int] = {}
    for index, row in enumerate(ledger):
        if row.get("event") != "job":
            continue
        job_id = row.get("job_id")
        if not isinstance(job_id, str):
            continue
        first_order.setdefault(job_id, index)
        last_order[job_id] = index
    candidates = [
        (first_order[job_id], last_order.get(job_id, first_order[job_id]), job)
        for job_id, job in latest.items()
        if job.get("pr") == pr and job_id in first_order
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[-1][2]


def _resolve_pr_base(ledger: list[dict], pr: int):
    """Resolve one PR's recorded base from its open jobs first, then history.

    Returns (base, reason):
      (None, None)                    no job row exists for this PR
      (base, None)                    one unambiguous valid 40-hex base; among
                                      open jobs a reviewed-stage job's valid
                                      base wins
      (None, "missing_recorded_base") PR jobs exist but no authoritative job
                                      has a valid base, or valid bases disagree
    """
    open_pr_jobs = [job for job in open_jobs(ledger) if job.get("pr") == pr]
    if open_pr_jobs:
        reviewed_bases = {
            base
            for job in open_pr_jobs
            if job.get("stage") == "reviewed"
            for base in (_valid_job_base(job),)
            if base is not None
        }
        if reviewed_bases:
            if len(reviewed_bases) > 1:
                return None, "missing_recorded_base"
            return next(iter(reviewed_bases)), None
        open_bases = {
            base
            for job in open_pr_jobs
            for base in (_valid_job_base(job),)
            if base is not None
        }
        if len(open_bases) > 1:
            return None, "missing_recorded_base"
        if open_bases:
            return next(iter(open_bases)), None
        return None, "missing_recorded_base"
    latest_pr_jobs = [
        job for job in latest_jobs(ledger).values() if job.get("pr") == pr
    ]
    if not latest_pr_jobs:
        return None, None
    recent = _most_recent_pr_job(ledger, pr)
    if recent is None:
        return None, "missing_recorded_base"
    base = _valid_job_base(recent)
    if base is not None:
        return base, None
    return None, "missing_recorded_base"


def unfinished_jobs(ledger: list[dict]) -> list[dict]:
    closed = closed_job_ids(ledger)
    return [
        job
        for job_id, job in latest_jobs(ledger).items()
        if job_id not in closed and job.get("opens_pr") and not job.get("pr")
    ]


def owned_pr_numbers(ledger: list[dict]) -> set[int]:
    numbers: set[int] = set()

    def add(value):
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            numbers.add(value)

    for row in ledger:
        event = row.get("event")
        if event == "job":
            add(row.get("pr"))
        elif event == "receipt":
            add(row.get("pr"))
        elif event == "gate":
            add(row.get("pr"))
    return numbers


def open_owned_pr_numbers(policy: dict, ledger: list[dict], prs) -> set[int]:
    trusted = {author.lower() for author in policy["trusted_authors"]}
    owned = owned_pr_numbers(ledger)
    open_by_number = {}
    for entry in prs:
        try:
            number = int(entry.get("number"))
        except (TypeError, ValueError):
            continue
        open_by_number[number] = entry
    return {
        number
        for number in owned
        if number in open_by_number
        and (open_by_number[number].get("author") or "").lower() in trusted
    }


def cap_counts(policy: dict, ledger: list[dict], prs) -> dict:
    open_owned = len(open_owned_pr_numbers(policy, ledger, prs))
    unfinished = len(unfinished_jobs(ledger))
    limit = policy["open_pr_cap"]
    return {
        "open_auto_owned": open_owned,
        "unfinished_jobs": unfinished,
        "limit": limit,
        "remaining": max(0, limit - open_owned - unfinished),
    }


def parked_unanswered(item_key: str, ledger: list[dict]) -> bool:
    state = None
    for row in ledger:
        if row.get("item_key") != item_key:
            continue
        event = row.get("event")
        if event in ("park", "answer"):
            state = event
    return state == "park"


def parked_answered(item_key: str, ledger: list[dict]) -> bool:
    """True when the item's latest park/answer state is answered."""
    saw_park = False
    answered = False
    for row in ledger:
        if row.get("item_key") != item_key:
            continue
        event = row.get("event")
        if event == "park":
            saw_park = True
            answered = False
        elif event == "answer":
            answered = True
    return saw_park and answered


def latest_park_row(item_key: str, ledger: list[dict]):
    last = None
    for row in ledger:
        if row.get("item_key") == item_key and row.get("event") in ("park", "answer"):
            last = row
    if last is not None and last.get("event") == "park":
        return last
    return None


def latest_answer_row_for_keys(item_keys, ledger: list[dict]):
    """The latest `answer` row across a set of item keys, or None."""
    wanted = {key for key in item_keys if isinstance(key, str)}
    found = None
    for row in ledger:
        if row.get("event") == "answer" and row.get("item_key") in wanted:
            found = row
    return found


def latest_plan_path(item_key: str, ledger: list[dict]):
    """The latest non-empty job plan_path recorded for an item, or None."""
    path = None
    for row in ledger:
        if row.get("event") == "job" and row.get("item_key") == item_key:
            candidate = row.get("plan_path")
            if isinstance(candidate, str) and candidate:
                path = candidate
    return path


def alert_item_key(alert: dict) -> str | None:
    """Stable alert item key: `security:alert:<source>:<number>` (id fallback)."""
    number = alert.get("number")
    if number is not None:
        if not (_is_int(number) and number > 0):
            return None
        ident = number
    else:
        ident = alert.get("id")
        if not (_is_int(ident) and ident > 0):
            return None
    return f"security:alert:{alert.get('source') or ''}:{ident}"


def _alert_sort_key(entry: dict) -> tuple:
    """Order alerts by source, then numeric positive-int number (else id).

    Entries with a valid identifier sort before entries without one for the
    same source.
    """
    source = str(entry.get("source") or "")
    number = entry.get("number")
    ident = number if _is_int(number) and number > 0 else None
    if ident is None:
        candidate = entry.get("id")
        ident = candidate if _is_int(candidate) and candidate > 0 else None
    if ident is None:
        return (source, 1, 0)
    return (source, 0, ident)


def known_item(item_key: str, ledger: list[dict]) -> bool:
    for row in ledger:
        event = row.get("event")
        if event in ("park", "answer") and row.get("item_key") == item_key:
            return True
        if event == "job" and row.get("item_key") == item_key:
            return True
    return False


def latest_receipt(ledger: list[dict], *, kind: str, pr: int, name: str | None = None):
    found = None
    for row in ledger:
        if row.get("event") != "receipt" or row.get("kind") != kind:
            continue
        if row.get("pr") != pr:
            continue
        if name is not None and row.get("name") != name:
            continue
        found = row
    return found


def gate_allow_open_prs(
    ledger: list[dict],
    open_prs,
    default_tip: str | None,
    policy_sha: str | None,
    default_branch: str | None = None,
) -> dict:
    """Latest gate-gated open PRs, revalidated against the live pins.

    A PR is merge-ready only when its latest gate row is `allow` and that
    row's head_sha, base_sha and policy_sha still equal the PR's live
    headRefOid, the live default-branch tip, and the current policy_sha.
    An open PR whose baseRefName is not `default_branch` (when given) is
    never fresh (reason `non_default_base`). An open PR whose latest gate
    row is not a matching allow is stale: non-allow rows report reason
    `gate_denied` alongside any pin-comparison reasons. Stale PRs are not
    settled and are re-gateable.

    Returns {"fresh": [...], "stale": [...]}; each entry carries `pr`, the
    gated pins (head_sha, base_sha, policy_sha), the live pins
    (live_head_sha, live_base_sha, live_policy_sha) and `reasons`.
    """
    latest: dict[int, dict] = {}
    for row in ledger:
        if row.get("event") != "gate":
            continue
        pr = row.get("pr")
        if isinstance(pr, int) and not isinstance(pr, bool):
            latest[pr] = row
    open_by_number: dict[int, dict] = {}
    for entry in open_prs:
        try:
            number = int(entry.get("number"))
        except (TypeError, ValueError):
            continue
        open_by_number[number] = entry
    fresh: list[dict] = []
    stale: list[dict] = []
    for pr in sorted(latest):
        row = latest[pr]
        if pr not in open_by_number:
            continue
        live_entry = open_by_number[pr]
        live_head = live_entry.get("headRefOid")
        live_head = live_head.lower() if isinstance(live_head, str) else None
        gated_head = row.get("head_sha")
        gated_base = row.get("base_sha")
        gated_policy = row.get("policy_sha")
        reasons = []
        if row.get("decision") != "allow":
            reasons.append("gate_denied")
        base_ref = live_entry.get("baseRefName")
        if default_branch and (
            not isinstance(base_ref, str)
            or not base_ref
            or base_ref != default_branch
        ):
            reasons.append("non_default_base")
        if not live_head or gated_head != live_head:
            reasons.append("moved_head")
        if not default_tip or gated_base != default_tip:
            reasons.append("moved_base")
        if not (
            isinstance(gated_policy, str)
            and gated_policy.strip()
            and isinstance(policy_sha, str)
            and policy_sha.strip()
            and gated_policy.lower() == policy_sha.lower()
        ):
            reasons.append("policy_changed")
        entry = {
            "pr": pr,
            "head_sha": gated_head,
            "base_sha": gated_base,
            "policy_sha": gated_policy,
            "live_head_sha": live_head,
            "live_base_sha": default_tip,
            "live_policy_sha": policy_sha,
            "reasons": reasons,
        }
        (stale if reasons else fresh).append(entry)
    return {"fresh": fresh, "stale": stale}


def normalize_title(title: str) -> str:
    return " ".join(title.strip().split())


def create_item_key(title: str) -> str:
    normalized = normalize_title(title)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]
    return f"create:{digest}"


def _job_view(job: dict) -> dict:
    return {
        "job_id": job.get("job_id"),
        "item_key": job.get("item_key"),
        "motion": job.get("motion"),
        "title": job.get("title"),
        "stage": job.get("stage"),
        "opens_pr": job.get("opens_pr"),
        "branch": job.get("branch"),
        "worktree": job.get("worktree"),
        "plan_path": job.get("plan_path"),
        "pr": job.get("pr"),
        "head_sha": job.get("head_sha"),
        "base_sha": job.get("base_sha"),
        "review_doc": job.get("review_doc"),
        "run_id": job.get("run_id"),
    }


def _job_summary(job: dict) -> dict:
    return {
        "job_id": job.get("job_id"),
        "item_key": job.get("item_key"),
        "motion": job.get("motion"),
        "stage": job.get("stage"),
        "pr": job.get("pr"),
        "head_sha": job.get("head_sha"),
    }


def _main_health_brief(main_health: dict) -> dict:
    return {
        "state": main_health.get("state"),
        "check_runs": main_health.get("check_runs"),
        "local_checks": main_health.get("local_checks"),
        "tip": main_health.get("tip"),
        "failing_checks": main_health.get("failing_checks") or [],
    }


def _policy_view(policy: dict) -> dict:
    return {
        "schema_version": policy["effective"]["schema_version"],
        "policy_sha": policy["policy_sha"],
        "policy_tip": policy["policy_tip"],
        "source": policy["source"],
        "effective": policy["effective"],
    }


# ---------------------------------------------------------------------------
# Observation (read-only GitHub calls; every failure fails closed)
# ---------------------------------------------------------------------------


def _gh_base_tip(repo: Path, owner: str, name: str, ref: str, *, code: str) -> str:
    data = _gh_json(
        repo,
        ["api", f"repos/{owner}/{name}/git/ref/heads/{quote(ref, safe='/')}"],
        code=code,
        timeout=30,
    )
    obj = data.get("object") if isinstance(data, dict) else None
    sha = obj.get("sha") if isinstance(obj, dict) else None
    if not _is_sha(sha):
        raise FactError(code, f"ref heads/{ref} did not resolve to a commit sha")
    return sha.lower()


def _gh_pr_view(repo: Path, pr: int, fields: str, *, code: str = "gh_unreadable") -> dict:
    data = _gh_json(repo, ["pr", "view", str(pr), "--json", fields], code=code, timeout=30)
    if not isinstance(data, dict):
        raise FactError(code, f"gh pr view {pr} returned a non-object")
    return data


def _fetch_check_runs(repo: Path, owner: str, name: str, tip: str) -> list:
    runs: list = []
    total = None
    for page in range(1, 11):
        data = _gh_json(
            repo,
            [
                "api",
                f"repos/{owner}/{name}/commits/{tip}/check-runs?per_page=100&page={page}",
            ],
            code="main_health_unreadable",
            timeout=30,
        )
        if not isinstance(data, dict) or not isinstance(data.get("check_runs"), list):
            raise FactError("main_health_unreadable", "check-runs response is malformed")
        total_count = data.get("total_count")
        if _is_int(total_count):
            total = total_count
        page_runs = data["check_runs"]
        runs.extend(page_runs)
        if total is not None:
            if len(runs) >= total:
                return runs[:total]
        elif len(page_runs) < 100:
            return runs
    raise FactError(
        "main_health_unreadable",
        "check-runs pagination exceeded 10 pages without reaching total_count",
    )


def _fetch_open_issues(repo: Path) -> list[dict]:
    data = _gh_json(
        repo,
        [
            "issue",
            "list",
            "--state",
            "open",
            "--limit",
            "1000",
            "--json",
            "number,title,labels",
        ],
        code="gh_unreadable",
        timeout=30,
    )
    if not isinstance(data, list):
        raise FactError("gh_unreadable", "gh issue list returned a non-list")
    if len(data) >= 1000:
        raise FactError(
            "gh_unreadable",
            "open issue list reached the 1000 limit; refusing truncated selection",
        )
    out = []
    for raw in data:
        if not isinstance(raw, dict):
            raise FactError("gh_unreadable", "gh issue list entry is not an object")
        try:
            number = int(raw.get("number"))
        except (TypeError, ValueError):
            raise FactError("gh_unreadable", "gh issue list entry has no numeric number")
        title = raw.get("title") if isinstance(raw.get("title"), str) else ""
        out.append(
            {"number": number, "title": title, "labels": _norm_labels(raw.get("labels"))}
        )
    return out


def _fetch_open_prs(repo: Path) -> list[dict]:
    fields = "number,title,author,labels,headRefOid,headRefName,baseRefName"
    data = _gh_json(
        repo,
        ["pr", "list", "--state", "open", "--limit", "200", "--json", fields],
        code="gh_unreadable",
        timeout=30,
    )
    if not isinstance(data, list):
        raise FactError("gh_unreadable", "gh pr list returned a non-list")
    if len(data) >= 200:
        data = _gh_json(
            repo,
            ["pr", "list", "--state", "open", "--limit", "1000", "--json", fields],
            code="gh_unreadable",
            timeout=30,
        )
        if not isinstance(data, list):
            raise FactError("gh_unreadable", "gh pr list returned a non-list")
        if len(data) >= 1000:
            raise FactError(
                "gh_unreadable",
                "open PR list reached the 1000 limit; refusing truncated selection",
            )
    out = []
    for raw in data:
        if not isinstance(raw, dict):
            raise FactError("gh_unreadable", "gh pr list entry is not an object")
        try:
            number = int(raw.get("number"))
        except (TypeError, ValueError):
            raise FactError("gh_unreadable", "gh pr list entry has no numeric number")
        base_ref = raw.get("baseRefName")
        if not isinstance(base_ref, str) or not base_ref.strip():
            raise FactError("gh_unreadable", "gh pr list entry has no baseRefName")
        head_ref_oid = raw.get("headRefOid")
        if not _is_sha(head_ref_oid):
            raise FactError(
                "gh_unreadable", "gh pr list entry has no valid headRefOid"
            )
        out.append(
            {
                "number": number,
                "title": raw.get("title") if isinstance(raw.get("title"), str) else "",
                "author": _norm_author(raw.get("author")),
                "labels": _norm_labels(raw.get("labels")),
                "headRefOid": raw.get("headRefOid"),
                "headRefName": raw.get("headRefName"),
                "baseRefName": base_ref,
            }
        )
    return out


def _fetch_pr_files(repo: Path, owner: str, name: str, number: int) -> list[str]:
    paths: list[str] = []
    for page in range(1, 11):
        data = _gh_json(
            repo,
            [
                "api",
                f"repos/{owner}/{name}/pulls/{number}/files?per_page=100&page={page}",
            ],
            code="gh_unreadable",
            timeout=30,
        )
        if not isinstance(data, list):
            raise FactError("gh_unreadable", f"PR {number} files response is not a list")
        for entry in data:
            if not isinstance(entry, dict) or not isinstance(
                entry.get("filename"), str
            ):
                raise FactError(
                    "gh_unreadable", f"PR {number} files entry is malformed"
                )
            paths.append(entry["filename"])
        if len(data) < 100:
            return paths
    raise FactError("gh_unreadable", f"PR {number} file pagination exceeded 10 pages")


def _fetch_alert_endpoint(
    repo: Path, owner: str, name: str, endpoint: str, source: str
) -> list[dict]:
    items: list = []
    for page in range(1, 11):
        data = _gh_json(
            repo,
            [
                "api",
                f"repos/{owner}/{name}/{endpoint}?state=open&per_page=100&page={page}",
            ],
            code="security_source_unreadable",
            timeout=30,
        )
        if not isinstance(data, list):
            raise FactError(
                "security_source_unreadable", f"{endpoint} response is not a list"
            )
        items.extend(data)
        if len(data) < 100:
            break
        if page == 10:
            raise FactError(
                "security_source_unreadable",
                f"{endpoint} pagination exceeded 10 pages",
            )
    out = []
    for raw in items:
        if not isinstance(raw, dict):
            raise FactError("security_source_unreadable", f"{endpoint} entry is not an object")
        number = raw.get("number")
        ident = raw.get("id")
        if number is None and ident is None:
            raise FactError("security_source_unreadable", f"{endpoint} entry has no id")
        if number is not None and not (_is_int(number) and number > 0):
            raise FactError(
                "security_source_unreadable",
                f"{endpoint} entry has a non-integer id/number",
            )
        if ident is not None and not (_is_int(ident) and ident > 0):
            raise FactError(
                "security_source_unreadable",
                f"{endpoint} entry has a non-integer id/number",
            )
        if ident is None:
            ident = number
        title = ""
        if source == "dependabot":
            advisory = raw.get("security_advisory")
            if isinstance(advisory, dict) and isinstance(advisory.get("summary"), str):
                title = advisory["summary"]
        else:
            rule = raw.get("rule")
            if isinstance(rule, dict) and isinstance(rule.get("description"), str):
                title = rule["description"]
        if not title:
            title = f"{source} alert {number if number is not None else ident}"
        out.append({"id": ident, "source": source, "number": number, "title": title})
    return out


def _fetch_alerts(repo: Path, owner: str, name: str) -> list[dict]:
    dependabot = _fetch_alert_endpoint(repo, owner, name, "dependabot/alerts", "dependabot")
    scanning = _fetch_alert_endpoint(repo, owner, name, "code-scanning/alerts", "code-scanning")
    return dependabot + scanning


def _pr_origin_item_keys(ledger: list[dict], number: int) -> set[str]:
    keys: set[str] = set()
    for row in ledger:
        if row.get("event") != "job" or row.get("pr") != number:
            continue
        key = row.get("item_key")
        if isinstance(key, str):
            keys.add(key)
    return keys


def _selection_answer_row(item_key: str, ledger: list[dict]):
    """Latest answer for an item key, including a pr:<n> item's origin keys."""
    keys = {item_key} if isinstance(item_key, str) else set()
    if isinstance(item_key, str) and item_key.startswith("pr:"):
        try:
            number = int(item_key.split(":", 1)[1])
        except ValueError:
            number = None
        if number is not None and number > 0:
            keys |= _pr_origin_item_keys(ledger, number)
    return latest_answer_row_for_keys(keys, ledger)


def _create_proposal_norm_from_ledger(item_key: str, ledger: list[dict]) -> str:
    """Recover and validate a create:<hash> item's title from its job rows."""
    if not isinstance(item_key, str) or not item_key.startswith("create:"):
        return ""
    for row in reversed(ledger):
        if (
            not isinstance(row, dict)
            or row.get("event") != "job"
            or row.get("item_key") != item_key
        ):
            continue
        candidate = row.get("title")
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        normalized = normalize_title(candidate)
        if normalized and create_item_key(normalized) == item_key:
            return normalized
    return ""


def _origin_item_eligible(
    item_key: str,
    policy: dict,
    main_health: dict,
    default_tip: str | None,
    *,
    create_enabled: bool,
    proposal_norm: str,
    open_alert_keys: set[str],
) -> bool:
    if item_key.startswith("create:"):
        return (
            create_enabled
            and bool(proposal_norm)
            and create_item_key(proposal_norm) == item_key
        )
    if item_key.startswith("main-red:"):
        if "main-red" not in policy["motions"]:
            return False
        if main_health.get("state") != "red":
            return False
        tip = main_health.get("tip") or default_tip
        return item_key == f"main-red:{tip}"
    if item_key.startswith("climb:"):
        if "climb" not in policy["motions"]:
            return False
        return item_key in {
            f"climb:{target.get('id')}"
            for target in (policy.get("climb_targets") or [])
        }
    if item_key.startswith("security:alert:"):
        return (
            "security" in policy["motions"]
            and policy.get("security_source") == "alerts"
            and item_key in open_alert_keys
        )
    return True


def _pr_origin_answered_ineligible(
    ledger: list[dict],
    number: int,
    *,
    policy: dict,
    main_health: dict,
    default_tip: str | None,
    create_enabled: bool,
    proposal_norm: str,
    open_alert_keys: set[str],
) -> bool:
    for key in _pr_origin_item_keys(ledger, number):
        if key.startswith(("issue:", "pr:")):
            continue
        if not parked_answered(key, ledger):
            continue
        effective_proposal_norm = proposal_norm
        if key.startswith("create:"):
            recovered = _create_proposal_norm_from_ledger(key, ledger)
            if recovered:
                effective_proposal_norm = recovered
        if not _origin_item_eligible(
            key,
            policy,
            main_health,
            default_tip,
            create_enabled=create_enabled,
            proposal_norm=effective_proposal_norm,
            open_alert_keys=open_alert_keys,
        ):
            return True
    return False


def _owned_open_pr_for_item(
    ledger: list[dict],
    item_key: str,
    owned: set[int],
    pr_by_number: dict[int, dict],
) -> int | None:
    latest = latest_jobs(ledger)
    found = None
    for row in ledger:
        if row.get("event") != "job":
            continue
        job = latest.get(row.get("job_id"))
        if job is None or job.get("item_key") != item_key:
            continue
        pr = job.get("pr")
        if (
            isinstance(pr, int)
            and not isinstance(pr, bool)
            and pr > 0
            and pr in owned
            and pr in pr_by_number
        ):
            found = pr
    return found


def _retryable_pr_sets(
    ledger: list[dict],
    policy: dict,
    main_health: dict,
    default_tip: str | None,
    prs,
    *,
    policy_sha: str | None,
    default_branch: str | None,
    proposal: str | None = None,
    alerts=(),
    gate_state: dict | None = None,
) -> tuple[set[int], dict[str, int], set[int]]:
    """Shared retryable PR sets for observation fetching and selection.

    Returns `(retryable_prs, non_pr_retryable_pr_by_item,
    observation_retryable_prs)`. Selection includes every PR reachable via an
    answered non-`pr:` item (including eligible origins for cap/origin
    handling); observation fetches files for stale, `pr:<n>`-answered,
    ineligible-origin and answered-`issue:`-origin PRs, without refetching an
    eligible non-issue origin's PR (that origin is selected in preference).
    """
    pr_by_number: dict[int, dict] = {}
    for entry in prs or []:
        try:
            pr_by_number[int(entry.get("number"))] = entry
        except (TypeError, ValueError):
            continue

    def is_non_default_base(number: int) -> bool:
        if not default_branch:
            return False
        entry = pr_by_number.get(number)
        if entry is None:
            return False
        base = entry.get("baseRefName")
        return not isinstance(base, str) or not base or base != default_branch

    owned = owned_pr_numbers(ledger)
    if gate_state is None:
        gate_state = gate_allow_open_prs(
            ledger, prs or [], default_tip, policy_sha, default_branch
        )
    stale_prs = {entry["pr"] for entry in gate_state.get("stale", [])}
    create_enabled = "create" in policy["motions"]
    proposal_norm = normalize_title(proposal) if isinstance(proposal, str) else ""
    open_alert_keys = {
        key
        for key in (alert_item_key(alert) for alert in (alerts or []))
        if key is not None
    }

    non_pr_retryable_pr_by_item: dict[str, int] = {}
    parked_non_pr_keys = {
        row.get("item_key")
        for row in ledger
        if row.get("event") in ("park", "answer")
        and isinstance(row.get("item_key"), str)
        and not row["item_key"].startswith("pr:")
    }
    for item_key in parked_non_pr_keys:
        if not parked_answered(item_key, ledger):
            continue
        pr_number = _owned_open_pr_for_item(
            ledger, item_key, owned, pr_by_number
        )
        if pr_number is not None and not is_non_default_base(pr_number):
            non_pr_retryable_pr_by_item[item_key] = pr_number

    retryable_owned = (
        set(stale_prs)
        | {
            number
            for number in owned
            if parked_answered(f"pr:{number}", ledger)
            or _pr_origin_answered_ineligible(
                ledger,
                number,
                policy=policy,
                main_health=main_health,
                default_tip=default_tip,
                create_enabled=create_enabled,
                proposal_norm=proposal_norm,
                open_alert_keys=open_alert_keys,
            )
        }
    )
    issue_retryable_prs = {
        number
        for item_key, number in non_pr_retryable_pr_by_item.items()
        if item_key.startswith("issue:")
    }
    observation_retryable_prs = retryable_owned | issue_retryable_prs
    retryable_prs = retryable_owned | set(
        non_pr_retryable_pr_by_item.values()
    )
    return (
        retryable_prs,
        non_pr_retryable_pr_by_item,
        observation_retryable_prs,
    )


def build_observation(
    ctx: "Context",
    policy: dict,
    ledger: list[dict],
    include_pr_files: bool = True,
    proposal: str | None = None,
) -> dict:
    info = ctx.repo_info()
    owner, name, branch = info["owner"], info["repo"], info["default_branch"]
    tip = _gh_base_tip(ctx.repo, owner, name, branch, code="gh_unreadable")
    observation = {
        "owner": owner,
        "repo": name,
        "slug": info["slug"],
        "host": info.get("host") or "github.com",
        "default_branch": branch,
        "default_tip": tip,
        "check_runs": _fetch_check_runs(ctx.repo, owner, name, tip),
        "open_issues": _fetch_open_issues(ctx.repo),
        "open_prs": _fetch_open_prs(ctx.repo),
        "pr_files": {},
        "pr_states": {},
        "alerts": [],
    }
    open_pr_numbers = {
        entry.get("number")
        for entry in observation["open_prs"]
        if isinstance(entry.get("number"), int)
        and not isinstance(entry.get("number"), bool)
    }
    pr_states: dict[int, str] = {}
    for item_key, numbers in merge_ready_prs_by_item(ledger).items():
        if item_key.startswith("pr:"):
            continue
        for number in numbers:
            if number in open_pr_numbers or number in pr_states:
                continue
            try:
                view = _gh_pr_view(
                    ctx.repo, number, "state,mergedAt", code="gh_unreadable"
                )
            except FactError:
                pr_states[number] = "UNKNOWN"
                continue
            state = view.get("state")
            if view.get("mergedAt"):
                pr_states[number] = "MERGED"
            elif isinstance(state, str) and state.strip():
                pr_states[number] = state.strip().upper()
            else:
                pr_states[number] = "UNKNOWN"
    observation["pr_states"] = pr_states
    effective = policy["effective"]
    if (
        effective["security_source"] == "alerts"
        and "security" in effective["motions"]
    ):
        observation["alerts"] = _fetch_alerts(ctx.repo, owner, name)
    if include_pr_files and (
        "stack" in effective["motions"] or "backlog" in effective["motions"]
    ):
        owned = owned_pr_numbers(ledger)
        observation_health = evaluate_main_health(
            effective,
            policy["policy_sha"],
            tip,
            observation["check_runs"],
            ledger,
        )
        _retryable_prs, _non_pr_retryable, _obs_retryable = (
            _retryable_pr_sets(
                ledger,
                effective,
                observation_health,
                tip,
                observation["open_prs"],
                policy_sha=policy["policy_sha"],
                default_branch=branch,
                proposal=proposal,
                alerts=observation["alerts"],
            )
        )
        retryable_owned = _obs_retryable
        trusted = {author.lower() for author in effective["trusted_authors"]}
        pr_files: dict[int, list[str]] = {}
        for entry in observation["open_prs"]:
            number = entry.get("number")
            login = (entry.get("author") or "").lower()
            if not isinstance(number, int):
                continue
            if number in owned and number not in retryable_owned:
                continue
            if login not in trusted:
                continue
            if login in STACK_DEPENDENCY_BOT_LOGINS:
                continue
            base = entry.get("baseRefName")
            if not isinstance(base, str) or not base or base != branch:
                continue
            pr_files[number] = _fetch_pr_files(ctx.repo, owner, name, number)
        observation["pr_files"] = pr_files
    return observation


# ---------------------------------------------------------------------------
# Main health (pure)
# ---------------------------------------------------------------------------

_PASSING_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})


def evaluate_main_health(policy: dict, policy_sha: str, tip_sha: str, check_runs, ledger) -> dict:
    """Pure main-health evaluation over check-runs and the latest main-check row.

    local_checks == "unreadable" is a pure-function value only: `check --main`
    exits 3 (FactError) instead of writing a main-check row when the local run
    cannot complete, and the CLI never writes an unreadable row because a
    sticky one would stop step 2 retrying `check --main` on the next run.
    """
    latest_by_name: dict[str, tuple] = {}
    for run in check_runs or []:
        if not isinstance(run, dict):
            continue
        if run.get("status") != "completed":
            continue
        name = run.get("name")
        if not isinstance(name, str):
            continue
        run_id = run.get("id")
        sort_key = (run.get("completed_at") or "", run_id if _is_int(run_id) else 0)
        previous = latest_by_name.get(name)
        if previous is None or sort_key > previous[0]:
            latest_by_name[name] = (sort_key, run)

    failing_runs = set()
    for name, (_, run) in latest_by_name.items():
        if run.get("conclusion") not in _PASSING_CONCLUSIONS:
            failing_runs.add(name)
    if failing_runs:
        check_runs_signal = "red"
    elif latest_by_name:
        check_runs_signal = "green"
    else:
        check_runs_signal = "unknown"

    local_signal = "skipped"
    local_failing: list[str] = []
    if policy["main_red_local_checks"] and policy["checks"]:
        row = None
        for candidate in ledger:
            if (
                candidate.get("event") == "main-check"
                and candidate.get("tip_sha") == tip_sha
                and candidate.get("policy_sha") == policy_sha
            ):
                row = candidate
        if row is None:
            local_signal = "unknown"
        else:
            reasons = row.get("reasons") or []
            checks = row.get("checks") or []
            if "unreadable" in reasons:
                local_signal = "unreadable"
            elif any(entry.get("result") != "pass" for entry in checks):
                local_signal = "fail"
                local_failing = [
                    entry.get("name")
                    for entry in checks
                    if entry.get("result") != "pass" and isinstance(entry.get("name"), str)
                ]
            else:
                local_signal = "pass"

    if check_runs_signal == "red" or local_signal == "fail":
        state = "red"
    elif check_runs_signal == "green":
        state = "green"
    else:
        state = "unknown"

    failing = sorted(failing_runs | set(local_failing))
    return {
        "state": state,
        "check_runs": check_runs_signal,
        "local_checks": local_signal,
        "tip": tip_sha,
        "failing_checks": failing,
    }


# ---------------------------------------------------------------------------
# Motion classification and selection (pure)
# ---------------------------------------------------------------------------


def _casefold_label_set(values) -> set[str]:
    if not isinstance(values, (list, tuple, set, frozenset)):
        return set()
    return {value.casefold() for value in values if isinstance(value, str)}


def classify_motion(candidate: dict, policy: dict, context: dict | None = None) -> list[str]:
    context = context or {}
    kind = candidate.get("kind")
    matches: set[str] = set()
    if kind == "main_red":
        if (context.get("main_health") or {}).get("state") == "red":
            matches.add("main-red")
    elif kind == "issue":
        labels = _casefold_label_set(candidate.get("labels"))
        motion_labels = policy["motion_labels"]
        bug_labels = _casefold_label_set(motion_labels.get("bugs"))
        security_labels = _casefold_label_set(motion_labels.get("security"))
        matched_bugs_or_security = False
        if labels & bug_labels:
            matches.add("bugs")
            matched_bugs_or_security = True
        if policy["security_source"] == "issues" and labels & security_labels:
            matches.add("security")
            matched_bugs_or_security = True
        if not matched_bugs_or_security:
            backlog_labels = _casefold_label_set(motion_labels.get("backlog"))
            if not backlog_labels or labels & backlog_labels:
                matches.add("backlog")
        if labels & _casefold_label_set(motion_labels.get("stack")):
            matches.add("stack")
    elif kind == "alert":
        if policy["security_source"] == "alerts":
            matches.add("security")
    elif kind == "pr":
        login = (candidate.get("author") or "").lower()
        trusted = {author.lower() for author in policy["trusted_authors"]}
        if login in trusted and not candidate.get("owned"):
            files = candidate.get("files")
            is_bot = login in STACK_DEPENDENCY_BOT_LOGINS
            dep_update = is_bot or (
                isinstance(files, list)
                and len(files) > 0
                and all(
                    isinstance(path, str) and _is_stack_dependency_path(path)
                    for path in files
                )
            )
            matches.add("stack" if dep_update else "backlog")
    elif kind == "climb_target":
        matches.add("climb")
    elif kind == "proposal":
        matches.add("create")
    return [motion for motion in CANONICAL_MOTIONS if motion in matches]


def select_next(
    policy: dict,
    main_health: dict,
    default_tip: str | None,
    issues,
    prs,
    alerts,
    pr_files,
    ledger: list[dict],
    proposal: str | None = None,
    policy_sha: str | None = None,
    default_branch: str | None = None,
    pr_states: dict | None = None,
) -> dict:
    """Pure selection decision over an observation snapshot and the ledger.

    Callers should pass the live `default_tip` and `policy_sha` pins; an
    omitted pin classifies allow-gated PRs as stale (re-gateable), which is
    the fail-closed default. `default_branch`, when given, excludes PRs whose
    `baseRefName` differs (skip reason `non_default_base`). `pr_states`, when
    given, maps every non-`pr:` merge-ready item key's PR number (for
    `main-red:`, `climb:`, `create:` and `issue:` keys) to its live state;
    `skip_reason` re-checks it for all non-`pr:` merge-ready keys, so an issue
    settles while its PR is open or merged while a non-issue item releases
    only on an explicit CLOSED unmerged state.
    """
    cap = cap_counts(policy, ledger, prs)
    skipped: list[dict] = []
    pr_by_number: dict[int, dict] = {}
    for entry in prs:
        try:
            pr_by_number[int(entry.get("number"))] = entry
        except (TypeError, ValueError):
            continue

    def is_non_default_base(number: int) -> bool:
        if not default_branch:
            return False
        entry = pr_by_number.get(number)
        if entry is None:
            return False
        base = entry.get("baseRefName")
        return not isinstance(base, str) or not base or base != default_branch

    def record_skip(item_key: str, motion: str, reason: str) -> None:
        if any(entry.get("item_key") == item_key for entry in skipped):
            return
        skipped.append({"item_key": item_key, "motion": motion, "reason": reason})

    in_flight = open_jobs(ledger)
    for in_flight_job in in_flight:
        in_flight_key = in_flight_job.get("item_key") or ""
        if parked_unanswered(in_flight_key, ledger):
            skipped.append(
                {
                    "item_key": in_flight_key,
                    "motion": in_flight_job.get("motion"),
                    "reason": "parked_skip",
                }
            )
            continue
        job_pr = in_flight_job.get("pr")
        if (
            isinstance(job_pr, int)
            and not isinstance(job_pr, bool)
            and job_pr > 0
            and job_pr in pr_by_number
            and is_non_default_base(job_pr)
        ):
            record_skip(
                in_flight_key, in_flight_job.get("motion"), "non_default_base"
            )
            continue
        job_view = _job_view(in_flight_job)
        if not job_view.get("plan_path"):
            prior_plan = latest_plan_path(in_flight_key, ledger)
            if prior_plan is not None:
                job_view["plan_path"] = prior_plan
        answer = _selection_answer_row(in_flight_key, ledger)
        if answer is not None:
            job_view["owner_answer"] = {"text": answer.get("text"), "at": answer.get("at")}
        return {
            "action": "resume",
            "job": job_view,
            "item": None,
            "create_ready": False,
            "reason": None,
            "skipped": skipped,
            "cap": cap,
        }
    trusted = {author.lower() for author in policy["trusted_authors"]}
    create_enabled = "create" in policy["motions"]
    proposal_norm = normalize_title(proposal) if isinstance(proposal, str) else ""
    open_alert_keys = {
        key for key in (alert_item_key(alert) for alert in alerts) if key is not None
    }
    owned = owned_pr_numbers(ledger)
    pr_state_by_number: dict[int, str] = {}
    for raw_number, raw_state in (pr_states or {}).items():
        try:
            number = int(raw_number)
        except (TypeError, ValueError):
            continue
        if isinstance(raw_state, dict):
            if raw_state.get("mergedAt"):
                pr_state_by_number[number] = "MERGED"
            elif isinstance(raw_state.get("state"), str):
                pr_state_by_number[number] = raw_state["state"].strip().upper()
            continue
        if isinstance(raw_state, str):
            pr_state_by_number[number] = raw_state.strip().upper()
    gate_state = gate_allow_open_prs(
        ledger, prs, default_tip, policy_sha, default_branch
    )
    merge_ready_prs = {entry["pr"] for entry in gate_state["fresh"]}
    stale_prs = {entry["pr"] for entry in gate_state["stale"]}
    stale_allow_prs = {
        entry["pr"]
        for entry in gate_state["stale"]
        if "gate_denied" not in (entry.get("reasons") or ())
    }

    def pr_origin_item_keys(number: int) -> set[str]:
        return _pr_origin_item_keys(ledger, number)

    def pr_origin_parked_unanswered(number: int) -> bool:
        return any(
            parked_unanswered(key, ledger)
            for key in pr_origin_item_keys(number)
        )

    recovered_create_norms: dict[str, str] = {}
    seen_create_keys: set[str] = set()
    for row in ledger:
        key = row.get("item_key") if isinstance(row, dict) else None
        if not isinstance(key, str) or not key.startswith("create:"):
            continue
        if key in seen_create_keys:
            continue
        seen_create_keys.add(key)
        recovered = _create_proposal_norm_from_ledger(key, ledger)
        if recovered:
            recovered_create_norms[key] = recovered

    def effective_proposal_norm(item_key: str) -> str:
        if item_key.startswith("create:") and item_key in recovered_create_norms:
            return recovered_create_norms[item_key]
        return proposal_norm

    def origin_item_eligible(item_key: str) -> bool:
        return _origin_item_eligible(
            item_key,
            policy,
            main_health,
            default_tip,
            create_enabled=create_enabled,
            proposal_norm=effective_proposal_norm(item_key),
            open_alert_keys=open_alert_keys,
        )

    def pr_origin_parked_answered(number: int) -> bool:
        return any(
            not key.startswith(("issue:", "pr:"))
            and origin_item_eligible(key)
            and parked_answered(key, ledger)
            for key in pr_origin_item_keys(number)
        )

    def pr_origin_parked_answered_create(number: int) -> bool:
        return any(
            key.startswith("create:")
            and origin_item_eligible(key)
            and parked_answered(key, ledger)
            for key in pr_origin_item_keys(number)
        )

    def pr_origin_answered_ineligible(number: int) -> bool:
        return _pr_origin_answered_ineligible(
            ledger,
            number,
            policy=policy,
            main_health=main_health,
            default_tip=default_tip,
            create_enabled=create_enabled,
            proposal_norm=proposal_norm,
            open_alert_keys=open_alert_keys,
        )

    def owned_open_pr_for_item(item_key: str) -> int | None:
        return _owned_open_pr_for_item(ledger, item_key, owned, pr_by_number)

    def pr_head_sha(entry) -> str | None:
        head_sha = entry.get("headRefOid") if isinstance(entry, dict) else None
        if isinstance(head_sha, str) and head_sha:
            return head_sha.lower()
        return None

    retryable_prs, non_pr_retryable_pr_by_item, _obs_retryable = (
        _retryable_pr_sets(
            ledger,
            policy,
            main_health,
            default_tip,
            prs,
            policy_sha=policy_sha,
            default_branch=default_branch,
            proposal=proposal,
            alerts=alerts,
            gate_state=gate_state,
        )
    )

    cap_blocked = cap["open_auto_owned"] + cap["unfinished_jobs"] >= cap["limit"]
    non_pr_retryable_available = any(
        not parked_unanswered(f"pr:{number}", ledger)
        and not pr_origin_parked_unanswered(number)
        for number in non_pr_retryable_pr_by_item.values()
    )
    stale_regate_available = any(
        not parked_unanswered(f"pr:{number}", ledger)
        and not pr_origin_parked_unanswered(number)
        and not is_non_default_base(number)
        and (
            number in stale_allow_prs
            or not pr_origin_parked_answered(number)
        )
        for number in retryable_prs
    ) or non_pr_retryable_available
    if cap_blocked and not stale_regate_available:
        return {
            "action": "none",
            "job": None,
            "item": None,
            "create_ready": False,
            "reason": "cap_reached",
            "skipped": skipped,
            "cap": cap,
        }
    for number in sorted(owned):
        item_key = f"pr:{number}"
        if parked_unanswered(item_key, ledger):
            record_skip(item_key, None, "parked_skip")
            continue
        if is_non_default_base(number):
            record_skip(item_key, None, "non_default_base")
            continue
        entry = pr_by_number.get(number)
        if entry is not None and (entry.get("author") or "").lower() not in trusted:
            record_skip(item_key, None, "untrusted_author")

    all_job_keys = all_job_item_keys(ledger)
    merge_ready_by_item = merge_ready_prs_by_item(ledger)
    merge_ready_keys = set(merge_ready_by_item)
    merge_ready_job_keys = merge_ready_job_item_keys(ledger)
    open_issue_numbers = set()
    for entry in issues:
        try:
            open_issue_numbers.add(int(entry.get("number")))
        except (TypeError, ValueError):
            pass

    def skip_reason(item_key: str):
        if parked_unanswered(item_key, ledger):
            return "parked_skip"
        if item_key.startswith("pr:"):
            try:
                number = int(item_key.split(":", 1)[1])
            except ValueError:
                return None
            if pr_origin_parked_unanswered(number):
                return "parked_skip"
            if is_non_default_base(number):
                return "non_default_base"
            if number in stale_allow_prs:
                if pr_origin_parked_answered_create(number):
                    return "origin_answered"
                # A stale gate allow re-gates as pr:<n>, even when a
                # non-issue origin item was park-answered while eligible.
                return None
            if pr_origin_parked_answered(number):
                return "origin_answered"
            if number in stale_prs:
                # A stale gate row is re-gateable as pr:<n>, not settled.
                return None
            if item_key in merge_ready_keys:
                return "settled"
            if number not in pr_by_number or number in merge_ready_prs:
                return "settled"
            return None
        owned_pr = owned_open_pr_for_item(item_key)
        if owned_pr is not None:
            if parked_unanswered(f"pr:{owned_pr}", ledger):
                return "parked_skip"
            if is_non_default_base(owned_pr):
                return "non_default_base"
            if not item_key.startswith("issue:"):
                entry = pr_by_number.get(owned_pr)
                if (
                    entry is not None
                    and (entry.get("author") or "").lower() not in trusted
                ):
                    return "untrusted_author"
        if item_key in merge_ready_keys:
            merge_prs = merge_ready_by_item.get(item_key) or []
            if merge_prs and item_key.startswith("issue:"):
                if any(
                    number in pr_by_number
                    or pr_state_by_number.get(number) in ("OPEN", "MERGED")
                    for number in merge_prs
                ):
                    return "settled"
            elif merge_prs and any(
                number in pr_by_number
                or pr_state_by_number.get(number) != "CLOSED"
                for number in merge_prs
            ):
                return "settled"
        if item_key.startswith("issue:"):
            try:
                number = int(item_key.split(":", 1)[1])
            except ValueError:
                return None
            if owned_pr is not None:
                entry = pr_by_number.get(owned_pr)
                if (
                    entry is not None
                    and (entry.get("author") or "").lower() not in trusted
                ):
                    return "untrusted_author"
                if owned_pr in merge_ready_prs or any(
                    owned_pr in numbers for numbers in merge_ready_by_item.values()
                ):
                    return "settled"
            if number not in open_issue_numbers:
                return "settled"
        if item_key.startswith("security:alert:"):
            if item_key not in open_alert_keys:
                return "settled"
        return None

    def cap_allows_item(item_key: str) -> bool:
        if not cap_blocked:
            return True
        if not item_key.startswith("pr:"):
            return item_key in non_pr_retryable_pr_by_item
        try:
            number = int(item_key.split(":", 1)[1])
        except ValueError:
            return False
        return number in retryable_prs

    def started(item: dict) -> dict:
        item = dict(item)
        if item.get("pr_number") is None:
            existing_pr = owned_open_pr_for_item(item["item_key"])
            if existing_pr is not None:
                item["pr_number"] = existing_pr
                item["head_sha"] = pr_head_sha(
                    pr_by_number.get(existing_pr)
                )
        item["plan_path"] = latest_plan_path(item["item_key"], ledger)
        answer = _selection_answer_row(item["item_key"], ledger)
        if answer is not None:
            item["owner_answer"] = {"text": answer.get("text"), "at": answer.get("at")}
        return {
            "action": "start",
            "job": None,
            "item": item,
            "create_ready": False,
            "reason": None,
            "skipped": skipped,
            "cap": cap,
        }

    def issue_item(issue: dict, motion: str) -> dict:
        number = int(issue["number"])
        key = f"issue:{number}"
        owned_pr = owned_open_pr_for_item(key)
        pr_entry = pr_by_number.get(owned_pr) if owned_pr is not None else None
        return {
            "item_key": key,
            "motion": motion,
            "source": "issue",
            "title": issue.get("title", ""),
            "url": None,
            "issue_number": number,
            "pr_number": owned_pr,
            "tip_sha": None,
            "target_id": None,
            "head_sha": pr_head_sha(pr_entry),
        }

    def pr_item(pr: dict, motion: str) -> dict:
        number = int(pr["number"])
        return {
            "item_key": f"pr:{number}",
            "motion": motion,
            "source": "pr",
            "title": pr.get("title", ""),
            "url": None,
            "issue_number": None,
            "pr_number": number,
            "tip_sha": None,
            "target_id": None,
            "head_sha": pr_head_sha(pr),
        }

    sorted_issues = sorted(issues, key=lambda entry: int(entry.get("number", 0)))
    sorted_prs = sorted(prs, key=lambda entry: int(entry.get("number", 0)))

    for motion in policy["motions"]:
        if motion == "main-red":
            if main_health.get("state") != "red":
                continue
            tip = main_health.get("tip") or default_tip
            failing = main_health.get("failing_checks") or []
            key = f"main-red:{tip}"
            item = {
                "item_key": key,
                "motion": "main-red",
                "source": "default-branch",
                "title": "main is red: "
                + (", ".join(failing) if failing else "failing checks"),
                "url": None,
                "issue_number": None,
                "pr_number": None,
                "tip_sha": tip,
                "target_id": None,
                "head_sha": None,
            }
            reason = skip_reason(key)
            if reason in ("parked_skip", "non_default_base", "untrusted_author"):
                record_skip(key, motion, reason)
            if not cap_allows_item(key):
                continue
            if reason:
                continue
            return started(item)

        if motion in ("bugs", "security", "backlog", "stack"):
            if motion == "security" and policy["security_source"] == "alerts":
                for alert in sorted(alerts, key=_alert_sort_key):
                    key = alert_item_key(alert)
                    if key is None:
                        continue
                    if motion not in classify_motion({"kind": "alert"}, policy):
                        continue
                    reason = skip_reason(key)
                    if reason in ("parked_skip", "non_default_base", "untrusted_author"):
                        record_skip(key, motion, reason)
                    if not cap_allows_item(key):
                        continue
                    if reason:
                        continue
                    return started(
                        {
                            "item_key": key,
                            "motion": motion,
                            "source": "alert",
                            "title": alert.get("title", ""),
                            "url": None,
                            "issue_number": None,
                            "pr_number": None,
                            "tip_sha": None,
                            "target_id": key.rsplit(":", 1)[1],
                            "head_sha": None,
                        }
                    )
                continue
            for issue in sorted_issues:
                candidate = {
                    "kind": "issue",
                    "number": issue.get("number"),
                    "labels": issue.get("labels") or [],
                    "author": "",
                    "owned": False,
                    "files": None,
                }
                if motion not in classify_motion(candidate, policy):
                    continue
                item = issue_item(issue, motion)
                reason = skip_reason(item["item_key"])
                if reason in ("parked_skip", "non_default_base", "untrusted_author"):
                    record_skip(item["item_key"], motion, reason)
                if not cap_allows_item(item["item_key"]):
                    continue
                if reason:
                    continue
                return started(item)
            if motion in ("backlog", "stack"):
                for entry in sorted_prs:
                    number = int(entry["number"])
                    if is_non_default_base(number):
                        record_skip(f"pr:{number}", motion, "non_default_base")
                        continue
                    files = pr_files.get(number) if isinstance(pr_files, dict) else None
                    candidate = {
                        "kind": "pr",
                        "number": number,
                        "labels": entry.get("labels") or [],
                        "author": entry.get("author") or "",
                        "owned": number in owned and number not in retryable_prs,
                        "files": files,
                    }
                    if motion not in classify_motion(candidate, policy):
                        continue
                    item = pr_item(entry, motion)
                    reason = skip_reason(item["item_key"])
                    if reason in ("parked_skip", "non_default_base"):
                        record_skip(item["item_key"], motion, reason)
                    if not cap_allows_item(item["item_key"]):
                        continue
                    if reason:
                        continue
                    return started(item)
            continue

        if motion == "climb":
            for target in policy.get("climb_targets") or []:
                target_id = target.get("id")
                key = f"climb:{target_id}"
                reason = skip_reason(key)
                if reason in ("parked_skip", "non_default_base", "untrusted_author"):
                    record_skip(key, motion, reason)
                if not cap_allows_item(key):
                    continue
                if reason:
                    continue
                if (
                    key in all_job_keys
                    and not parked_answered(key, ledger)
                    and key not in merge_ready_job_keys
                ):
                    continue
                return started(
                    {
                        "item_key": key,
                        "motion": motion,
                        "source": "policy",
                        "title": target.get("title", ""),
                        "url": None,
                        "issue_number": None,
                        "pr_number": None,
                        "tip_sha": None,
                        "target_id": target_id,
                        "head_sha": None,
                    }
                )
            continue

        if motion == "create":
            if proposal_norm:
                create_candidates = [(create_item_key(proposal_norm), proposal_norm)]
            else:
                create_candidates = []
                seen_create_keys: set[str] = set()
                for row in ledger:
                    key = row.get("item_key") if isinstance(row, dict) else None
                    if not isinstance(key, str) or not key.startswith("create:"):
                        continue
                    if key in seen_create_keys:
                        continue
                    seen_create_keys.add(key)
                    if not parked_answered(key, ledger):
                        continue
                    recovered = recovered_create_norms.get(key) or (
                        _create_proposal_norm_from_ledger(key, ledger)
                    )
                    if recovered:
                        create_candidates.append((key, recovered))
            for key, candidate_title in create_candidates:
                reason = skip_reason(key)
                if reason in ("parked_skip", "non_default_base", "untrusted_author"):
                    record_skip(key, motion, reason)
                if not cap_allows_item(key):
                    continue
                if reason:
                    continue
                if (
                    key in all_job_keys
                    and not parked_answered(key, ledger)
                    and key not in merge_ready_job_keys
                ):
                    continue
                return started(
                    {
                        "item_key": key,
                        "motion": "create",
                        "source": "proposal",
                        "title": candidate_title,
                        "url": None,
                        "issue_number": None,
                        "pr_number": None,
                        "tip_sha": None,
                        "target_id": None,
                        "head_sha": None,
                    }
                )

    parked_skipped = any(entry.get("reason") == "parked_skip" for entry in skipped)
    if cap_blocked:
        reason = "cap_reached"
    elif parked_skipped:
        reason = "parked_skip"
    else:
        reason = "nothing_actionable"
    return {
        "action": "none",
        "job": None,
        "item": None,
        "create_ready": create_enabled and not cap_blocked,
        "reason": reason,
        "skipped": skipped,
        "cap": cap,
    }


def apply_check_paths(checks, changed_paths) -> list[dict]:
    applicable = []
    paths_list = list(changed_paths or [])
    for check in checks:
        paths = check.get("paths")
        if paths is None:
            applicable.append(check)
            continue
        if any(
            glob_match(pattern, path) for pattern in paths for path in paths_list
        ):
            applicable.append(check)
    return applicable


# ---------------------------------------------------------------------------
# Diff facts and the boundary classifier (pure)
# ---------------------------------------------------------------------------


_RAW_DIFF_MODE_RE = re.compile(r"^[0-7]{6}$")
_RAW_DIFF_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_RAW_DIFF_STATUS_RE = re.compile(r"^[A-Z][0-9]*$")


def parse_raw_diff(raw_text: str) -> list[dict]:
    tokens = raw_text.split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()
    files = []
    index = 0
    while index < len(tokens):
        header = tokens[index]
        if not header.startswith(":"):
            raise DiffParseError(f"malformed raw diff record: {header!r}")
        parts = header[1:].split(" ")
        if len(parts) != 5:
            raise DiffParseError(f"malformed raw diff header: {header!r}")
        old_mode, new_mode, old_sha, new_sha, status = parts
        if (
            not _RAW_DIFF_MODE_RE.match(old_mode)
            or not _RAW_DIFF_MODE_RE.match(new_mode)
            or not _RAW_DIFF_SHA_RE.match(old_sha)
            or not _RAW_DIFF_SHA_RE.match(new_sha)
            or not _RAW_DIFF_STATUS_RE.match(status)
        ):
            raise DiffParseError(f"malformed raw diff header: {header!r}")
        index += 1
        if status[0] in ("R", "C"):
            if index + 1 >= len(tokens):
                raise DiffParseError(f"raw diff rename missing paths: {header!r}")
            old_path = tokens[index]
            new_path = tokens[index + 1]
            if not old_path or not new_path:
                raise DiffParseError(f"raw diff rename has empty path: {header!r}")
            index += 2
            path = new_path
            files.append(
                {
                    "path": path,
                    "old_path": old_path,
                    "old_mode": old_mode,
                    "new_mode": new_mode,
                    "status": status[0],
                    "renamed": True,
                }
            )
        else:
            if index >= len(tokens) or not tokens[index]:
                raise DiffParseError(f"raw diff record missing path: {header!r}")
            path = tokens[index]
            index += 1
            files.append(
                {
                    "path": path,
                    "old_path": path,
                    "old_mode": old_mode,
                    "new_mode": new_mode,
                    "status": status[0],
                    "renamed": False,
                }
            )
    return files


def parse_numstat(text: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for chunk in text.split("\0"):
        if not chunk:
            continue
        parts = chunk.split("\t", 2)
        if len(parts) < 3:
            raise ValueError(f"malformed numstat record: {chunk!r}")
        added_field, deleted_field, path = parts
        if not path:
            raise ValueError(f"numstat record has an empty path: {chunk!r}")
        binary = added_field == "-" or deleted_field == "-"
        try:
            added = None if binary else int(added_field)
            deleted = None if binary else int(deleted_field)
        except ValueError as exc:
            raise ValueError(f"malformed numstat counts: {chunk!r}: {exc}")
        out[path] = {"added": added, "deleted": deleted, "binary": binary}
    return out


_C_ESCAPES = {
    "a": 7,
    "b": 8,
    "t": 9,
    "n": 10,
    "v": 11,
    "f": 12,
    "r": 13,
    '"': 34,
    "\\": 92,
}

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

_HEADER_META_PREFIXES = (
    "index ",
    "old mode ",
    "new mode ",
    "new file mode ",
    "deleted file mode ",
    "similarity index ",
    "dissimilarity index ",
    "rename from ",
    "rename to ",
    "copy from ",
    "copy to ",
    "Binary files ",
    "GIT binary patch",
)


def _unquote_c_path(token: str) -> str:
    """Decode one git C-quoted path string (`"..."` with octal byte escapes)."""
    if not token.startswith('"'):
        return token
    if len(token) < 2 or not token.endswith('"'):
        raise DiffParseError(f"unterminated quoted path: {token!r}")
    body = token[1:-1]
    out = bytearray()
    index = 0
    while index < len(body):
        char = body[index]
        if char != "\\":
            out.extend(char.encode("utf-8"))
            index += 1
            continue
        index += 1
        if index >= len(body):
            raise DiffParseError(f"dangling escape in quoted path: {token!r}")
        escape = body[index]
        if escape in _C_ESCAPES:
            out.append(_C_ESCAPES[escape])
            index += 1
            continue
        if escape in "01234567":
            octal = body[index : index + 3]
            if len(octal) < 3 or any(c not in "01234567" for c in octal):
                raise DiffParseError(f"invalid octal escape in quoted path: {token!r}")
            out.append(int(octal, 8) & 0xFF)
            index += 3
            continue
        raise DiffParseError(f"unknown escape \\{escape} in quoted path: {token!r}")
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DiffParseError(f"quoted path is not valid UTF-8: {token!r}: {exc}")


def _header_path(line: str, prefix: str):
    """Return the repo path from a `--- <old>` / `+++ <new>` header, or None for /dev/null."""
    raw = line[4:]
    # Git appends one TAB after an unquoted OR C-quoted header path that
    # contains whitespace. A real path ending in TAB is C-quoted, so stripping
    # one trailing TAB here never shortens a name.
    if raw.endswith("\t"):
        raw = raw[:-1]
    if raw.startswith('"'):
        decoded = _unquote_c_path(raw)
        if decoded == "/dev/null":
            return None
        if not decoded.startswith(prefix):
            raise DiffParseError(f"path header {line!r} does not start with {prefix!r}")
        path = decoded[len(prefix) :]
        if not path:
            raise DiffParseError(f"empty path in header: {line!r}")
        return path
    if raw == "/dev/null":
        return None
    if not raw.startswith(prefix):
        raise DiffParseError(f"path header {line!r} does not start with {prefix!r}")
    path = raw[len(prefix) :]
    if not path:
        raise DiffParseError(f"empty path in header: {line!r}")
    return path


def _parse_diff_line_hunks_detail(diff_text: str):
    """Parse a unified diff into flat lines, hunk groups, and line positions.

    Returns ``(added, deleted, added_hunks, deleted_hunks, added_positions,
    deleted_positions)``. The position maps parallel the flat line maps with
    0-based line indices in the new/old file. Hunk groups let callers whose
    state must reset at hunk boundaries (Rust raw-string scanning) scan each
    hunk separately. See parse_diff_lines for the structural contract.
    """
    added: dict[str, list[str]] = {}
    deleted: dict[str, list[str]] = {}
    added_hunks: dict[str, list[list[str]]] = {}
    deleted_hunks: dict[str, list[list[str]]] = {}
    added_positions: dict[str, list[int]] = {}
    deleted_positions: dict[str, list[int]] = {}
    lines = diff_text.split("\n")
    total = len(lines)
    index = 0
    in_file = False
    seen_old_header = False
    seen_new_header = False
    current_path = None
    old_path = None

    while index < total:
        line = lines[index]
        if line.startswith("diff --git "):
            if in_file and seen_old_header and not seen_new_header:
                raise DiffParseError("dangling old path header before next file")
            in_file = True
            seen_old_header = False
            seen_new_header = False
            current_path = None
            old_path = None
            index += 1
            continue
        if not in_file:
            if line == "" and index == total - 1:
                index += 1
                continue
            raise DiffParseError(
                f"line {index + 1}: content before a diff --git header: {line!r}"
            )
        if not seen_new_header:
            if line.startswith("--- "):
                if seen_old_header:
                    raise DiffParseError(f"line {index + 1}: duplicate old path header")
                old_path = _header_path(line, "a/")
                seen_old_header = True
                index += 1
                continue
            if line.startswith("+++ "):
                if not seen_old_header:
                    raise DiffParseError(
                        f"line {index + 1}: new path header without old path header"
                    )
                new_path = _header_path(line, "b/")
                current_path = new_path if new_path is not None else old_path
                if current_path is None:
                    raise DiffParseError(f"line {index + 1}: both path headers are /dev/null")
                added.setdefault(current_path, [])
                deleted.setdefault(current_path, [])
                added_hunks.setdefault(current_path, [])
                deleted_hunks.setdefault(current_path, [])
                added_positions.setdefault(current_path, [])
                deleted_positions.setdefault(current_path, [])
                seen_new_header = True
                index += 1
                continue
            if not seen_old_header and line.startswith(_HEADER_META_PREFIXES):
                index += 1
                continue
            if line.startswith("@@") and not seen_new_header:
                raise DiffParseError(f"line {index + 1}: hunk header before path headers")
            if line == "" and index == total - 1:
                index += 1
                continue
            raise DiffParseError(f"line {index + 1}: unexpected line in file headers: {line!r}")

        if line.startswith("@@"):
            match = _HUNK_HEADER_RE.match(line)
            if match is None:
                raise DiffParseError(f"line {index + 1}: malformed hunk header: {line!r}")
            old_remaining = int(match.group(2)) if match.group(2) is not None else 1
            new_remaining = int(match.group(4)) if match.group(4) is not None else 1
            old_line = int(match.group(1))
            new_line = int(match.group(3))
            hunk_added: list[str] = []
            hunk_deleted: list[str] = []
            index += 1
            while old_remaining > 0 or new_remaining > 0:
                if index >= total:
                    raise DiffParseError(
                        f"truncated hunk: expected {old_remaining} old / "
                        f"{new_remaining} new lines"
                    )
                hunk_line = lines[index]
                if hunk_line.startswith("\\"):
                    index += 1
                    continue
                if hunk_line.startswith("-") and old_remaining > 0:
                    value = hunk_line[1:]
                    deleted.setdefault(current_path, []).append(value)
                    deleted_positions.setdefault(current_path, []).append(
                        old_line - 1
                    )
                    hunk_deleted.append(value)
                    old_line += 1
                    old_remaining -= 1
                    index += 1
                    continue
                if hunk_line.startswith("+") and new_remaining > 0:
                    value = hunk_line[1:]
                    added.setdefault(current_path, []).append(value)
                    added_positions.setdefault(current_path, []).append(
                        new_line - 1
                    )
                    hunk_added.append(value)
                    new_line += 1
                    new_remaining -= 1
                    index += 1
                    continue
                if hunk_line.startswith(" ") and old_remaining > 0 and new_remaining > 0:
                    old_line += 1
                    new_line += 1
                    old_remaining -= 1
                    new_remaining -= 1
                    index += 1
                    continue
                raise DiffParseError(
                    f"line {index + 1}: hunk accounting mismatch (expected "
                    f"{old_remaining} old / {new_remaining} new lines): {hunk_line!r}"
                )
            if hunk_added:
                added_hunks.setdefault(current_path, []).append(hunk_added)
            if hunk_deleted:
                deleted_hunks.setdefault(current_path, []).append(hunk_deleted)
            continue
        if line.startswith("\\"):
            index += 1
            continue
        if line == "" and index == total - 1:
            index += 1
            continue
        if line.startswith("--- ") or line.startswith("+++ "):
            raise DiffParseError(f"line {index + 1}: duplicate path header after hunks")
        raise DiffParseError(f"line {index + 1}: unexpected line after hunks: {line!r}")

    if in_file and seen_old_header and not seen_new_header:
        raise DiffParseError("dangling old path header at end of diff")
    return (
        added,
        deleted,
        added_hunks,
        deleted_hunks,
        added_positions,
        deleted_positions,
    )


def _parse_diff_line_hunks(diff_text: str):
    """Parse a unified diff into flat lines and per-hunk line groups.

    Returns ``(added, deleted, added_hunks, deleted_hunks)``: the flat
    path-to-lines maps plus path-to-list-of-hunks so callers whose state must
    reset at hunk boundaries (Rust raw-string scanning) can scan each hunk
    separately. See parse_diff_lines for the structural contract.
    """
    added, deleted, added_hunks, deleted_hunks, _, _ = (
        _parse_diff_line_hunks_detail(diff_text)
    )
    return added, deleted, added_hunks, deleted_hunks


def parse_diff_lines(diff_text: str):
    """Parse a unified diff's added/deleted lines structurally.

    Splits on "\\n" only and consumes each file's `--- `/`+++ ` header pair
    only before its first `@@` hunk; each hunk then consumes exactly the
    old/new line counts its `@@ -a,b +c,d @@` header declares, so an added
    content line that renders as `+++ ` is content rather than a header.
    Git-quoted paths are C-unquoted. Malformed hunk accounting raises
    DiffParseError, which classify_boundary maps to unclassified fail-closed.
    """
    added, deleted, _, _ = _parse_diff_line_hunks(diff_text)
    return added, deleted


def _version_epoch_major(version: str):
    """(epoch, release major) for ordering, or None when unparseable."""
    match = re.match(r"(?:(\d+)!)?(\d+)", version)
    if match is None:
        return None
    try:
        epoch = int(match.group(1)) if match.group(1) is not None else 0
        major = int(match.group(2))
    except (ValueError, OverflowError):
        return None
    return (epoch, major)


def _adjust_exclusive_upper_bounds(text: str, *, pep440: bool = False) -> str:
    """Make an exclusive upper bound's highest admitted major explicit.

    Only a full version token that truly excludes the whole next major is
    collapsed. Semver bare ``-0`` (optionally with ``+build``) admits no
    release of that major and normalizes; semver prereleases otherwise admit
    prereleases of the major and stay untouched. PEP 440 suffixes (``.postN``,
    ``.devN``, pre-releases, local versions and legacy ``-N`` posts) admit
    next-major versions and are never collapsed. A PEP 440 epoch prefix
    (``N!``) is preserved so an epoch bump is never collapsed into a
    release-major drop. ``+build`` is precedence-neutral for semver.
    """
    def replace(match):
        token = match.group("token")
        if not _version_digit_runs_within_limit(token):
            return match.group(0)
        parts = re.fullmatch(r"v?(?:(\d+)!)?(\d+)((?:\.\d+)*)(.*)", token)
        if parts is None:
            return match.group(0)
        try:
            epoch = int(parts.group(1)) if parts.group(1) is not None else 0
            major = int(parts.group(2))
            release_rest = [
                int(part) for part in re.findall(r"\d+", parts.group(3) or "")
            ]
        except (ValueError, OverflowError):
            return match.group(0)
        suffix = parts.group(4)
        if any(part != 0 for part in release_rest):
            return match.group(0)
        if pep440:
            if suffix:
                return match.group(0)
            collapsed = f"{max(major - 1, 0)}.0.0"
            if epoch:
                return f"<{epoch}!{collapsed}"
            return f"<{collapsed}"
        if epoch:
            return match.group(0)
        if suffix and suffix != "-0":
            if re.fullmatch(r"\+(?:[0-9A-Za-z.-]+)", suffix) is None and (
                re.fullmatch(r"-0\+(?:[0-9A-Za-z.-]+)", suffix) is None
            ):
                return match.group(0)
        build_match = re.search(r"(\+[0-9A-Za-z.-]+)$", suffix or "")
        build = build_match.group(1) if build_match else ""
        return f"<{max(major - 1, 0)}.0.0{build}"

    return re.sub(
        r"<\s*(?!=)\s*(?P<token>v?(?:\d+!)?\d+(?:\.\d+)*(?:[A-Za-z0-9_.+-]*))"
        r"(?![A-Za-z0-9_.+!-])",
        replace,
        text,
    )


def _version_key(version: str):
    """Sort key with PEP 440 epoch compared before the release number."""
    match = re.match(r"v?(?:(\d+)!)?(\d+)(?:\.(\d+))?(?:\.(\d+))?", version)
    if match is None:
        return (-1, -1, -1, -1, version)
    try:
        epoch = int(match.group(1)) if match.group(1) is not None else 0
        major, minor, patch = (
            int(part) if part is not None else 0
            for part in match.groups()[1:]
        )
    except (ValueError, OverflowError):
        return (-1, -1, -1, -1, version)
    return (epoch, major, minor, patch, version)


_HYPHEN_RANGE_RE = re.compile(
    r"""(?:^|[\s,(])([^\s,()]+)\s+-\s*([^\s,()]*)(?=$|[\s,)])"""
)


def _has_unbounded_hyphen_upper(text: str) -> bool:
    """True when a semver hyphen range has a wildcard/empty upper bound.

    npm semver treats ``1.0.0 - *`` (or ``x``/``x.x``/``*.*``/blank) as
    ``>=1.0.0``: no finite upper major.
    """
    for branch in text.split("||"):
        for match in _HYPHEN_RANGE_RE.finditer(branch):
            upper = match.group(2).strip()
            if upper:
                upper = upper.split("+", 1)[0].strip()
                upper = upper.split("-", 1)[0].strip()
                upper = upper.lstrip("<>=^~ \t").lstrip("vV")
            if not upper:
                return True
            major = upper.split(".", 1)[0]
            if major in ("", "*", "x", "X"):
                return True
    return False


def _has_unbounded_lower_bound(text: str) -> bool:
    if _has_unbounded_hyphen_upper(text):
        return True
    branches = text.split("||")
    if len(branches) > 1:
        for branch in branches:
            branch = branch.strip()
            if not branch or branch.lower() in _NO_VERSION_SPECS:
                return True
            if _VERSION_TOKEN_RE.search(branch) is None:
                return True
    for branch in branches:
        branch = branch.strip()
        if not branch:
            continue
        if not re.search(r"(?:^|[\s,(])(?:>=|>)\s*v?\d", branch):
            continue
        if re.search(r"(?:^|[\s,(])(?:<=|<)\s*v?\d", branch):
            continue
        if "^" in branch or "~" in branch:
            continue
        return True
    return False


def _is_not_equal_only_spec(text: str) -> bool:
    if "!=" not in text:
        return False
    return re.search(r"[=<>~^]", text.replace("!=", " ")) is None


def _strip_peer_parentheticals(text: str) -> str:
    out = []
    depth = 0
    for char in text:
        if char == "(":
            depth += 1
            continue
        if char == ")" and depth > 0:
            depth -= 1
            continue
        if depth == 0:
            out.append(char)
    return "".join(out).strip()


def _version_from_patch_spec(text: str, *, _depth: int = 0):
    if _depth > 64:
        return False, None
    rest = text.split(":", 1)[1]
    rest = rest.split("::", 1)[0]
    decoded = unquote(rest).split("#", 1)[0]
    decoded = decoded.split("::", 1)[0]
    if decoded.startswith("@"):
        slash = decoded.find("/")
        at = decoded.find("@", slash + 1 if slash != -1 else 1)
    else:
        at = decoded.find("@")
    if at == -1:
        return True, None
    raw_version_spec = decoded[at + 1 :].strip()
    if (
        "(" in raw_version_spec or ")" in raw_version_spec
    ) and not _pnpm_paren_suffix_groups_ok(raw_version_spec):
        return False, None
    version_spec = _strip_peer_parentheticals(raw_version_spec)
    if not version_spec:
        return True, None
    return _version_from_spec(version_spec, _depth=_depth)


_VERSION_RANGE_OPERATORS = frozenset(
    {">=", "<=", "===", "==", "!=", "~=", "~>", ">", "<", "=", "^", "~"}
)
_VERSION_RANGE_OPERATOR_ORDER = (
    "===",
    ">=",
    "<=",
    "==",
    "!=",
    "~=",
    "~>",
    ">",
    "<",
    "=",
    "^",
    "~",
)


def _version_digit_runs_within_limit(text: str) -> bool:
    """True when every run of digits is within Python's int() digit limit."""
    run = 0
    for char in text:
        if char.isdigit():
            run += 1
            if run > _VERSION_DIGIT_RUN_LIMIT:
                return False
        else:
            run = 0
    return True


def _version_bare_atom_ok(token: str, *, pep440: bool = False) -> bool:
    """True for one valid version atom; single linear pass, no backtracking."""
    if not token or not token.isascii():
        return False
    if not _version_digit_runs_within_limit(token):
        return False
    if token.lower() in ("latest", "next"):
        return True
    length = len(token)
    index = 0
    if token[0] in "vV":
        index = 1
    digits_end = index
    while digits_end < length and token[digits_end].isdigit():
        digits_end += 1
    if (
        digits_end > index
        and digits_end < length
        and token[digits_end] == "!"
    ):
        index = digits_end + 1
    if index >= length:
        return False
    if token[index] in "xX*":
        index += 1
    elif token[index].isdigit():
        index += 1
        while index < length and token[index].isdigit():
            index += 1
    else:
        return False
    while (
        index + 1 < length
        and token[index] == "."
        and (token[index + 1].isdigit() or token[index + 1] in "xX*")
    ):
        if token[index + 1].isdigit():
            index += 2
            while index < length and token[index].isdigit():
                index += 1
        else:
            index += 2
    if index < length and token[index].isalpha():
        word_end = index
        while word_end < length and token[word_end].isalpha():
            word_end += 1
        word = token[index:word_end].lower()
        digits_end = word_end
        while digits_end < length and token[digits_end].isdigit():
            digits_end += 1
        if word not in _VERSION_DIRECT_SUFFIXES and not (
            pep440
            and word in _VERSION_PEP440_ALIAS_SUFFIXES
            and digits_end > word_end
        ):
            return False
        index = digits_end
    while index < length and (
        token[index] in ".-" or (pep440 and token[index] == "_")
    ):
        separator = token[index]
        index += 1
        if index >= length:
            return False
        if separator == "_":
            word_end = index
            while word_end < length and token[word_end].isalpha():
                word_end += 1
            word = token[index:word_end].lower()
            direct = word in ("dev", "post", "rc") or (
                pep440 and word in ("a", "b", "c")
            )
            alias = pep440 and word in _VERSION_PEP440_ALIAS_SUFFIXES
            if not direct and not alias:
                return False
            index = word_end
            digits_start = index
            while index < length and token[index].isdigit():
                index += 1
            if alias and index == digits_start:
                return False
            continue
        if not token[index].isalnum():
            return False
        while index < length and token[index].isalnum():
            index += 1
    if index < length and token[index] == "+":
        index += 1
        if index >= length:
            return False
        while True:
            start = index
            while index < length and token[index].isalnum():
                index += 1
            if index == start:
                return False
            if index < length and (
                token[index] in ".-" or (pep440 and token[index] == "_")
            ):
                index += 1
                if index >= length:
                    return False
                continue
            break
    return index == length


def _version_range_atom_ok(token: str, *, pep440: bool = False) -> bool:
    for operator in _VERSION_RANGE_OPERATOR_ORDER:
        if token.startswith(operator):
            return _version_bare_atom_ok(
                token[len(operator) :], pep440=pep440
            )
    return _version_bare_atom_ok(token, pep440=pep440)


def _version_range_syntax_ok(text: str, *, pep440: bool = False) -> bool:
    """True when text is only version tokens/range operators (no junk tail)."""
    if not text or not text.strip():
        return False
    for branch in text.split("||"):
        branch = branch.strip()
        if not branch:
            return False
        tokens = [token for token in re.split(r"[\s,]+", branch) if token]
        if not tokens:
            return False
        seen = False
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token in _VERSION_RANGE_OPERATORS:
                if index + 1 >= len(tokens) or not _version_bare_atom_ok(
                    tokens[index + 1], pep440=pep440
                ):
                    return False
                seen = True
                index += 2
                continue
            if token == "-":
                if not seen:
                    return False
                if index + 1 < len(tokens):
                    if not _version_range_atom_ok(
                        tokens[index + 1], pep440=pep440
                    ):
                        return False
                    index += 2
                    continue
                index += 1
                continue
            if not _version_range_atom_ok(token, pep440=pep440):
                return False
            seen = True
            index += 1
        if not seen:
            return False
    return True


def _pnpm_paren_suffix_groups_ok(text: str) -> bool:
    """True when every parenthetical group is a strict peer/patch marker."""
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == ")":
            return False
        if char != "(":
            index += 1
            continue
        close = text.find(")", index + 1)
        if close == -1:
            return False
        inner = text[index + 1 : close]
        if "(" in inner:
            return False
        if (
            _pnpm_patch_hash_value(inner) is None
            and _pnpm_peer_suffix_parts(inner) is None
            and not _pnpm_explicit_peer_marker_parts(inner)
        ):
            return False
        index = close + 1
    return True


def _version_from_npm_chain_simple(
    text: str, *, pep440: bool, _depth: int
):
    """Fast linear path for bare nested ``npm:`` alias chains."""
    length_total = len(text)
    start = 4
    pending_outer = None
    while True:
        if start >= length_total:
            return False, None
        at = text.find("@", start)
        if at == -1:
            if pending_outer is None:
                pending_outer = (start, length_total)
            segment_start = start
        else:
            if at <= start:
                return False, None
            segment_start = at + 1
            if segment_start >= length_total:
                return False, None
        length = length_total - segment_start
        if (
            length <= 8
            and text[segment_start:length_total].lower()
            in _NO_VERSION_SPECS
        ):
            ok, version = True, None
            break
        if (
            length >= 6
            and text[segment_start : segment_start + 6].lower() == "patch:"
        ):
            ok, version = _version_from_patch_spec(
                text[segment_start:length_total], _depth=_depth + 1
            )
            break
        if (
            length >= 4
            and text[segment_start : segment_start + 4].lower() == "npm:"
        ):
            start = segment_start + 4
            continue
        ok, version = _version_from_spec(
            text[segment_start:length_total], pep440=pep440, _depth=_depth
        )
        break
    if pending_outer is not None and not (ok and version is not None):
        p_start, p_end = pending_outer
        if re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._~-]*", text[p_start:p_end]
        ):
            ok, version = True, None
        else:
            ok, version = False, None
    return ok, version


def _version_from_npm_chain_spec(text: str, *, pep440: bool, _depth: int):
    """Unwrap leading `npm:` aliases in linear time.

    `text` is normalized and starts with `npm:` (case-insensitive). Mirrors
    the npm branch semantics without reslicing/re-lowering the remainder on
    each prefix.
    """
    if "(" in text or ")" in text:
        if not _pnpm_paren_suffix_groups_ok(text):
            return False, None
    if (
        "(" not in text
        and ")" not in text
        and "/" not in text
        and ";" not in text
        and "'" not in text
        and '"' not in text
        and re.search(r"\s", text) is None
    ):
        return _version_from_npm_chain_simple(
            text, pep440=pep440, _depth=_depth
        )
    buf = _strip_peer_parentheticals(text)
    n = len(buf)
    at_positions = [match.start() for match in re.finditer("@", buf)]
    slash_positions = [match.start() for match in re.finditer("/", buf)]
    ws_positions = [match.start() for match in re.finditer(r"\s", buf)]
    semi_positions = [match.start() for match in re.finditer(";", buf)]

    def next_position(positions, start, end):
        index = bisect.bisect_left(positions, start)
        if index < len(positions) and positions[index] < end:
            return positions[index]
        return -1

    def has_position(positions, start, end):
        index = bisect.bisect_left(positions, start)
        return index < len(positions) and positions[index] < end

    def trim(start, end):
        while start < end and buf[start].isspace():
            start += 1
        while end > start and buf[end - 1].isspace():
            end -= 1
        return start, end

    def normalize(start, end):
        start, end = trim(start, end)
        if (
            end - start >= 2
            and buf[start] in ("'", '"')
            and buf[end - 1] == buf[start]
        ):
            start, end = trim(start + 1, end - 1)
        semi = next_position(semi_positions, start, end)
        if semi != -1:
            end = semi
            while end > start and buf[end - 1].isspace():
                end -= 1
        return start, end

    pending_outer = None
    start, end = trim(4, n)
    if start >= end:
        return False, None
    while True:
        if buf[start] == "@":
            slash = next_position(slash_positions, start, end)
            if slash == -1 or slash - start <= 1:
                return False, None
            at = next_position(at_positions, slash + 1, end)
            name_end = at if at != -1 else end
            if (
                name_end <= slash + 1
                or has_position(slash_positions, slash + 1, name_end)
                or has_position(ws_positions, start, name_end)
            ):
                return False, None
            if at == -1:
                ok, version = True, None
                break
            value_start = at + 1
            while value_start < end and buf[value_start].isspace():
                value_start += 1
            if value_start >= end or has_position(
                slash_positions, value_start, end
            ):
                return False, None
            next_start, next_end = value_start, end
        else:
            at = next_position(at_positions, start, end)
            name_end = at if at != -1 else end
            if (
                name_end <= start
                or has_position(slash_positions, start, name_end)
                or has_position(ws_positions, start, name_end)
            ):
                return False, None
            if at != -1:
                value_start = at + 1
                while value_start < end and buf[value_start].isspace():
                    value_start += 1
                if value_start >= end or has_position(
                    slash_positions, value_start, end
                ):
                    return False, None
                next_start, next_end = value_start, end
            else:
                if pending_outer is None:
                    pending_outer = (start, end)
                next_start, next_end = start, end
        start, end = normalize(next_start, next_end)
        length = end - start
        if length <= 8 and buf[start:end].lower() in _NO_VERSION_SPECS:
            ok, version = True, None
            break
        if length >= 6 and buf[start : start + 6].lower() == "patch:":
            ok, version = _version_from_patch_spec(
                buf[start:end], _depth=_depth + 1
            )
            break
        if length >= 4 and buf[start : start + 4].lower() == "npm:":
            start, end = trim(start + 4, end)
            if start >= end:
                return False, None
            continue
        ok, version = _version_from_spec(
            buf[start:end], pep440=pep440, _depth=_depth
        )
        break
    if pending_outer is not None and not (ok and version is not None):
        p_start, p_end = pending_outer
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._~-]*", buf[p_start:p_end]):
            ok, version = True, None
        else:
            ok, version = False, None
    return ok, version


def _version_from_spec(spec: str, *, pep440: bool = False, _depth: int = 0):
    """(ok, version) for a dependency version spec; version may be None.

    Range specs yield the highest admitted/major-visible version token so a
    widened range (``||``, comma/space bounds) cannot hide a higher major.
    An unbounded lower bound also carries an internal marker so it compares as
    admitting arbitrary higher majors.
    """
    if not isinstance(spec, str) or _depth > 64:
        return False, None
    text = spec.strip()
    if len(text) >= 2 and text[0] in ("'", '"') and text[-1] == text[0]:
        text = text[1:-1].strip()
    if ";" in text:
        text = text.split(";", 1)[0].strip()
    if text.lower() in _NO_VERSION_SPECS:
        return True, None
    lowered = text.lower()
    if lowered.startswith("patch:"):
        return _version_from_patch_spec(text, _depth=_depth + 1)
    if lowered.startswith("npm:"):
        return _version_from_npm_chain_spec(
            text, pep440=pep440, _depth=_depth
        )
    if lowered.startswith(_SPEC_PROTOCOL_PREFIXES):
        return True, None
    if _is_not_equal_only_spec(text):
        tokens = _VERSION_TOKEN_RE.findall(text)
        if not tokens:
            return True, None
        if any(
            not _version_digit_runs_within_limit(token) for token in tokens
        ):
            return False, None
        version = max(tokens, key=_version_key)
        return True, version + _UNBOUNDED_MARKER
    version_text = text
    if "_" in text or "(" in text:
        stripped = _pnpm_strip_peer_suffix(text)
        if stripped != text and "/" not in stripped:
            version_text = stripped
    if not _version_range_syntax_ok(version_text, pep440=pep440):
        return False, None
    tokens = _VERSION_TOKEN_RE.findall(
        _adjust_exclusive_upper_bounds(version_text, pep440=pep440)
    )
    if not tokens:
        return False, None
    version = max(tokens, key=_version_key)
    if _has_unbounded_lower_bound(version_text):
        return True, version + _UNBOUNDED_MARKER
    return True, version


def _manifest_kind(path: str) -> str:
    base = path.rsplit("/", 1)[-1].casefold()
    if base == "go.mod":
        return "go_mod"
    if base == "go.sum":
        return "go_sum"
    if base == "package.json":
        return "npm"
    if base in ("package-lock.json", "npm-shrinkwrap.json"):
        return "npm_lock"
    if base == "cargo.toml":
        return "cargo"
    if base == "cargo.lock":
        return "cargo_lock"
    if base == "yarn.lock":
        return "yarn"
    if base == "pnpm-lock.yaml":
        return "pnpm"
    if base == "pnpm-workspace.yaml":
        return "pnpm_workspace"
    if base == "poetry.lock":
        return "poetry_lock"
    if base == "uv.lock":
        return "uv_lock"
    if base == "pipfile.lock":
        return "pipfile_lock"
    if base == "pipfile":
        return "pipfile"
    if base.endswith(".txt") or base.endswith(".in"):
        return "requirements"
    return "toml"


def _go_replace_module_name(name: str) -> str:
    """Literal Go module path for replace directives: case and /vN kept."""
    text = name.strip()
    if (
        not text
        or text.startswith((".", "/"))
        or text in (".", "..")
        or any(ch.isspace() for ch in text)
    ):
        return ""
    return text


def _parse_go_replace_pairs(body: str):
    """Parse one go.mod replace directive into (entries, ok).

    Each entry is ``(left_key, target)`` keyed by the literal replaced
    (left-hand) module path and its optional version, with the normalized
    full right-hand target (``module:<literal name>@<version>`` or
    ``path:<normalized path>``).
    """
    text = re.sub(r"\s+//.*$", "", body.strip()).strip()
    match = re.match(r"^(.+?)\s*=>\s*(.+)$", text)
    if match is None:
        return [], False
    left_tokens = match.group(1).split()
    right_tokens = match.group(2).split()
    if not (1 <= len(left_tokens) <= 2) or not (1 <= len(right_tokens) <= 2):
        return [], False
    left_module = _go_replace_module_name(left_tokens[0])
    if not left_module:
        return [], False
    left_version = None
    if len(left_tokens) == 2:
        if not left_tokens[1].startswith(("v", "V")):
            return [], False
        left_version = left_tokens[1].lstrip("vV")
        if not left_version or not _version_digit_runs_within_limit(left_version):
            return [], False
    left_key = (
        f"{left_module}@{left_version}" if left_version else left_module
    )
    right_name = right_tokens[0]
    if len(right_tokens) == 1:
        if right_name.startswith(("./", "../", "/")) or right_name in (".", ".."):
            target = "path:" + posixpath.normpath(right_name)
        else:
            module = _go_replace_module_name(right_name)
            if not module:
                return [], False
            target = f"module:{module}"
    else:
        if not right_tokens[1].startswith(("v", "V")):
            return [], False
        right_version = right_tokens[1].lstrip("vV")
        if not right_version or not _version_digit_runs_within_limit(right_version):
            return [], False
        module = _go_replace_module_name(right_name)
        if not module:
            return [], False
        target = f"module:{module}@{right_version}"
    return [(left_key, target)], True


def _record_go_replace(pairs, entries) -> None:
    if not entries or not isinstance(pairs, _DependencyPairs):
        return
    try:
        table = json.loads(pairs.source_tables.get("go_mod.replace", "{}"))
    except (json.JSONDecodeError, ValueError, RecursionError):
        table = {}
    if not isinstance(table, dict):
        table = {}
    for left_key, target in entries:
        module, sep, version = left_key.partition("@")
        left_version = version if sep else None
        pairs.record_source(module, left_version, target)
        bucket = table.setdefault(left_key, [])
        if not isinstance(bucket, list):
            bucket = []
            table[left_key] = bucket
        if target not in bucket:
            bucket.append(target)
    pairs.source_tables["go_mod.replace"] = json.dumps(
        {key: sorted(value) for key, value in sorted(table.items())},
        sort_keys=True,
        separators=(",", ":"),
    )


def _go_retract_entry_ok(text: str) -> bool:
    text = re.sub(r"\s+//.*$", "", text.strip()).strip()
    if not text:
        return False
    if text.startswith("[") and text.endswith("]"):
        entries = [entry.strip() for entry in text[1:-1].split(",")]
        if not entries or any(not entry for entry in entries):
            return False
    else:
        entries = [text]
    return all(_GO_RETRACT_VERSION_RE.match(entry) for entry in entries)


def _strip_requirement_comment(text: str) -> str:
    return re.sub(r"(?:^|\s)#.*$", "", text).strip()


def _requirement_option_tokens_ok(text: str) -> bool:
    tokens = text.split()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("--hash="):
            if not token[len("--hash=") :]:
                return False
        elif token.startswith(("--global-option=", "--install-option=")):
            if not token.split("=", 1)[1]:
                return False
        elif token in ("--global-option", "--install-option"):
            if index + 1 >= len(tokens) or not tokens[index + 1]:
                return False
            index += 1
        else:
            return False
        index += 1
    return True


def _requirement_marker_tail_ok(marker_tail: str) -> bool:
    """Accept arbitrary marker text but validate option-shaped tail tokens."""
    text = marker_tail
    quote = None
    scalar_start = True
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if quote == "'":
            if char == "'":
                if index + 1 < length and text[index + 1] == "'":
                    index += 2
                    continue
                quote = None
                scalar_start = False
            index += 1
            continue
        if quote == '"':
            if char == "\\":
                index += 2
                continue
            if char == '"':
                quote = None
                scalar_start = False
            index += 1
            continue
        if char in ("'", '"') and scalar_start:
            quote = char
            scalar_start = False
            index += 1
            continue
        if (
            char == "-"
            and index + 1 < length
            and text[index + 1] == "-"
            and (index == 0 or text[index - 1].isspace())
        ):
            return _requirement_option_tokens_ok(text[index:].strip())
        if char.isspace() or char in "=<>!(),":
            scalar_start = True
        else:
            scalar_start = False
        index += 1
    return True


def _requirement_marker_tail(
    line: str, *, strip_backslash: bool = False
) -> str | None:
    """Normalized PEP 508 marker tail for a requirement line, if present.

    Trailing per-requirement option tokens (for example ``--hash=``) are not
    part of the environment marker, so they are split off before normalizing.
    """
    text = line.strip()
    if strip_backslash:
        text = text.rstrip("\\").strip()
    text = _strip_requirement_comment(text)
    if not text or ";" not in text:
        return None
    _requirement, marker_tail = text.split(";", 1)
    if not _requirement_marker_tail_ok(marker_tail):
        return None
    marker_text, _options_ok = _split_requirement_trailing_options(marker_tail)
    if marker_text is marker_tail and marker_tail.lstrip().startswith("--"):
        return None
    normalized = re.sub(r"\s+", " ", marker_text.strip())
    return normalized or None


def _requirement_extras_token(
    text: str, *, strip_backslash: bool = False
) -> str | None:
    """Order-insensitive PEP 508 extras marker token for a requirement line."""
    if not isinstance(text, str):
        return None
    candidate = text.strip()
    if strip_backslash:
        candidate = candidate.rstrip("\\").strip()
    candidate = _strip_requirement_comment(candidate)
    match = _REQ_EXTRAS_HEAD_RE.match(candidate)
    if match is None:
        return None
    parts = [part.strip() for part in match.group(1).split(",")]
    if not parts or any(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-]*", part) is None
        for part in parts
    ):
        return None
    extras = sorted({_python_dist_name(part) for part in parts})
    if not extras:
        return None
    return "extras:" + ",".join(extras)


def _join_requirement_continuations(lines):
    """Join trailing-backslash continuation lines like pip's join_lines."""
    joined = []
    pending = None
    for line in lines:
        if not isinstance(line, str):
            if pending is not None:
                joined.append(pending)
                pending = None
            joined.append(line)
            continue
        is_comment = re.match(r"^\s*#", line) is not None
        if line.endswith("\\") and not is_comment:
            if pending is None:
                pending = ""
            pending += line.strip("\\")
            continue
        if is_comment:
            line = " " + line
        if pending is not None:
            pending += line
            joined.append(pending)
            pending = None
        else:
            joined.append(line)
    if pending is not None:
        joined.append(pending)
    return joined


_REQUIREMENT_TRAILING_OPTION_RE = re.compile(
    r"(?<!\S)--(?:hash|global-option|install-option)(?=\s|=|$)"
)


def _split_requirement_trailing_options(text: str):
    """(requirement_text, ok) after validating trailing per-requirement options."""
    match = _REQUIREMENT_TRAILING_OPTION_RE.search(text)
    if match is None:
        return text, True
    head = text[: match.start()].rstrip()
    if not head:
        return text, True
    if not _requirement_option_tokens_ok(text[match.start() :]):
        return text, False
    return head, True


def _strip_requirement_parens(spec: str) -> str:
    text = spec.strip()
    if len(text) < 2 or text[0] != "(" or text[-1] != ")":
        return text
    depth = 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0 or (depth == 0 and index != len(text) - 1):
                return text
    if depth != 0:
        return text
    return text[1:-1].strip()


def _valid_requirement_spec(spec: str) -> bool:
    if any(char in "()" for char in spec):
        return False
    if not _REQ_OP_RE.match(spec):
        return False
    clauses = [part.strip() for part in spec.split(",")]
    if clauses and clauses[-1] == "":
        clauses.pop()
    if not clauses:
        return False
    for clause in clauses:
        match = _REQ_OP_RE.match(clause)
        if match is None:
            return False
        rest = clause[match.end() :].strip()
        if not rest or any(char.isspace() for char in rest):
            return False
    return True


def _requirement_spec_version(raw_spec: str):
    """(ok, version) for a PEP 508 version spec after one balanced paren strip."""
    text = raw_spec.strip()
    if not text:
        return True, None
    stripped = _strip_requirement_parens(text)
    if not stripped or not _valid_requirement_spec(stripped):
        return False, None
    return _version_from_spec(stripped, pep440=True)


def _is_direct_url_payload(payload: str) -> bool:
    """True for a direct-reference URL payload accepted by pip/PEP 508 forms."""
    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*):", payload)
    if scheme_match:
        scheme = scheme_match.group(1).lower()
        if scheme not in _REQ_DIRECT_URL_SCHEMES:
            return False
        return bool(payload[scheme_match.end() :])
    return "/" in payload or payload.startswith(".")


def _python_dist_name(name: str) -> str:
    """PEP 503 distribution identity: lowercase, runs of . _ - collapsed to -."""
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _cargo_dep_name(name: str) -> str:
    """Cargo crate identity: lowercase with underscores normalized to hyphens."""
    return name.strip().lower().replace("_", "-")


def _validated_requirement_name(raw: str) -> str | None:
    name = raw.strip()
    if not name or name in (".", ".."):
        return None
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) is None:
        return None
    return _python_dist_name(name)


def _strip_requirement_archive_version(stem: str) -> str:
    """Strip a trailing -<version> suffix from an sdist/zip archive stem."""
    for index in range(len(stem) - 1, 0, -1):
        if stem[index] != "-":
            continue
        suffix = stem[index + 1 :]
        if suffix and suffix[0].isdigit() and _validated_requirement_name(stem[:index]):
            return stem[:index]
    return stem


def _derive_requirement_name(target: str) -> str | None:
    """Derive a distribution name from a #egg= fragment or URL/wheel basename."""
    text = target.strip()
    if len(text) >= 2 and text[0] in ("'", '"') and text[-1] == text[0]:
        text = text[1:-1].strip()
    if not text:
        return None
    if "#egg=" in text:
        egg = unquote(text.split("#egg=", 1)[1].split("&", 1)[0])
        egg = re.sub(r"\[[^\]]*\]", "", egg)
        egg = egg.split("==", 1)[0].strip()
        return _validated_requirement_name(egg)
    try:
        parsed = urlsplit(text)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc:
        path = parsed.path
    else:
        path = text.split("#", 1)[0].split("?", 1)[0]
    path = unquote(path).rstrip("/")
    base = path.rsplit("/", 1)[-1] if path else ""
    if not base:
        return None
    lower = base.lower()
    if lower.endswith(".whl"):
        raw = base[:-4].split("-", 1)[0]
    else:
        raw = base
        for suffix in (".tar.gz", ".tgz", ".zip"):
            if lower.endswith(suffix):
                raw = _strip_requirement_archive_version(base[: -len(suffix)])
                break
    return _validated_requirement_name(raw)


def _take_requirement_include_target(rest: str) -> str:
    rest = rest.strip()
    if not rest:
        return ""
    if rest[0] in ("'", '"'):
        quote = rest[0]
        end = rest.find(quote, 1)
        return rest[1:end].strip() if end != -1 else rest[1:].strip()
    return rest.split()[0].strip()


def _parse_requirement_include_line(text: str) -> str | None:
    """Return the include target for -r/-c/--requirement/--constraint, else None."""
    for option in ("--requirement", "--constraint"):
        if text == option:
            return ""
        if text.startswith(option + "="):
            return _take_requirement_include_target(text[len(option) + 1 :])
        if text.startswith(option + " ") or text.startswith(option + "\t"):
            return _take_requirement_include_target(text[len(option) :])
    for option in ("-r", "-c"):
        if text == option:
            return ""
        if text.startswith(option):
            rest = text[len(option) :]
            if rest.startswith("="):
                rest = rest[1:]
            return _take_requirement_include_target(rest)
    return None


_REQUIREMENT_OPTION_ALIASES = {
    "-i": "--index-url",
    "--index-url": "--index-url",
    "--extra-index-url": "--extra-index-url",
    "-f": "--find-links",
    "--find-links": "--find-links",
    "--trusted-host": "--trusted-host",
}
_REQUIREMENT_VALUE_OPTIONS = frozenset(
    {
        "--index-url",
        "--extra-index-url",
        "--find-links",
        "--trusted-host",
    }
)


def _parse_requirements_option_line(text: str):
    """(is_option, ok, canonical_token) for one requirements option line."""
    stripped = _strip_requirement_comment(text.strip()).strip()
    if not stripped:
        return False, True, None
    stripped = stripped.rstrip("\\").strip()
    if not stripped.startswith("-"):
        return False, True, None
    if stripped in ("-", "-e", "--editable"):
        return False, True, None
    if _parse_requirement_include_line(stripped) is not None:
        return False, True, None
    if _parse_editable_requirement(stripped) is not None:
        return False, True, None
    if re.match(r"^-{1,2}[A-Za-z]", stripped) is None:
        return False, True, None
    if stripped.startswith("--"):
        body = stripped[2:]
        if "=" in body:
            option_part, value = body.split("=", 1)
            value = value.strip()
            has_value = True
        else:
            parts = body.split(None, 1)
            option_part = parts[0]
            value = parts[1].strip() if len(parts) > 1 else None
            has_value = len(parts) > 1
        option_part = option_part.strip().lower()
        if not option_part:
            return True, False, None
        option = "--" + option_part
        if option in _REQUIREMENT_OPTION_ALIASES:
            option = _REQUIREMENT_OPTION_ALIASES[option]
    else:
        short = stripped[:2].lower()
        rest = stripped[2:]
        if short in ("-i", "-f"):
            option = _REQUIREMENT_OPTION_ALIASES[short]
            if rest.startswith("="):
                value = rest[1:].strip()
                has_value = True
            elif rest:
                value = rest.strip()
                has_value = True
            else:
                value = None
                has_value = False
        else:
            parts = stripped.split(None, 1)
            option = parts[0].lower()
            value = parts[1].strip() if len(parts) > 1 else None
            has_value = len(parts) > 1
    if has_value:
        if not value:
            return True, False, None
        canonical_value = _canonical_lock_source(value) or value
    else:
        canonical_value = None
    if option in _REQUIREMENT_VALUE_OPTIONS and canonical_value is None:
        return True, False, None
    token = option if canonical_value is None else f"{option}={canonical_value}"
    return True, True, token


def _parse_go_sum_line(stripped: str):
    """(pairs, h1_hashes, ok) for one go.sum line."""
    if not stripped or stripped.startswith("#") or stripped.startswith("//"):
        return [], [], True
    tokens = stripped.split()
    if len(tokens) >= 3 and tokens[1].startswith("v"):
        name = tokens[0]
        version = tokens[1]
        if version.endswith("/go.mod"):
            version = version[: -len("/go.mod")]
        if not _version_digit_runs_within_limit(version):
            return [], [], False
        hashes = tokens[2:]
        if hashes and (
            all(tok.startswith("h1:") for tok in hashes)
            or (
                hashes[0] == "go.mod"
                and all(tok.startswith("h1:") for tok in hashes[1:])
            )
        ):
            return (
                [(_go_module_identity(name), version.lstrip("vV"))],
                [tok for tok in hashes if tok.startswith("h1:")],
                True,
            )
    return [], [], False


def _parse_manifest_line(line: str, kind: str):
    """(pairs, ok) for one go.mod/go.sum/requirements line.

    ok=False is the fail-closed case: the line is neither an unambiguous
    structural token nor a dependency declaration this parser understood.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or stripped.startswith("//"):
        return [], True
    if kind == "go_sum":
        pairs, _hashes, ok = _parse_go_sum_line(stripped)
        return pairs, ok
    if kind == "go_mod":
        if _GO_BLOCK_OPEN_RE.match(stripped) or _GO_BLOCK_CLOSE_RE.match(stripped):
            return [], True
        if re.match(r"^(?:module|go|toolchain|godebug|tool)\s+\S+", stripped):
            return [], True
        replace_match = re.match(r"^replace\s+(.*)$", stripped)
        if replace_match:
            _, ok = _parse_go_replace_pairs(replace_match.group(1))
            return [], ok
        retract_match = re.match(r"^retract\s+(.*)$", stripped)
        if retract_match:
            return [], _go_retract_entry_ok(retract_match.group(1))
        if "=>" in stripped:
            _, ok = _parse_go_replace_pairs(stripped)
            return [], ok
        if stripped.startswith("[") and stripped.endswith("]"):
            return [], _go_retract_entry_ok(stripped)
        if _GO_RETRACT_VERSION_RE.match(stripped):
            return [], True
        if re.match(r"^exclude\s+", stripped):
            return [], _GO_EXCLUDE_RE.match(stripped) is not None
        match = _GO_REQUIRE_RE.match(stripped)
        if match:
            if not _version_digit_runs_within_limit(match.group(2)):
                return [], False
            return [
                (_go_module_identity(match.group(1)), match.group(2).lstrip("vV"))
            ], True
        match = re.match(r"^(\S+)\s+(v\d\S*?)(?:\s+//.*)?$", stripped)
        if match:
            if not _version_digit_runs_within_limit(match.group(2)):
                return [], False
            return [
                (_go_module_identity(match.group(1)), match.group(2).lstrip("vV"))
            ], True
        return [], False
    if kind != "requirements":
        return [], False
    text = stripped.rstrip("\\").strip()
    text = _strip_requirement_comment(text)
    if not text:
        return [], True
    include_target = _parse_requirement_include_line(text)
    if include_target is not None:
        return [], False
    if ";" in text:
        requirement_text, marker_tail = text.split(";", 1)
        if not _requirement_marker_tail_ok(marker_tail):
            return [], False
        text = requirement_text.strip()
    if not text:
        return [], True
    editable = _parse_editable_requirement(text)
    if editable is not None:
        return editable
    if text in ("-e", "--editable"):
        return [], False
    if text.startswith("-"):
        return [], False
    text, inline_options_ok = _split_requirement_trailing_options(text)
    if not inline_options_ok:
        return [], False
    match = _REQ_URL_RE.match(text)
    if match:
        name = _python_dist_name(match.group(1))
        if _is_direct_url_payload(match.group("payload")):
            return [(name, None)], True
        return [], False
    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*):", text)
    if scheme_match and (
        scheme_match.group(1).lower() in _REQ_DIRECT_URL_SCHEMES
        or scheme_match.group(1).lower() in ("git", "hg", "svn", "bzr")
    ):
        name = _derive_requirement_name(text)
        if name is None:
            return [], False
        return [(name, None)], True
    match = _REQ_SPEC_RE.match(text)
    if match:
        name = _python_dist_name(match.group(1))
        ok, version = _requirement_spec_version(match.group(2))
        if not ok:
            return [], False
        return [(name, version)], True
    return [], False


# Comment-only prefixes for the test languages TEST_PATH_GLOBS recognizes:
# Python '#', plus '//', '/*' and '*/' block-comment lines for JS/TS, Go,
# Java, Ruby, C# and PHP. A leading '*' line counts as a comment continuation
# only when it is '*' alone or '*' followed by whitespace (or a '*/' closer);
# pointer dereferences such as '*ptr = value;' stay effective. Rust attribute
# lines (#[...] / #![...]) start with '#' but are code, not comments.
_COMMENT_ONLY_PREFIXES = ("#", "//", "/*", "*/")


def _is_rust_attribute_line(stripped: str) -> bool:
    """True for a Rust attribute line (#[...] or #![...]), which is code."""
    return stripped.startswith("#[") or stripped.startswith("#![")


def _leading_star_comment_only(stripped: str) -> bool:
    """True when a leading-* line is a block-comment continuation."""
    return stripped == "*" or (
        stripped.startswith("*") and stripped[1:2].isspace()
    )


def _block_comment_remainder(stripped: str) -> str:
    """Return code left after leading `/* ... */` or `*/` segments.

    An unclosed `/*` leaves no code (comment-only). Leading `*/` closers and
    block-comment segments are stripped repeatedly so a line with no
    remaining code is non-effective.
    """
    length = len(stripped)
    index = 0
    saw_close_prefix = False
    while index < length:
        if stripped.startswith("/*", index):
            close = stripped.find("*/", index + 2)
            if close == -1:
                return ""
            index = close + 2
            while index < length and stripped[index].isspace():
                index += 1
            continue
        if stripped.startswith("*/", index):
            index += 2
            while index < length and stripped[index].isspace():
                index += 1
            saw_close_prefix = True
            continue
        break
    remainder = stripped[index:]
    return remainder.rstrip() if saw_close_prefix else remainder


def _is_effective_line(line: str) -> bool:
    """Count a diff line toward the fewer_tests guard unless it is non-effective.

    Blank, comment-only (`#`, `//`, `/*`, `*/`, or a `*` block-comment
    continuation: `*` alone or followed by whitespace) and import-only lines
    are non-effective; Rust attribute lines (`#[...]` / `#![...]`) are code
    and stay effective. A `/*` or `*/` leading comment is comment-only only
    when no code remains after it.
    """
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith(("/*", "*/")):
        remainder = _block_comment_remainder(stripped)
        if not remainder:
            return False
        if _is_rust_attribute_line(remainder):
            return True
        if remainder.startswith(("#", "//")):
            return False
        if _leading_star_comment_only(remainder):
            return False
        if _IMPORT_LINE_RE.match(remainder):
            return False
        return True
    if _is_rust_attribute_line(stripped):
        return True
    if stripped.startswith(_COMMENT_ONLY_PREFIXES):
        return False
    if _leading_star_comment_only(stripped):
        return False
    if _IMPORT_LINE_RE.match(stripped):
        return False
    return True


def _manifest_pairs_for_lines(lines, kind: str):
    if kind not in _LINE_MANIFEST_KINDS:
        return {}, True
    lines = list(lines)
    if lines and isinstance(lines[0], str):
        lines[0] = _strip_manifest_bom(lines[0])
    if kind == "requirements":
        lines = _join_requirement_continuations(lines)
    pairs: dict[str, list[str | None]] = (
        _DependencyPairs()
        if kind in ("requirements", "go_sum", "go_mod")
        else {}
    )
    unparseable = any(
        isinstance(line, str) and "\ufeff" in line for line in lines
    )
    go_block = None
    requirement_options = []
    for line in lines:
        if kind == "requirements":
            is_option, option_ok, option_token = (
                _parse_requirements_option_line(line)
            )
            if is_option:
                if not option_ok:
                    unparseable = True
                else:
                    requirement_options.append(option_token)
                continue
        if kind == "go_mod":
            stripped = line.strip()
            if go_block is not None:
                if _GO_BLOCK_CLOSE_RE.match(stripped):
                    go_block = None
                    continue
                if not stripped or stripped.startswith("//"):
                    continue
                if go_block == "replace":
                    parsed, ok = _parse_go_replace_pairs(stripped)
                    if not ok:
                        unparseable = True
                        continue
                    _record_go_replace(pairs, parsed)
                    continue
                if go_block == "retract":
                    if not _go_retract_entry_ok(stripped):
                        unparseable = True
                    continue
                if go_block in ("godebug", "tool"):
                    continue
                if go_block == "exclude":
                    if not _GO_EXCLUDE_ENTRY_RE.match(stripped):
                        unparseable = True
                    continue
            match = _GO_BLOCK_OPEN_RE.match(stripped)
            if match:
                go_block = match.group(1)
                continue
            replace_body = None
            if not stripped.startswith("//"):
                replace_match = re.match(r"^replace\s+(.*)$", stripped)
                if replace_match:
                    replace_body = replace_match.group(1)
                elif "=>" in stripped:
                    replace_body = stripped
            if replace_body is not None:
                parsed, ok = _parse_go_replace_pairs(replace_body)
                if not ok:
                    unparseable = True
                    continue
                _record_go_replace(pairs, parsed)
                continue
        if kind == "go_sum":
            parsed, hashes, ok = _parse_go_sum_line(line.strip())
        else:
            parsed, ok = _parse_manifest_line(line, kind)
            hashes = []
        if not ok:
            unparseable = True
            continue
        source = (
            _requirement_item_source(line)
            if kind == "requirements"
            else None
        )
        editable_path = (
            _editable_path_provenance(line)
            if kind == "requirements"
            else None
        )
        marker = (
            _requirement_marker_tail(line, strip_backslash=True)
            if kind == "requirements"
            else None
        )
        extras_marker = (
            _requirement_extras_token(line, strip_backslash=True)
            if kind == "requirements"
            else None
        )
        for name, version in parsed:
            pairs.setdefault(name, []).append(version)
            if source:
                pairs.record_source(name, version, source)
            if editable_path:
                pairs.editable_provenance.setdefault(name, set()).add(
                    editable_path
                )
            if marker:
                pairs.record_marker(name, marker)
            if extras_marker:
                pairs.record_marker(name, extras_marker)
            for digest in hashes:
                pairs.record_hash(name, version, digest)
    if kind == "go_mod":
        if go_block is not None:
            unparseable = True
        elif not pairs and not any(
            line.strip() and not line.strip().startswith("//")
            for line in lines
        ):
            unparseable = True
    if kind == "go_sum":
        if not pairs and not any(
            line.strip()
            and not line.strip().startswith("#")
            and not line.strip().startswith("//")
            for line in lines
        ):
            unparseable = True
    if kind == "requirements":
        if requirement_options:
            pairs.source_tables["requirements.options"] = json.dumps(
                sorted(requirement_options), separators=(",", ":")
            )
        if not pairs and not requirement_options:
            if not any(
                line.strip() and not line.strip().startswith("#")
                for line in lines
            ):
                unparseable = True
    return pairs, unparseable


_MAX_MANIFEST_BLOB_BYTES = 2 * 1024 * 1024


def _strip_manifest_bom(text: str) -> str:
    """Drop one leading UTF-8 BOM so a BOM-prefixed manifest parses as plain UTF-8."""
    return text[1:] if text.startswith("\ufeff") else text


_NPM_DEP_SECTIONS = (
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
)
_NPM_DEP_LIST_SECTIONS = ("bundledDependencies", "bundleDependencies")
_CARGO_DEP_TABLES = ("dependencies", "dev-dependencies", "build-dependencies")
_TOOL_DEP_KEYS = (
    "dependencies",
    "dev-dependencies",
    "optional-dependencies",
    "dependency-groups",
    "extra-dependencies",
)
_PNPM_TOP_KEYS = frozenset(
    {
        "lockfileversion",
        "settings",
        "dependencies",
        "devdependencies",
        "optionaldependencies",
        "specifiers",
        "importers",
        "packages",
        "snapshots",
        "time",
        "catalogs",
        "overrides",
        "patcheddependencies",
        "pnpmfilechecksum",
        "packageextensionschecksum",
        "untrackedpnpmfilereadpackagehook",
        "ignoredoptionaldependencies",
    }
)
_PNPM_FLOW_MAP_FORBIDDEN_KEYS = frozenset(
    {
        "importers",
        "packages",
        "snapshots",
        "settings",
        "dependencies",
        "devdependencies",
        "optionaldependencies",
        "specifiers",
        "overrides",
        "time",
        "catalogs",
        "patcheddependencies",
    }
)
_PNPM_SIMPLE_MAP_SECTIONS = frozenset(
    {"settings", "specifiers", "overrides", "time"}
)
_PNPM_SCALAR_SECTIONS = frozenset(
    {
        "lockfileversion",
        "pnpmfilechecksum",
        "packageextensionschecksum",
        "untrackedpnpmfilereadpackagehook",
    }
)
_PNPM_PACKAGE_META_BLOCK_FIELDS = frozenset(
    {"dependenciesmeta", "peerdependenciesmeta"}
)
_PNPM_IMPORTER_META_SECTIONS = frozenset(
    {
        "dependenciesmeta",
        "peerdependenciesmeta",
        "devdependenciesmeta",
        "optionaldependenciesmeta",
    }
)
_PNPM_IMPORTER_DEP_SECTIONS = (
    "dependencies",
    "devdependencies",
    "optionaldependencies",
)
_PNPM_TOP_DEP_SECTIONS = _PNPM_IMPORTER_DEP_SECTIONS
_PNPM_FLAT_TOP_SECTIONS = frozenset({*_PNPM_TOP_DEP_SECTIONS, "specifiers"})
_PNPM_IMPORTER_OTHER_SECTIONS = (
    "dependenciesmeta",
    "peerdependenciesmeta",
    "devdependenciesmeta",
    "optionaldependenciesmeta",
    "specifiers",
)
_PNPM_PACKAGE_FIELDS = frozenset(
    {
        "resolution",
        "engines",
        "specifier",
        "dependencies",
        "devdependencies",
        "optionaldependencies",
        "peerdependencies",
        "dependenciesmeta",
        "peerdependenciesmeta",
        "os",
        "cpu",
        "libc",
        "bundleddependencies",
        "deprecated",
        "prepare",
        "dev",
        "optional",
        "hasbin",
        "requiresbuild",
        "patched",
        "version",
        "integrity",
        "tarball",
        "files",
        "id",
        "name",
        "transitivepeerdependencies",
    }
)
_PNPM_PACKAGE_DEP_FIELDS = frozenset(
    {
        "dependencies",
        "devdependencies",
        "optionaldependencies",
        "peerdependencies",
    }
)
_PNPM_PACKAGE_LIST_FIELDS = frozenset(
    {
        "os",
        "cpu",
        "libc",
        "bundleddependencies",
        "transitivepeerdependencies",
        "files",
    }
)
_PNPM_BARE_NAME_RE = re.compile(
    r"^(?:@[A-Za-z0-9._~+\-]+/)?[A-Za-z0-9][A-Za-z0-9._~+\-]*\Z"
)


def _split_unbounded(version: str):
    if version.endswith(_UNBOUNDED_MARKER):
        return version[: -len(_UNBOUNDED_MARKER)], True
    return version, False


def _version_major_changes(old_version: str, new_version: str) -> bool:
    old_base, old_unbounded = _split_unbounded(old_version)
    new_base, new_unbounded = _split_unbounded(new_version)
    if new_unbounded and not old_unbounded:
        return True
    old_key = _version_epoch_major(old_base)
    new_key = _version_epoch_major(new_base)
    return old_key is not None and new_key is not None and new_key != old_key


def _versions_have_major_change(old_versions, new_versions) -> bool:
    if old_versions and not new_versions:
        return True
    if not old_versions or not new_versions:
        return False
    old_remaining = list(old_versions)
    new_remaining = []
    for version in new_versions:
        if version in old_remaining:
            old_remaining.remove(version)
        else:
            new_remaining.append(version)
    if not new_remaining:
        return False
    old_sorted = sorted(old_remaining, key=_version_key)
    new_sorted = sorted(new_remaining, key=_version_key)
    if old_sorted:
        for index, new_version in enumerate(new_sorted):
            old_version = old_sorted[min(index, len(old_sorted) - 1)]
            if _version_major_changes(old_version, new_version):
                return True
        return False
    old_reference = max(old_versions, key=_version_key)
    return any(
        _version_major_changes(old_reference, new_version)
        for new_version in new_sorted
    )


def _go_module_identity(name: str) -> str:
    lowered = name.strip().lower()
    match = re.match(r"^(.+)/v(\d+)$", lowered)
    if match and _version_digit_runs_within_limit(match.group(2)):
        if int(match.group(2)) >= 2:
            return match.group(1)
    return lowered


def _npm_lock_package_name(path: str) -> str:
    text = path.strip().strip("/")
    if not text:
        return ""
    marker = "node_modules/"
    index = text.rfind(marker)
    if index != -1:
        text = text[index + len(marker) :]
    segments = [segment for segment in text.strip("/").split("/") if segment]
    if not segments:
        return ""
    if segments[0].startswith("@") and len(segments) >= 2:
        return "/".join(segments[:2]).lower()
    return segments[-1].lower()


class _DependencyPairs(dict):
    """Dependency pair map with per-version provenance and pnpm edge records.

    dict equality ignores `provenance` and `edges`, so existing callers
    comparing a parsed pair map to a plain dict are unaffected; provenance and
    edges are compared separately.
    """

    def __init__(self, values=None):
        super().__init__(values or {})
        self.provenance: dict[str, dict[object, list[str]]] = {}
        self.hashes: dict[str, dict[object, list[str]]] = {}
        self.edges: dict[str, dict[str, str]] = {}
        self.declared_targets: dict[str, set[str]] = {}
        self.override_refs: dict[str, set[str]] = {}
        self.override_links: dict[str, set[tuple]] = {}
        self.source_tables: dict[str, str] = {}
        self.editable_provenance: dict[str, set[str]] = {}
        self.markers: dict[str, set[str]] = {}
        self.specifier_versions: dict[str, list[object]] = {}
        self.meta_values: dict[tuple, set[str]] = {}
        self.npm_legacy_sources: dict[str, list[str]] | None = None
        self.uv_artifact_provenance = False
        self.pnpm_header_cache: dict[str, tuple] = {}
        self.package_edges: dict[tuple[str, str], dict[str, set[str]]] = {}
        self.version_names: dict[str, set[str]] = {}

    def record_source(self, name: str, version, source: str | None) -> None:
        if not source:
            return
        per_name = self.provenance.setdefault(name, {})
        bucket = per_name.setdefault(version, [])
        if source not in bucket:
            bucket.append(source)

    def record_marker(self, name: str, marker: str | None) -> None:
        if not marker:
            return
        self.markers.setdefault(name, set()).add(marker)

    def record_meta(
        self,
        scope: str,
        owner: str,
        section: str,
        entry: str,
        field: str,
        value: str,
        *,
        version: str | None = None,
        descriptor: str = "",
    ) -> None:
        if scope in ("package", "snapshot"):
            key = (scope, owner, version, descriptor, section, entry, field)
        else:
            key = (scope, owner, section, entry, field)
        self.meta_values.setdefault(key, set()).add(value)

    def record_specifier(self, name: str, version) -> None:
        self.specifier_versions.setdefault(name, []).append(version)

    def record_hash(self, name: str, version, digest: str | None) -> None:
        if not isinstance(digest, str) or not digest:
            return
        per_name = self.hashes.setdefault(name, {})
        bucket = per_name.setdefault(version, [])
        if digest not in bucket:
            bucket.append(digest)

    def copy_sources(self, other) -> None:
        for name, versions in getattr(other, "provenance", {}).items():
            for version, values in versions.items():
                for source in values:
                    self.record_source(name, version, source)
        for name, versions in getattr(other, "hashes", {}).items():
            for version, values in versions.items():
                for digest in values:
                    self.record_hash(name, version, digest)

    def record_edge(self, snapshot_key: str | None, dependency: str, version: str) -> None:
        if not snapshot_key or not dependency or not version:
            return
        self.edges.setdefault(snapshot_key, {})[dependency] = version

    def record_package_edge(
        self, package: str, version: str, dependency: str, constraint: str
    ) -> None:
        if not package or not version or not dependency:
            return
        edge_map = self.package_edges.setdefault((package, version), {})
        edge_map.setdefault(dependency, set()).add(constraint)

    def record_package(self, package: str, version: str) -> None:
        if package and version:
            self.package_edges.setdefault((package, version), {})

    def record_version_name(self, version: str, name: str) -> None:
        if version and name:
            self.version_names.setdefault(version, set()).add(name)


def _canonical_lock_source_text(text: str) -> str:
    """Canonical text for a source string; URL scheme and host case-folded."""
    value = text.strip()
    lowered = value.lower()
    if lowered.startswith("workspace:"):
        rest = lowered[len("workspace:") :].strip()
        if rest in ("*", "^", "~"):
            return "workspace:*"
    scheme_sep = value.find("://")
    if scheme_sep <= 0:
        return value
    scheme = value[:scheme_sep].lower()
    rest = value[scheme_sep + 3 :]
    authority_end = len(rest)
    for separator in ("/", "?", "#"):
        index = rest.find(separator)
        if index != -1:
            authority_end = min(authority_end, index)
    authority = rest[:authority_end]
    tail = rest[authority_end:]
    userinfo = ""
    hostport = authority
    if "@" in authority:
        userinfo, hostport = authority.rsplit("@", 1)
        userinfo += "@"
    return f"{scheme}://{userinfo}{hostport.lower()}{tail}"


def _canonical_lock_source(source) -> str | None:
    """Canonical provenance identity for a lockfile source field."""
    if isinstance(source, dict):
        normalized = {}
        for key, value in source.items():
            if isinstance(value, str):
                normalized[str(key)] = _canonical_lock_source_text(value)
            elif isinstance(value, list):
                normalized[str(key)] = [
                    _canonical_lock_source_text(item)
                    if isinstance(item, str)
                    else item
                    for item in value
                ]
            else:
                normalized[str(key)] = value
        return json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    if isinstance(source, str):
        value = _canonical_lock_source_text(source)
        return value or None
    return None


def _file_source_parts(source):
    """(is_absolute, normalized_path) for a file: URL, else None."""
    if not isinstance(source, str):
        return None
    text = source.strip()
    if text[:5].lower() != "file:":
        return None
    path = text[5:].strip()
    if not path:
        return None
    normalized = posixpath.normpath(path)
    if normalized in ("", "."):
        return None
    return (normalized.startswith("/"), normalized.lstrip("/"))


def _lock_source_matches(left: str, right: str) -> bool:
    if left == right:
        return True
    left_file = _file_source_parts(left)
    right_file = _file_source_parts(right)
    if left_file is None or right_file is None:
        return False
    left_abs, left_path = left_file
    right_abs, right_path = right_file
    return left_abs == right_abs and left_path == right_path


def _npm_lock_source_matches(left: str, right: str) -> bool:
    """Tail-tolerant match for the npm lock v2/v3 legacy regeneration path."""
    if _lock_source_matches(left, right):
        return True
    left_file = _file_source_parts(left)
    right_file = _file_source_parts(right)
    if left_file is None or right_file is None:
        return False
    left_abs, left_path = left_file
    right_abs, right_path = right_file
    if left_abs == right_abs:
        return False
    abs_path = left_path if left_abs else right_path
    rel_path = right_path if left_abs else left_path
    rel_tail = rel_path
    while rel_tail.startswith("./"):
        rel_tail = rel_tail[2:]
    while rel_tail.startswith("../"):
        rel_tail = rel_tail[3:]
    rel_tail = rel_tail.strip("/")
    if not rel_tail:
        return False
    return abs_path == rel_tail or abs_path.endswith("/" + rel_tail)


def _source_sets_match(left, right) -> bool:
    left_set = set(left or ())
    right_set = set(right or ())
    if left_set == right_set:
        return True
    if not left_set or not right_set:
        return False
    return all(
        any(_lock_source_matches(item, other) for other in right_set)
        for item in left_set
    ) and all(
        any(_lock_source_matches(item, other) for other in left_set)
        for item in right_set
    )


def _provenance_maps_match(old_map, new_map) -> bool:
    for key in set(old_map) | set(new_map):
        left = old_map.get(key, ())
        right = new_map.get(key, ())
        # Versionless specs compare provenance too: a source on only one
        # side is a switch, while two source-free local specs match as
        # empty sets.
        if not _source_sets_match(left, right):
            return False
    return True


_SOURCE_VERSION_MARKER = "<version>"


def _normalize_source_version_tokens(source: str, versions) -> str:
    text = source
    tokens = sorted(
        {
            str(value)
            for value in versions
            if isinstance(value, str)
            and value
            and _UNBOUNDED_MARKER not in value
        },
        key=len,
        reverse=True,
    )
    for token in tokens:
        text = re.sub(
            rf"(?<![0-9.])(?:[vV])?{re.escape(token)}(?![0-9])",
            _SOURCE_VERSION_MARKER,
            text,
        )
    return text


def _normalize_bump_source(source: str, versions) -> str:
    return _normalize_source_version_tokens(
        _strip_bump_content_hash(source, versions), versions
    )


def _normalized_sources_for_version(source_map, version) -> set[str]:
    tokens = {version} if isinstance(version, str) and version else set()
    return {
        _normalize_bump_source(source, tokens)
        for source in source_map.get(version, ())
    }


def _normalized_flat_sources(source_map) -> set[str]:
    normalized = set()
    for owner, values in source_map.items():
        tokens = {owner} if isinstance(owner, str) and owner else set()
        for source in values:
            normalized.add(_normalize_bump_source(source, tokens))
    return normalized


def _lock_artifact_scheme_host(source: str):
    if not isinstance(source, str) or not source.startswith("artifact:"):
        return None
    try:
        parsed = urlsplit(source[len("artifact:") :])
    except ValueError:
        return None
    scheme = (parsed.scheme or "").lower()
    netloc = (parsed.netloc or "").lower()
    if not scheme or not netloc:
        return None
    return scheme, netloc


def _lock_artifact_distribution_prefix(source: str):
    """Distribution-name prefix of an artifact basename, ignoring platform tags."""
    if not isinstance(source, str) or not source.startswith("artifact:"):
        return None
    try:
        parsed = urlsplit(source[len("artifact:") :])
    except ValueError:
        return None
    basename = (parsed.path or "").rsplit("/", 1)[-1]
    if not basename:
        return None
    if _SOURCE_VERSION_MARKER in basename:
        prefix = basename.split(_SOURCE_VERSION_MARKER, 1)[0]
    else:
        parts = basename.split("-")
        cut = None
        for index in range(1, len(parts)):
            if re.match(r"^\d+(?:\.\d+)+", parts[index]):
                cut = index
        if cut is None:
            return None
        prefix = "-".join(parts[:cut])
    prefix = prefix.rstrip("-_")
    if not prefix:
        return None
    return re.sub(r"[-_.]+", "_", prefix.lower())


def _version_bump_artifacts_allowed(extras, existing_artifacts) -> bool:
    if not extras or not existing_artifacts:
        return False
    hosts = {
        _lock_artifact_scheme_host(source)
        for source in existing_artifacts
    } - {None}
    distributions = {
        _lock_artifact_distribution_prefix(source)
        for source in existing_artifacts
    } - {None}
    if not hosts or not distributions:
        return False
    for extra in extras:
        if _lock_artifact_scheme_host(extra) not in hosts:
            return False
        if _lock_artifact_distribution_prefix(extra) not in distributions:
            return False
    return True


_BUMP_TARBALL_SUFFIXES = (".tgz", ".tar.gz", ".zip")


def _bump_tarball_basename_matches(basename: str, versions) -> bool:
    """True only when the tarball filename version ties to a lock version token."""
    lowered = basename.lower()
    for suffix in _BUMP_TARBALL_SUFFIXES:
        if lowered.endswith(suffix):
            stem = basename[: len(basename) - len(suffix)]
            break
    else:
        return False
    dash = stem.rfind("-")
    if dash <= 0:
        return False
    segment = stem[dash + 1 :]
    if not segment or segment == _SOURCE_VERSION_MARKER:
        return False
    return (
        _normalize_source_version_tokens(segment, versions)
        == _SOURCE_VERSION_MARKER
    )


def _strip_bump_content_hash(source: str, versions=()) -> str:
    """Ignore version-scoped content hashes tied to lock version tokens."""
    if not isinstance(source, str):
        return source
    if source.startswith("{") and source.endswith("}"):
        try:
            data = json.loads(source)
        except (ValueError, TypeError):
            return source
        if isinstance(data, dict) and any(
            str(key).lower() == "integrity" for key in data
        ):
            remaining = {
                key: value
                for key, value in data.items()
                if str(key).lower() != "integrity"
            }
            return _canonical_lock_source(remaining) or "{}"
        return source
    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://", source)
    if scheme_match is not None and scheme_match.group(1).lower() in (
        "http",
        "https",
    ):
        hash_index = source.find("#")
        if hash_index != -1:
            url_path = source[:hash_index].split("?", 1)[0]
            basename = url_path.rsplit("/", 1)[-1]
            if _bump_tarball_basename_matches(basename, versions):
                return source[:hash_index]
    return source


def _version_bump_sources_match(
    old_sources, new_sources, *, allow_artifact_membership: bool = True
) -> bool:
    """Version-changed provenance: allow artifact membership on existing hosts."""
    old_sources = set(old_sources or ())
    new_sources = set(new_sources or ())
    if _source_sets_match(old_sources, new_sources):
        return True
    if not allow_artifact_membership:
        return False
    old_set = set(old_sources or ())
    new_set = set(new_sources or ())
    if not old_set or not new_set:
        return False
    old_artifacts = {
        source for source in old_set if source.startswith("artifact:")
    }
    new_artifacts = {
        source for source in new_set if source.startswith("artifact:")
    }
    old_other = old_set - old_artifacts
    new_other = new_set - new_artifacts
    if not _source_sets_match(old_other, new_other):
        return False
    if old_artifacts <= new_artifacts:
        extras = new_artifacts - old_artifacts
        return _version_bump_artifacts_allowed(extras, old_artifacts)
    if new_artifacts <= old_artifacts:
        extras = old_artifacts - new_artifacts
        return _version_bump_artifacts_allowed(extras, new_artifacts)
    return False


def _catalog_nested_entry_identity(entry):
    if not isinstance(entry, dict) or set(entry) != {"specifier", "version"}:
        return None
    specifier = entry.get("specifier")
    version = entry.get("version")
    if not isinstance(specifier, str) or not isinstance(version, str):
        return None
    ok_spec, spec_version, spec_sources = _pnpm_value_identity(specifier)
    ok_version, resolved_version, version_sources = _pnpm_value_identity(
        version
    )
    if not ok_spec or not ok_version:
        return None
    resolved = (
        resolved_version if resolved_version is not None else spec_version
    )
    versions = {
        value
        for value in (spec_version, resolved_version)
        if isinstance(value, str) and value
    }
    return {
        "resolved": resolved,
        "spec_version": spec_version,
        "resolved_version": resolved_version,
        "sources": [*spec_sources, *version_sources],
        "versions": versions,
        "specifier": specifier,
        "specifier_plain": not spec_sources,
    }


def _catalog_range_major_increase(old_version, new_version) -> bool:
    old_versions = (
        [old_version]
        if isinstance(old_version, str) and old_version
        else []
    )
    new_versions = (
        [new_version]
        if isinstance(new_version, str) and new_version
        else []
    )
    return _versions_have_major_change(old_versions, new_versions)


def _catalog_nested_entry_mismatch(identity) -> bool:
    if not identity["specifier_plain"]:
        return False
    spec_version = identity["spec_version"]
    resolved = identity["resolved"]
    if not isinstance(spec_version, str) or not isinstance(resolved, str):
        return False
    spec_base, spec_unbounded = _split_unbounded(spec_version)
    resolved_base, _ = _split_unbounded(resolved)
    spec_major = _version_epoch_major(spec_base)
    resolved_major = _version_epoch_major(resolved_base)
    if spec_major is None or resolved_major is None:
        return False
    if spec_unbounded:
        return resolved_major < spec_major
    adjusted = _adjust_exclusive_upper_bounds(identity["specifier"])
    majors = {
        major
        for token in _VERSION_TOKEN_RE.findall(adjusted)
        if (major := _version_epoch_major(token)) is not None
    }
    if not majors:
        return False
    return resolved_major < min(majors) or resolved_major > max(majors)


def _catalog_tables_comparison(old_value, new_value):
    if old_value is None and new_value is None:
        return False, False
    if old_value is None:
        old_value = "{}"
    if new_value is None:
        new_value = "{}"
    if old_value == new_value:
        return False, False
    try:
        old_table = json.loads(old_value)
        new_table = json.loads(new_value)
    except (TypeError, json.JSONDecodeError, RecursionError, ValueError):
        return False, True
    if not isinstance(old_table, dict) or not isinstance(new_table, dict):
        return False, True
    if set(old_table) != set(new_table):
        return True, False
    major = False
    unparseable = False
    for group in old_table:
        old_packages = old_table[group]
        new_packages = new_table[group]
        if not isinstance(old_packages, dict) or not isinstance(
            new_packages, dict
        ):
            unparseable = True
            continue
        if set(old_packages) != set(new_packages):
            major = True
            continue
        for package in old_packages:
            old_spec = old_packages[package]
            new_spec = new_packages[package]
            if old_spec == new_spec:
                continue
            if isinstance(old_spec, dict) or isinstance(new_spec, dict):
                old_identity = _catalog_nested_entry_identity(old_spec)
                new_identity = _catalog_nested_entry_identity(new_spec)
                if old_identity is None or new_identity is None:
                    unparseable = True
                    continue
                if _catalog_range_major_increase(
                    old_identity["spec_version"],
                    new_identity["spec_version"],
                ):
                    major = True
                if _catalog_range_major_increase(
                    old_identity["resolved"],
                    new_identity["resolved"],
                ):
                    major = True
                old_normalized = {
                    _normalize_source_version_tokens(
                        source, old_identity["versions"]
                    )
                    for source in old_identity["sources"]
                }
                new_normalized = {
                    _normalize_source_version_tokens(
                        source, new_identity["versions"]
                    )
                    for source in new_identity["sources"]
                }
                if old_normalized != new_normalized:
                    major = True
                if (
                    _catalog_nested_entry_mismatch(old_identity)
                    or _catalog_nested_entry_mismatch(new_identity)
                ):
                    unparseable = True
                continue
            if not isinstance(old_spec, str) or not isinstance(
                new_spec, str
            ):
                unparseable = True
                continue
            old_ok, old_version, old_sources = _pnpm_value_identity(
                old_spec
            )
            new_ok, new_version, new_sources = _pnpm_value_identity(
                new_spec
            )
            if (
                old_ok
                and new_ok
                and old_version is not None
                and new_version is not None
            ):
                if _versions_have_major_change(
                    [old_version], [new_version]
                ):
                    major = True
                old_normalized = {
                    _normalize_source_version_tokens(
                        source, {old_version}
                    )
                    for source in old_sources
                }
                new_normalized = {
                    _normalize_source_version_tokens(
                        source, {new_version}
                    )
                    for source in new_sources
                }
                if old_normalized != new_normalized:
                    major = True
                continue
            major = True
    if major:
        return True, False
    return False, unparseable


def _specifier_versions_have_major(old_specifiers, new_specifiers) -> bool:
    for name, new_raw in new_specifiers.items():
        old_raw = old_specifiers.get(name)
        if old_raw is None:
            continue
        old_versions = [value for value in old_raw if value is not None]
        new_versions = [value for value in new_raw if value is not None]
        old_has_none = any(value is None for value in old_raw)
        new_has_none = any(value is None for value in new_raw)
        if old_versions and old_has_none != new_has_none:
            return True
        if _versions_have_major_change(old_versions, new_versions):
            return True
    return False


def _alias_self_free_sources(dep_name, dep_sources):
    # npm aliases normalize the pair key to the alias target, so an
    # `npm:<dep_name>` source is redundant with the key and matches a plain
    # registry spec of the same target.
    alias_self = f"npm:{dep_name}"
    normalized = {}
    for version, sources in dep_sources.items():
        kept = [source for source in sources if source != alias_self]
        if kept:
            normalized[version] = kept
    return normalized


_MANIFEST_URL_SOURCE_PREFIXES = (
    "git+",
    "git:",
    "github:",
    "gitlab:",
    "bitbucket:",
    "http://",
    "https://",
    "file:",
    "link:",
    "portal:",
    "jsr:",
    "workspace:",
    "catalog:",
    "patch:",
)


def _manifest_url_source(spec) -> str | None:
    if not isinstance(spec, str):
        return None
    text = spec.strip()
    if text.lower().startswith(_MANIFEST_URL_SOURCE_PREFIXES):
        return _canonical_lock_source(text)
    return None


def _inline_dep_source(spec):
    """(canonical_source, bad) for a manifest inline dependency table."""
    if not isinstance(spec, dict):
        return None, False
    fields = {}
    bad = False
    for key in (
        "git",
        "url",
        "branch",
        "tag",
        "rev",
        "subdirectory",
        "path",
        "registry",
        "source",
    ):
        if key in spec:
            value = spec[key]
            if not isinstance(value, str) or not value.strip():
                bad = True
                continue
            fields[key] = value
    if "workspace" in spec:
        if spec["workspace"] is True:
            fields["workspace"] = True
        else:
            bad = True
    if not any(
        key in fields
        for key in ("git", "url", "path", "registry", "source", "workspace")
    ):
        return None, bad
    return _canonical_lock_source(fields), bad


def _direct_url_payload_source(payload: str) -> str | None:
    text = payload.strip().strip("'\"")
    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*):", text)
    if not scheme_match:
        return None
    scheme = scheme_match.group(1).lower()
    if scheme in _REQ_DIRECT_URL_SCHEMES or scheme in ("git", "hg", "svn", "bzr"):
        return _canonical_lock_source(text)
    return None


def _python_spec_source(spec_text) -> str | None:
    if not isinstance(spec_text, str):
        return None
    source = _manifest_url_source(spec_text)
    if source:
        return source
    match = _REQ_URL_RE.match(spec_text.strip())
    if match:
        return _direct_url_payload_source(match.group("payload"))
    return None


def _editable_requirement_target(text: str) -> str | None:
    """Return the editable target from an -e/--editable line, else None."""
    if text.startswith("--editable"):
        rest = text[len("--editable") :]
        if rest.startswith("="):
            value = rest[1:]
        elif rest[:1].isspace():
            value = rest.lstrip()
        else:
            return None
    elif text.startswith("-e"):
        rest = text[2:]
        if rest.startswith("="):
            value = rest[1:]
        elif rest[:1].isspace():
            value = rest.lstrip()
        else:
            value = rest
    else:
        return None
    return value.strip()


def _requirement_item_source(item) -> str | None:
    if not isinstance(item, str):
        return None
    text = _strip_requirement_comment(item.strip())
    if not text:
        return None
    text = text.split(";", 1)[0].strip()
    if not text:
        return None
    is_editable = False
    if text.startswith("-"):
        target = _editable_requirement_target(text)
        if target is None:
            return None
        is_editable = True
        target = _strip_requirement_comment(target.strip())
        if len(target) >= 2 and target[0] in ("'", '"') and target[-1] == target[0]:
            target = target[1:-1].strip()
        text = target.split(";", 1)[0].strip()
        if not text:
            return None
    match = _REQ_URL_RE.match(text)
    if match:
        return _direct_url_payload_source(match.group("payload"))
    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*):", text)
    if scheme_match and (
        scheme_match.group(1).lower() in _REQ_DIRECT_URL_SCHEMES
        or scheme_match.group(1).lower() in ("git", "hg", "svn", "bzr")
    ):
        return _canonical_lock_source(text)
    if is_editable:
        local_path = unquote(text).strip()
        if local_path:
            normalized = posixpath.normpath(local_path)
            if normalized and normalized != ".":
                return normalized
    return None


def _editable_path_provenance(item) -> str | None:
    source = _requirement_item_source(item)
    if not source:
        return None
    if "://" in source or re.match(
        r"^[A-Za-z][A-Za-z0-9+.\-]*:", source
    ):
        return None
    return source


def _edge_snapshot_name(snapshot_key, header_cache=None) -> str | None:
    if not isinstance(snapshot_key, str) or not snapshot_key:
        return None
    name, _version, is_header, malformed = _pnpm_package_header(
        snapshot_key, cache=header_cache
    )
    if is_header and name is not None and not malformed:
        return name
    if not is_header:
        return _pnpm_bare_package_name(snapshot_key)
    return None


def _edge_groups_by_name(edges, header_cache=None):
    groups: dict[str, dict[str, set[str]]] = {}
    keys_by_name: dict[str, set[str]] = {}
    for snapshot_key, edge_map in edges.items():
        name = _edge_snapshot_name(snapshot_key, header_cache=header_cache)
        if name is None:
            continue
        keys_by_name.setdefault(name, set()).add(snapshot_key)
        group = groups.setdefault(name, {})
        for dependency, version in edge_map.items():
            group.setdefault(dependency, set()).add(version)
    return groups, keys_by_name


def _pnpm_snapshot_peer_suffix(snapshot_key, cache=None) -> str:
    if cache is not None and snapshot_key in cache:
        return cache[snapshot_key]
    result = _compute_pnpm_snapshot_peer_suffix(snapshot_key)
    if cache is not None:
        cache[snapshot_key] = result
    return result


def _compute_pnpm_snapshot_peer_suffix(snapshot_key) -> str:
    raw = _strip_pnpm_quotes(snapshot_key)
    text = raw[1:] if raw.startswith("/") else raw
    if not text:
        return ""
    if text.startswith("@"):
        first_slash = text.find("/")
        if first_slash <= 1:
            return ""
        rest = text[first_slash + 1 :]
        candidates = [
            pos for pos in (rest.find("/"), rest.find("@")) if pos != -1
        ]
        if not candidates:
            return ""
        sep_index = min(candidates)
        version_text = rest[sep_index + 1 :]
    else:
        slash_at = text.find("/")
        at_index = text.find("@")
        if slash_at != -1 and (at_index == -1 or slash_at < at_index):
            version_text = text[slash_at + 1 :]
        elif at_index != -1:
            version_text = text[at_index + 1 :]
        else:
            return ""
    search_start = 0
    if version_text.lower().startswith("npm:"):
        search_start = _pnpm_npm_alias_version_start(version_text)
    indexes = [
        index
        for marker in ("(", "_")
        for index in (version_text.find(marker, search_start),)
        if index != -1
    ]
    if not indexes:
        return ""
    return version_text[min(indexes) :]


def _edge_snapshot_identity(
    snapshot_key, header_cache=None, suffix_cache=None
) -> str | None:
    name = _edge_snapshot_name(snapshot_key, header_cache=header_cache)
    if name is None:
        return None
    return name + _pnpm_snapshot_peer_suffix(
        snapshot_key, cache=suffix_cache
    )


def _edge_snapshot_version(snapshot_key, header_cache=None):
    _name, version, _is_header, _malformed = _pnpm_package_header(
        snapshot_key, cache=header_cache
    )
    if isinstance(version, str):
        return _version_key(version)
    return (-1, -1, -1, -1, "")


def _edge_group_snapshots(edges, group_key, header_cache=None):
    grouped: dict[str, list[tuple]] = {}
    for snapshot_key, edge_map in edges.items():
        identity = group_key(snapshot_key)
        if identity is None:
            continue
        grouped.setdefault(identity, []).append(
            (
                (
                    _edge_snapshot_version(
                        snapshot_key, header_cache=header_cache
                    ),
                    snapshot_key,
                ),
                dict(edge_map),
            )
        )
    for entries in grouped.values():
        entries.sort(key=lambda entry: entry[0])
    return grouped


def _edge_identity_snapshots(edges, header_cache=None, suffix_cache=None):
    return _edge_group_snapshots(
        edges,
        lambda snapshot_key: _edge_snapshot_identity(
            snapshot_key,
            header_cache=header_cache,
            suffix_cache=suffix_cache,
        ),
        header_cache=header_cache,
    )


def _edge_name_snapshots(edges, header_cache=None):
    return _edge_group_snapshots(
        edges,
        lambda snapshot_key: _edge_snapshot_name(
            snapshot_key, header_cache=header_cache
        ),
        header_cache=header_cache,
    )


def _pnpm_npm_alias_version_start(text: str) -> int:
    """Offset of the version after one or more nested ``npm:`` alias names."""
    length = len(text)
    lowered = text.lower()
    offset = 0
    while offset + 4 <= length and lowered.startswith("npm:", offset):
        body_start = offset + 4
        if body_start >= length:
            return length
        if lowered[body_start] == "@":
            slash = lowered.find("/", body_start)
            if slash == -1:
                return length
            sep = lowered.find("@", slash + 1)
        else:
            sep = lowered.find("@", body_start)
        if sep == -1:
            return length
        offset = sep + 1
        if offset >= length or not lowered.startswith("npm:", offset):
            return offset
    return offset


def _pnpm_underscore_scan_start(text: str) -> int:
    """Start of the version/descriptor segment for underscore peer scanning."""
    if not text:
        return 0
    lowered = text.lower()
    if lowered.startswith("npm:"):
        return _pnpm_npm_alias_version_start(text)
    if lowered.startswith(_SPEC_PROTOCOL_PREFIXES) or lowered.startswith(
        "patch:"
    ):
        return 0
    def _descriptor_start(descriptor_start: int) -> int:
        if lowered.startswith("npm:", descriptor_start):
            return (
                descriptor_start
                + _pnpm_npm_alias_version_start(text[descriptor_start:])
            )
        return descriptor_start

    if text.startswith("/"):
        body = text[1:]
        if body.startswith("@"):
            first_slash = body.find("/")
            if first_slash == -1:
                return len(text)
            sep = body.find("/", first_slash + 1)
            if sep == -1:
                return len(text)
            return _descriptor_start(1 + sep + 1)
        sep = body.find("/")
        if sep == -1:
            return len(text)
        if _pnpm_is_git_host(body[:sep]):
            return len(text)
        return _descriptor_start(1 + sep + 1)
    if text.startswith("@"):
        first_slash = text.find("/")
        if first_slash == -1:
            return len(text)
        rest_start = first_slash + 1
        at_sep = text.find("@", rest_start)
        slash_sep = text.find("/", rest_start)
        if slash_sep != -1 and (at_sep == -1 or slash_sep < at_sep):
            return _descriptor_start(slash_sep + 1)
        if at_sep == -1:
            return len(text)
        start = at_sep + 1
        if lowered.startswith("npm:", start):
            return _pnpm_npm_alias_version_start(text[start:]) + start
        return start
    if text[0].isdigit() or (
        text[0] in "vV" and len(text) > 1 and text[1].isdigit()
    ):
        return 0
    at_index = text.find("@")
    if at_index == -1:
        return len(text)
    start = at_index + 1
    if text[start:].lower().startswith("npm:"):
        return _pnpm_npm_alias_version_start(text[start:]) + start
    return start


_PNPM_UNDERSCORE_SCAN_LIMIT = 16


def _pnpm_underscore_peer_search(scan: str, hash_index: int):
    """First peer (name, version) after the version boundary; bounded linear."""
    search_end = hash_index if hash_index != -1 else len(scan)
    if search_end <= 1:
        return None
    start = _pnpm_underscore_scan_start(scan[:search_end])
    if start >= search_end:
        return None
    position = max(start, 1)
    candidates = 0
    while candidates < _PNPM_UNDERSCORE_SCAN_LIMIT:
        underscore = scan.find("_", position, search_end)
        if underscore <= 0:
            return None
        candidates += 1
        tail = scan[underscore + 1 :]
        peer_part = _pnpm_underscore_peer_parts(tail)
        if peer_part is None:
            peer_part = _pnpm_explicit_peer_marker_parts(tail)
        if peer_part is not None:
            return peer_part
        position = underscore + 1
    return None


def _pnpm_descriptor_peer_underscore(scan: str) -> int:
    """Trailing underscore peer separator; npm alias targets are bounded."""
    if not scan.lower().startswith("npm:"):
        return scan.rfind("_")
    start = _pnpm_npm_alias_version_start(scan)
    if start >= len(scan):
        return -1
    return scan.find("_", start)


def _pnpm_key_peer_parts(key, cache=None):
    """Trailing peer (name, version) pairs from a pnpm key; patch_hash skipped."""
    if cache is not None and key in cache:
        return cache[key]
    parts = _compute_pnpm_key_peer_parts(key)
    if cache is not None:
        cache[key] = parts
    return parts


def _compute_pnpm_key_peer_parts(key):
    text = _strip_pnpm_quotes(key)
    parts = []
    scan = text
    while scan.endswith(")"):
        popped = _pnpm_pop_trailing_parenthetical(scan)
        if popped is None:
            break
        start, inner = popped
        if _pnpm_is_patch_hash_inner(inner):
            scan = scan[:start]
            continue
        peer_part = _pnpm_peer_suffix_parts(inner)
        if peer_part is None:
            marker_part = _pnpm_explicit_peer_marker_parts(inner)
            if marker_part is None:
                break
            peer_part = marker_part
        parts.append((peer_part[0].lower(), peer_part[1]))
        scan = scan[:start]
    hash_index = scan.find("#")
    peer_part = _pnpm_underscore_peer_search(scan, hash_index)
    if peer_part is not None:
        parts.append((peer_part[0].lower(), peer_part[1]))
    parts.reverse()
    return parts


_PNPM_EDGE_PATCH_TAIL_RE = re.compile(
    r"^patch_hash=[^()\s|]+$", re.IGNORECASE
)


def _pnpm_edge_value_base_tail(value):
    """(base, patch_tail) for an edge value, or None for an invalid tail."""
    if not isinstance(value, str):
        return None
    if "|" not in value:
        return value, None
    base, _sep, tail = value.partition("|")
    if _PNPM_EDGE_PATCH_TAIL_RE.fullmatch(tail) is None:
        return None
    return base, tail


def _pnpm_edge_value_valid(value) -> bool:
    """Validate a pnpm snapshot/package dependency edge value."""
    if not isinstance(value, str):
        return False
    text = _strip_pnpm_quotes(value).strip()
    if not text:
        return False
    parts = _pnpm_edge_value_base_tail(text)
    if parts is None:
        return False
    base = parts[0].strip()
    if not base:
        return False
    ok, _version, _sources = _pnpm_value_identity(base)
    return ok


def _pnpm_edge_maps_differ_only_patch_tail(old_map, new_map) -> bool:
    """True when two snapshot edge maps differ only in patch_hash tails."""
    if not isinstance(old_map, dict) or not isinstance(new_map, dict):
        return False
    if set(old_map) != set(new_map):
        return False
    changed = False
    for dependency, old_value in old_map.items():
        new_value = new_map[dependency]
        if old_value == new_value:
            continue
        changed = True
        old_parts = _pnpm_edge_value_base_tail(old_value)
        new_parts = _pnpm_edge_value_base_tail(new_value)
        if old_parts is None or new_parts is None:
            return False
        if old_parts[0] != new_parts[0]:
            return False
    return changed


def _pnpm_edge_sets_differ_only_patch_tail(old_map, new_map) -> bool:
    """True when edge-set unions differ only in patch_hash tails."""
    if not isinstance(old_map, dict) or not isinstance(new_map, dict):
        return False
    if set(old_map) != set(new_map):
        return False
    changed = False
    for dependency, old_values in old_map.items():
        new_values = new_map[dependency]
        if old_values == new_values:
            continue
        changed = True
        if not isinstance(old_values, (set, frozenset)) or not isinstance(
            new_values, (set, frozenset)
        ):
            return False
        old_bases = set()
        new_bases = set()
        for value in old_values:
            parts = _pnpm_edge_value_base_tail(value)
            if parts is None:
                return False
            old_bases.add(parts[0])
        for value in new_values:
            parts = _pnpm_edge_value_base_tail(value)
            if parts is None:
                return False
            new_bases.add(parts[0])
        if old_bases != new_bases:
            return False
    return changed


def _pnpm_literal_peer_version(text):
    if not isinstance(text, str):
        return None
    if _PNPM_PEER_VERSION_RE.fullmatch(text) is None:
        return None
    core = text[1:] if text[:1] in ("v", "V") else text
    return core.split("+", 1)[0]


def _pnpm_edge_version_matches(left, right) -> bool:
    left_version = _pnpm_literal_peer_version(left)
    right_version = _pnpm_literal_peer_version(right)
    return (
        left_version is not None
        and right_version is not None
        and left_version == right_version
    )


def _pnpm_edge_peer_marker(value, peer_version):
    if not isinstance(peer_version, str) or not isinstance(value, str):
        return None
    version_part, separator, tail = value.partition("|")
    if not _pnpm_edge_version_matches(version_part, peer_version):
        return None
    if separator:
        if _PNPM_EDGE_PATCH_TAIL_RE.fullmatch(tail) is None:
            return None
        return f"{_PNPM_PEER_VERSION_MARKER}|{tail}"
    return _PNPM_PEER_VERSION_MARKER


def _pnpm_peer_bump_edges_match(
    old_key,
    new_key,
    old_map,
    new_map,
    header_cache=None,
    peer_cache=None,
) -> bool:
    old_name, old_version, old_header, old_malformed = _pnpm_package_header(
        old_key, cache=header_cache
    )
    new_name, new_version, new_header, new_malformed = _pnpm_package_header(
        new_key, cache=header_cache
    )
    if (
        not old_header
        or not new_header
        or old_malformed
        or new_malformed
        or old_name is None
        or new_name is None
        or old_version is None
        or new_version is None
        or old_name != new_name
        or old_version != new_version
    ):
        return False
    old_peers = dict(_pnpm_key_peer_parts(old_key, cache=peer_cache))
    new_peers = dict(_pnpm_key_peer_parts(new_key, cache=peer_cache))
    if not old_peers or set(old_peers) != set(new_peers):
        return False
    changed = [
        peer for peer in old_peers if old_peers[peer] != new_peers[peer]
    ]
    if len(changed) != 1:
        return False
    peer = changed[0]
    old_peer_version = old_peers[peer]
    new_peer_version = new_peers[peer]
    if set(old_map) != set(new_map):
        return False
    for dependency, old_value in old_map.items():
        new_value = new_map[dependency]
        if dependency.lower() == peer:
            old_marker = _pnpm_edge_peer_marker(old_value, old_peer_version)
            new_marker = _pnpm_edge_peer_marker(new_value, new_peer_version)
            if old_marker is None or new_marker is None:
                return False
            if old_marker != new_marker:
                return False
        elif old_value != new_value:
            return False
    return True


_PNPM_PEER_BUMP_GROUP_LIMIT = 128
_PNPM_PEER_BUMP_ATTEMPT_LIMIT = 20000


def _pnpm_peer_bump_key_identity(
    key, header_cache=None, peer_cache=None
):
    name, version, header, malformed = _pnpm_package_header(
        key, cache=header_cache
    )
    if not header or malformed or name is None or version is None:
        return None
    peers = dict(_pnpm_key_peer_parts(key, cache=peer_cache))
    if not peers:
        return None
    return (name, version, tuple(sorted(peers)))


def _pnpm_peer_key_change_edge_present(
    old_edges,
    new_edges,
    old_keys,
    new_keys,
    header_cache=None,
    peer_cache=None,
) -> bool:
    """True when a peer-version-only key move has a matching peer edge."""
    old_only = sorted(set(old_keys) - set(new_keys))
    new_only = sorted(set(new_keys) - set(old_keys))
    if not old_only or not new_only:
        return False
    old_groups: dict[tuple, list[str]] = {}
    new_groups: dict[tuple, list[str]] = {}
    for key in old_only:
        identity = _pnpm_peer_bump_key_identity(
            key,
            header_cache=header_cache,
            peer_cache=peer_cache,
        )
        if identity is not None:
            old_groups.setdefault(identity, []).append(key)
    for key in new_only:
        identity = _pnpm_peer_bump_key_identity(
            key,
            header_cache=header_cache,
            peer_cache=peer_cache,
        )
        if identity is not None:
            new_groups.setdefault(identity, []).append(key)
    attempts = 0
    for identity in set(old_groups) & set(new_groups):
        old_group = old_groups[identity]
        new_group = new_groups[identity]
        if (
            len(old_group) > _PNPM_PEER_BUMP_GROUP_LIMIT
            or len(new_group) > _PNPM_PEER_BUMP_GROUP_LIMIT
        ):
            return True
        old_info = [
            (
                key,
                dict(_pnpm_key_peer_parts(key, cache=peer_cache)),
                {
                    dependency.lower()
                    for dependency in old_edges.get(key, {})
                },
            )
            for key in old_group
        ]
        new_info = [
            (
                key,
                dict(_pnpm_key_peer_parts(key, cache=peer_cache)),
                {
                    dependency.lower()
                    for dependency in new_edges.get(key, {})
                },
            )
            for key in new_group
        ]
        for old_key, old_peers, old_deps in old_info:
            for new_key, new_peers, new_deps in new_info:
                attempts += 1
                if attempts > _PNPM_PEER_BUMP_ATTEMPT_LIMIT:
                    return True
                if set(old_peers) != set(new_peers):
                    continue
                changed = [
                    peer
                    for peer in old_peers
                    if old_peers[peer] != new_peers[peer]
                ]
                if not changed:
                    continue
                if any(
                    peer.lower() in old_deps or peer.lower() in new_deps
                    for peer in changed
                ):
                    return True
    return False


def _edge_key_sets_explained_by_peer_bump(
    old_edges,
    new_edges,
    old_keys,
    new_keys,
    header_cache=None,
    peer_cache=None,
) -> bool:
    old_only = sorted(old_keys - new_keys)
    new_only = sorted(new_keys - old_keys)
    if not old_only or len(old_only) != len(new_only):
        return False
    old_groups: dict[tuple, list[str]] = {}
    new_groups: dict[tuple, list[str]] = {}
    for key in old_only:
        identity = _pnpm_peer_bump_key_identity(
            key, header_cache=header_cache, peer_cache=peer_cache
        )
        if identity is None:
            return False
        old_groups.setdefault(identity, []).append(key)
    for key in new_only:
        identity = _pnpm_peer_bump_key_identity(
            key, header_cache=header_cache, peer_cache=peer_cache
        )
        if identity is None:
            return False
        new_groups.setdefault(identity, []).append(key)
    if set(old_groups) != set(new_groups):
        return False
    attempts = 0
    for identity in sorted(old_groups):
        group_old = old_groups[identity]
        group_new = new_groups[identity]
        if len(group_old) != len(group_new):
            return False
        if len(group_old) > _PNPM_PEER_BUMP_GROUP_LIMIT:
            return False
        adjacency: list[list[int]] = []
        for old_key in group_old:
            old_map = old_edges[old_key]
            neighbors = []
            for index, new_key in enumerate(group_new):
                attempts += 1
                if attempts > _PNPM_PEER_BUMP_ATTEMPT_LIMIT:
                    return False
                if _pnpm_peer_bump_edges_match(
                    old_key,
                    new_key,
                    old_map,
                    new_edges[new_key],
                    header_cache=header_cache,
                    peer_cache=peer_cache,
                ):
                    neighbors.append(index)
            if not neighbors:
                return False
            adjacency.append(neighbors)

        matched_new = [-1] * len(group_new)

        def augment(old_index, seen):
            for new_index in adjacency[old_index]:
                if seen[new_index]:
                    continue
                seen[new_index] = True
                if matched_new[new_index] == -1 or augment(
                    matched_new[new_index], seen
                ):
                    matched_new[new_index] = old_index
                    return True
            return False

        for old_index in range(len(group_old)):
            seen = [False] * len(group_new)
            if not augment(old_index, seen):
                return False
    return True


def _dependency_effective_descriptor(
    name, pairs_map, sources_map, override_links
):
    links = override_links.get(name)
    if links:
        return tuple(sorted(links))
    versions = sorted(
        {value for value in (pairs_map.get(name) or []) if value is not None},
        key=_version_key,
    )
    if versions:
        return (("versions", tuple(versions)),)
    normalized = _alias_self_free_sources(
        name, (sources_map or {}).get(name, {})
    )
    source_values = sorted(set(normalized.get(None, ())))
    if source_values:
        return (("sources", tuple(source_values)),)
    return (("none",),)


def _effective_override_descriptors_have_major(old_descriptor, new_descriptor):
    if old_descriptor == new_descriptor:
        return False
    if (
        len(old_descriptor) == 1
        and len(new_descriptor) == 1
        and old_descriptor[0][0] == "versions"
        and new_descriptor[0][0] == "versions"
    ):
        old_versions = list(old_descriptor[0][1])
        new_versions = list(new_descriptor[0][1])
        return _versions_have_major_change(old_versions, new_versions)
    if (
        len(old_descriptor) == 1
        and len(new_descriptor) == 1
        and old_descriptor[0][0] == "sources"
        and new_descriptor[0][0] == "sources"
    ):
        return not _source_sets_match(
            old_descriptor[0][1], new_descriptor[0][1]
        )
    return True


_PNPM_META_PEER_GROUP_RE = re.compile(r"\([^()]*\)")


def _meta_peer_groups(source: str):
    if not source.startswith("pnpm-peer:"):
        return None
    body = source[len("pnpm-peer:") :]
    groups = _PNPM_META_PEER_GROUP_RE.findall(body)
    if not groups:
        return None
    if _PNPM_META_PEER_GROUP_RE.sub("", body):
        return None
    return sorted(groups)


def _meta_descriptor_group_key(descriptor) -> str:
    """Normalize a package/snapshot meta descriptor for peer-version alignment."""
    if not isinstance(descriptor, str) or not descriptor:
        return ""
    if descriptor.startswith("{"):
        try:
            data, _end = json.JSONDecoder().raw_decode(descriptor)
        except Exception:  # noqa: BLE001 - malformed literal descriptor
            return descriptor
        if not isinstance(data, dict):
            return descriptor
        peer_block = data.get("descriptor")
        patch_hashes = data.get("patch_hash")
        if isinstance(patch_hashes, list):
            patch_values = sorted(str(value) for value in patch_hashes)
        elif isinstance(patch_hashes, str):
            patch_values = [patch_hashes]
        else:
            patch_values = []
        extra = {
            key: value
            for key, value in data.items()
            if key not in ("descriptor", "patch_hash")
        }
        if (
            isinstance(peer_block, str)
            and peer_block.startswith("pnpm-peer:")
        ):
            peers = _meta_peer_groups(peer_block)
            if peers is None:
                return descriptor
            payload = {"peers": peers, "patch_hash": patch_values}
            if extra:
                payload["extra"] = json.dumps(
                    extra, sort_keys=True, separators=(",", ":")
                )
            return json.dumps(
                payload, sort_keys=True, separators=(",", ":")
            )
        return json.dumps(data, sort_keys=True, separators=(",", ":"))
    if descriptor.startswith("pnpm-peer:"):
        source = descriptor.split("|", 1)[0]
        peers = _meta_peer_groups(source)
        if peers is None:
            return source
        return json.dumps(
            {"peers": peers}, sort_keys=True, separators=(",", ":")
        )
    if "|" in descriptor:
        left, right = descriptor.rsplit("|", 1)
        if right.startswith(("(", "_")):
            return left
    return descriptor


def _meta_values_have_major(old_meta_values, new_meta_values) -> bool:
    """Compare meta values with version-aware package alignment."""

    def split(meta):
        package = {}
        other = {}
        for key, values in (meta or {}).items():
            if (
                isinstance(key, tuple)
                and len(key) in (6, 7)
                and key[0] in ("package", "snapshot")
            ):
                if len(key) == 7:
                    scope, owner, version, descriptor, section, entry, field = key
                else:
                    scope, owner, version, section, entry, field = key
                    descriptor = ""
                package.setdefault((scope, owner, descriptor), {}).setdefault(
                    version, {}
                )[(section, entry, field)] = set(values or ())
            else:
                other[key] = set(values or ())
        return package, other

    def version_sort_key(version):
        if isinstance(version, str):
            return (0, _version_key(version))
        return (1, str(version))

    def version_maps_match(old_versions, new_versions):
        common = set(old_versions) & set(new_versions)
        for version in common:
            if old_versions[version] != new_versions[version]:
                return False
        old_remaining = sorted(
            (version for version in old_versions if version not in common),
            key=version_sort_key,
        )
        new_remaining = sorted(
            (version for version in new_versions if version not in common),
            key=version_sort_key,
        )
        if len(old_remaining) != len(new_remaining):
            return False
        for old_version, new_version in zip(old_remaining, new_remaining):
            if old_versions[old_version] != new_versions[new_version]:
                return False
        return True

    old_package, old_other = split(old_meta_values)
    new_package, new_other = split(new_meta_values)
    if old_other != new_other:
        return True
    unmatched_old = {}
    unmatched_new = {}
    for group in set(old_package) | set(new_package):
        if group in old_package and group in new_package:
            if not version_maps_match(
                old_package[group], new_package[group]
            ):
                return True
            continue
        scope, owner, descriptor = group
        normalized = (scope, owner, _meta_descriptor_group_key(descriptor))
        if group in old_package:
            target = unmatched_old
            side = old_package
        else:
            target = unmatched_new
            side = new_package
        target.setdefault(normalized, []).append((descriptor, side[group]))
    if set(unmatched_old) != set(unmatched_new):
        return True
    for normalized in unmatched_old:
        old_groups = unmatched_old[normalized]
        new_groups = unmatched_new[normalized]
        # Multiple one-sided variants have no reliable pairing; fail closed.
        if len(old_groups) != 1 or len(new_groups) != 1:
            return True
        if not version_maps_match(old_groups[0][1], new_groups[0][1]):
            return True
    return False


def _package_edges_have_major(old_edges, new_edges) -> bool:
    old_groups: dict[str, dict[str, dict[str, set[str]]]] = {}
    for (name, version), edge_map in old_edges.items():
        old_groups.setdefault(name, {})[version] = edge_map
    new_groups: dict[str, dict[str, dict[str, set[str]]]] = {}
    for (name, version), edge_map in new_edges.items():
        new_groups.setdefault(name, {})[version] = edge_map
    for name in set(old_groups) & set(new_groups):
        old_by_version = old_groups[name]
        new_by_version = new_groups[name]
        for version in set(old_by_version) & set(new_by_version):
            if old_by_version[version] != new_by_version[version]:
                return True
        old_remaining = sorted(
            set(old_by_version) - set(new_by_version), key=_version_key
        )
        new_remaining = sorted(
            set(new_by_version) - set(old_by_version), key=_version_key
        )
        if old_remaining and new_remaining:
            for index, new_version in enumerate(new_remaining):
                old_version = old_remaining[
                    min(index, len(old_remaining) - 1)
                ]
                if old_by_version[old_version] != new_by_version[new_version]:
                    return True
        elif new_remaining:
            # All old versions were retained and a duplicate version was
            # added; compare its edges against the newest retained old entry.
            old_reference = max(old_by_version, key=_version_key)
            old_reference_edges = old_by_version[old_reference]
            for new_version in new_remaining:
                if old_reference_edges != new_by_version[new_version]:
                    return True
        elif old_remaining:
            # Versions were removed with no new ones added; fail closed when
            # a removed duplicate carried edges unlike the newest retained one.
            new_reference = max(new_by_version, key=_version_key)
            new_reference_edges = new_by_version[new_reference]
            for old_version in old_remaining:
                if old_by_version[old_version] != new_reference_edges:
                    return True
    return False


def _version_names_have_rename(old_names, new_names) -> bool:
    for version in set(old_names) & set(new_names):
        removed = old_names[version] - new_names[version]
        added = new_names[version] - old_names[version]
        if removed and added:
            return True
    old_all = set()
    for names in old_names.values():
        old_all.update(names)
    new_all = set()
    for names in new_names.values():
        new_all.update(names)
    return bool((old_all - new_all) and (new_all - old_all))


def _compare_dependency_maps(old_pairs, new_pairs, *, strict_identity: bool = False):
    """Compare name -> versions maps structurally; return (major, unparseable)."""
    major = False
    header_cache = {}
    for pair_map in (old_pairs, new_pairs):
        pair_cache = getattr(pair_map, "pnpm_header_cache", None)
        if isinstance(pair_cache, dict):
            header_cache.update(pair_cache)
    peer_cache = {}
    suffix_cache = {}
    old_sources = getattr(old_pairs, "provenance", None) or {}
    new_sources = getattr(new_pairs, "provenance", None) or {}
    old_markers = getattr(old_pairs, "markers", None) or {}
    new_markers = getattr(new_pairs, "markers", None) or {}
    old_hashes = getattr(old_pairs, "hashes", None) or {}
    new_hashes = getattr(new_pairs, "hashes", None) or {}
    old_legacy_sources = getattr(old_pairs, "npm_legacy_sources", None)
    new_legacy_sources = getattr(new_pairs, "npm_legacy_sources", None)
    old_edges = getattr(old_pairs, "edges", None) or {}
    new_edges = getattr(new_pairs, "edges", None) or {}
    allow_artifact_membership = bool(
        getattr(old_pairs, "uv_artifact_provenance", False)
        and getattr(new_pairs, "uv_artifact_provenance", False)
    )
    for dep_name, new_raw in new_pairs.items():
        old_raw = old_pairs.get(dep_name)
        if old_raw is None:
            continue
        if set(old_markers.get(dep_name, ())) != set(
            new_markers.get(dep_name, ())
        ):
            major = True
        old_versions = [value for value in old_raw if value is not None]
        new_versions = [value for value in new_raw if value is not None]
        old_has_none = any(value is None for value in old_raw)
        new_has_none = any(value is None for value in new_raw)
        if old_versions and old_has_none != new_has_none:
            # A dependency switched between a versioned and a protocol
            # source; a second entry aliasing the same target must not mask
            # the switch.
            major = True
        elif _versions_have_major_change(old_versions, new_versions):
            major = True
        old_set = set(old_versions)
        new_set = set(new_versions)
        old_dep_hashes = old_hashes.get(dep_name, {})
        new_dep_hashes = new_hashes.get(dep_name, {})
        shared_hash_versions = set(old_set & new_set)
        if old_has_none and new_has_none:
            shared_hash_versions.add(None)
        elif (old_legacy_sources is None) == (new_legacy_sources is None):
            if old_dep_hashes.get(None) or new_dep_hashes.get(None):
                shared_hash_versions.add(None)
        for hash_version in shared_hash_versions:
            if set(old_dep_hashes.get(hash_version, ())) != set(
                new_dep_hashes.get(hash_version, ())
            ):
                major = True
                break
        old_dep_sources = _alias_self_free_sources(
            dep_name, old_sources.get(dep_name, {})
        )
        new_dep_sources = _alias_self_free_sources(
            dep_name, new_sources.get(dep_name, {})
        )
        if old_set == new_set:
            # Matching version sets compare every provenance key (including
            # versionless protocol entries). A resolved URL or wheel path can
            # embed the version, so an ordinary version bump must not read as
            # a source change.
            if not _provenance_maps_match(old_dep_sources, new_dep_sources):
                major = True
        else:
            # When a duplicate version entry changes the version set, shared
            # versions still carry comparable provenance; a source switch on
            # a shared version cannot be masked by the added duplicate.
            shared_versions = set(old_set & new_set)
            if old_has_none and new_has_none:
                shared_versions.add(None)
            for shared_version in shared_versions:
                if not _source_sets_match(
                    old_dep_sources.get(shared_version, ()),
                    new_dep_sources.get(shared_version, ()),
                ):
                    major = True
                    break
            if not major and old_has_none and not new_has_none:
                versionless_sources = old_dep_sources.get(None, ())
                versioned_sources = [
                    source
                    for values in new_dep_sources.values()
                    for source in values
                ]
                if not _source_sets_match(
                    versionless_sources, versioned_sources
                ):
                    major = True
            if not major:
                old_normalized_by_version = {
                    version: _normalized_sources_for_version(
                        old_dep_sources, version
                    )
                    for version in old_set
                }
                new_normalized_by_version = {
                    version: _normalized_sources_for_version(
                        new_dep_sources, version
                    )
                    for version in new_set
                }
                old_non_shared = old_set - shared_versions
                new_non_shared = new_set - shared_versions
                if (
                    old_non_shared
                    and new_non_shared
                    and None not in old_set
                    and None not in new_set
                ):
                    old_ranked = sorted(
                        old_non_shared, key=_version_key
                    )
                    new_ranked = sorted(
                        new_non_shared, key=_version_key
                    )
                    for old_version, new_version in zip(
                        old_ranked, new_ranked
                    ):
                        if not _version_bump_sources_match(
                            old_normalized_by_version.get(
                                old_version, set()
                            ),
                            new_normalized_by_version.get(
                                new_version, set()
                            ),
                            allow_artifact_membership=allow_artifact_membership,
                        ):
                            major = True
                            break
                if not major and not _version_bump_sources_match(
                    _normalized_flat_sources(old_dep_sources),
                    _normalized_flat_sources(new_dep_sources),
                    allow_artifact_membership=allow_artifact_membership,
                ):
                    major = True
    if old_legacy_sources is not None and new_legacy_sources is not None:
        for dep_name in set(old_legacy_sources) | set(new_legacy_sources):
            old_hidden = old_legacy_sources.get(dep_name, ())
            new_hidden = new_legacy_sources.get(dep_name, ())
            old_versions = {
                value
                for value in (old_pairs.get(dep_name) or ())
                if value is not None
            }
            new_versions = {
                value
                for value in (new_pairs.get(dep_name) or ())
                if value is not None
            }
            if old_versions == new_versions:
                if not _source_sets_match(old_hidden, new_hidden):
                    major = True
                continue
            old_tokens = old_versions | {
                key
                for key in (old_sources.get(dep_name, {}) or {})
                if isinstance(key, str)
            }
            new_tokens = new_versions | {
                key
                for key in (new_sources.get(dep_name, {}) or {})
                if isinstance(key, str)
            }
            if not _version_bump_sources_match(
                {
                    _normalize_bump_source(source, old_tokens)
                    for source in old_hidden
                },
                {
                    _normalize_bump_source(source, new_tokens)
                    for source in new_hidden
                },
                allow_artifact_membership=allow_artifact_membership,
            ):
                major = True
    old_override_refs = getattr(old_pairs, "override_refs", None) or {}
    new_override_refs = getattr(new_pairs, "override_refs", None) or {}
    for target in set(old_override_refs) | set(new_override_refs):
        old_effective = sorted(
            old_override_refs.get(target)
            or [
                value
                for value in old_pairs.get(target, [])
                if value is not None
            ],
            key=_version_key,
        )
        new_effective = sorted(
            new_override_refs.get(target)
            or [
                value
                for value in new_pairs.get(target, [])
                if value is not None
            ],
            key=_version_key,
        )
        if old_effective and new_effective and _versions_have_major_change(
            old_effective, new_effective
        ):
            major = True
    old_override_links = getattr(old_pairs, "override_links", None) or {}
    new_override_links = getattr(new_pairs, "override_links", None) or {}
    for target in set(old_override_links) | set(new_override_links):
        old_effective_descriptor = _dependency_effective_descriptor(
            target, old_pairs, old_sources, old_override_links
        )
        new_effective_descriptor = _dependency_effective_descriptor(
            target, new_pairs, new_sources, new_override_links
        )
        if _effective_override_descriptors_have_major(
            old_effective_descriptor, new_effective_descriptor
        ):
            major = True
    old_source_tables = getattr(old_pairs, "source_tables", None) or {}
    new_source_tables = getattr(new_pairs, "source_tables", None) or {}
    old_meta_values = getattr(old_pairs, "meta_values", None) or {}
    new_meta_values = getattr(new_pairs, "meta_values", None) or {}
    if _meta_values_have_major(old_meta_values, new_meta_values):
        major = True
    old_catalogs = old_source_tables.get("catalogs")
    new_catalogs = new_source_tables.get("catalogs")
    old_other_tables = {
        key: value
        for key, value in old_source_tables.items()
        if key != "catalogs"
    }
    new_other_tables = {
        key: value
        for key, value in new_source_tables.items()
        if key != "catalogs"
    }
    if old_other_tables != new_other_tables:
        major = True
    catalog_major, catalog_unparseable = _catalog_tables_comparison(
        old_catalogs, new_catalogs
    )
    if catalog_major:
        major = True
    old_specifiers = getattr(old_pairs, "specifier_versions", None) or {}
    new_specifiers = getattr(new_pairs, "specifier_versions", None) or {}
    if _specifier_versions_have_major(old_specifiers, new_specifiers):
        major = True
    old_package_edges = getattr(old_pairs, "package_edges", None) or {}
    new_package_edges = getattr(new_pairs, "package_edges", None) or {}
    if _package_edges_have_major(old_package_edges, new_package_edges):
        major = True
    old_versioned = {
        name for name, values in old_pairs.items() if any(v is not None for v in values)
    }
    new_versioned = {
        name for name, values in new_pairs.items() if any(v is not None for v in values)
    }
    wholly_disjoint = bool(
        old_versioned and new_versioned and old_versioned.isdisjoint(new_versioned)
    )
    old_version_names = getattr(old_pairs, "version_names", None) or {}
    new_version_names = getattr(new_pairs, "version_names", None) or {}
    if not wholly_disjoint and _version_names_have_rename(
        old_version_names, new_version_names
    ):
        major = True
    unparseable = wholly_disjoint or catalog_unparseable
    old_declared_targets = getattr(old_pairs, "declared_targets", None) or {}
    new_declared_targets = getattr(new_pairs, "declared_targets", None) or {}
    for declared_key in set(old_declared_targets) & set(new_declared_targets):
        if (
            old_declared_targets[declared_key]
            != new_declared_targets[declared_key]
        ):
            unparseable = True
            break
    if not unparseable:
        removed_declared = set(old_declared_targets) - set(new_declared_targets)
        added_declared = set(new_declared_targets) - set(old_declared_targets)
        if removed_declared and added_declared:
            removed_alias_targets = set()
            for removed_key in removed_declared:
                removed_targets = old_declared_targets[removed_key]
                if any(target != removed_key for target in removed_targets):
                    removed_alias_targets.update(removed_targets)
            added_alias_targets = set()
            for added_key in added_declared:
                added_targets = new_declared_targets[added_key]
                if any(target != added_key for target in added_targets):
                    added_alias_targets.update(added_targets)
            if (
                removed_alias_targets
                and added_alias_targets
                and added_alias_targets != removed_alias_targets
            ):
                unparseable = True
    new_versionless_only = {
        name for name, values in new_pairs.items() if all(v is None for v in values)
    }
    old_versionless_only = {
        name for name, values in old_pairs.items() if all(v is None for v in values)
    }
    removed_versioned = old_versioned - set(new_pairs)
    if (
        old_versioned
        and removed_versioned
        and (new_versionless_only - set(old_pairs))
    ):
        unparseable = True
    if (
        old_versionless_only - set(new_pairs)
        and set(new_pairs) - set(old_pairs)
    ):
        old_editable = getattr(old_pairs, "editable_provenance", None) or {}
        new_editable = getattr(new_pairs, "editable_provenance", None) or {}
        removed_editable = old_versionless_only - set(new_pairs)
        added_names = set(new_pairs) - set(old_pairs)
        if all(
            name in old_editable for name in removed_editable
        ) and all(name in new_editable for name in added_names):
            old_paths = set().union(
                *(old_editable[name] for name in removed_editable)
            )
            new_paths = set().union(
                *(new_editable[name] for name in added_names)
            )
            if old_paths != new_paths:
                major = True
        else:
            unparseable = True
    for snapshot_key in set(old_edges) & set(new_edges):
        if old_edges[snapshot_key] != new_edges[snapshot_key]:
            if _pnpm_edge_maps_differ_only_patch_tail(
                old_edges[snapshot_key], new_edges[snapshot_key]
            ):
                major = True
            else:
                unparseable = True
    old_edge_groups, old_edge_keys = _edge_groups_by_name(
        old_edges, header_cache=header_cache
    )
    new_edge_groups, new_edge_keys = _edge_groups_by_name(
        new_edges, header_cache=header_cache
    )
    for name in set(old_edge_groups) & set(new_edge_groups):
        if old_edge_keys[name] != new_edge_keys[name]:
            peer_key_edge_present = _pnpm_peer_key_change_edge_present(
                old_edges,
                new_edges,
                old_edge_keys[name],
                new_edge_keys[name],
                header_cache=header_cache,
                peer_cache=peer_cache,
            )
            if (
                old_edge_groups[name] != new_edge_groups[name]
                or peer_key_edge_present
            ) and not _edge_key_sets_explained_by_peer_bump(
                old_edges,
                new_edges,
                old_edge_keys[name],
                new_edge_keys[name],
                header_cache=header_cache,
                peer_cache=peer_cache,
            ):
                unparseable = True
                break
    if not unparseable:
        old_identity_snapshots = _edge_identity_snapshots(
            old_edges,
            header_cache=header_cache,
            suffix_cache=suffix_cache,
        )
        new_identity_snapshots = _edge_identity_snapshots(
            new_edges,
            header_cache=header_cache,
            suffix_cache=suffix_cache,
        )
        for identity in set(old_identity_snapshots) & set(
            new_identity_snapshots
        ):
            old_entries = old_identity_snapshots[identity]
            new_entries = new_identity_snapshots[identity]
            old_union: dict[str, set[str]] = {}
            for _sort_key, edge_map in old_entries:
                for dependency, version in edge_map.items():
                    old_union.setdefault(dependency, set()).add(version)
            new_union: dict[str, set[str]] = {}
            for _sort_key, edge_map in new_entries:
                for dependency, version in edge_map.items():
                    new_union.setdefault(dependency, set()).add(version)
            if old_union != new_union:
                if _pnpm_edge_sets_differ_only_patch_tail(
                    old_union, new_union
                ):
                    major = True
                else:
                    unparseable = True
                    break
            if len(old_entries) == len(new_entries):
                for (_old_sort, old_map), (_new_sort, new_map) in zip(
                    old_entries, new_entries
                ):
                    if old_map != new_map:
                        if _pnpm_edge_maps_differ_only_patch_tail(
                            old_map, new_map
                        ):
                            major = True
                        else:
                            unparseable = True
                            break
                if unparseable:
                    break
        old_name_snapshots = _edge_name_snapshots(
            old_edges, header_cache=header_cache
        )
        new_name_snapshots = _edge_name_snapshots(
            new_edges, header_cache=header_cache
        )
        for name in set(old_name_snapshots) & set(new_name_snapshots):
            old_entries = old_name_snapshots[name]
            new_entries = new_name_snapshots[name]
            old_identities = {
                _edge_snapshot_identity(
                    sort_key[1],
                    header_cache=header_cache,
                    suffix_cache=suffix_cache,
                )
                for sort_key, _edge_map in old_entries
            }
            new_identities = {
                _edge_snapshot_identity(
                    sort_key[1],
                    header_cache=header_cache,
                    suffix_cache=suffix_cache,
                )
                for sort_key, _edge_map in new_entries
            }
            if old_identities == new_identities:
                continue
            if len(old_entries) != len(new_entries):
                continue
            for (_old_sort, old_map), (_new_sort, new_map) in zip(
                old_entries, new_entries
            ):
                if old_map != new_map and not _pnpm_peer_bump_edges_match(
                    _old_sort[1],
                    _new_sort[1],
                    old_map,
                    new_map,
                    header_cache=header_cache,
                    peer_cache=peer_cache,
                ):
                    unparseable = True
                    break
            if unparseable:
                break
    if strict_identity:
        old_only = old_versioned - new_versioned
        new_only = new_versioned - old_versioned
        if old_only and new_only:
            unparseable = True
    return major, unparseable


def _parse_editable_requirement(text: str):
    """Versionless pair for an editable requirement line, or None if not editable."""
    value = _editable_requirement_target(text)
    if value is None:
        return None
    name = _derive_requirement_name(value)
    if name is None:
        return [], False
    return [(name, None)], True


def _parse_requirement_item(item: str):
    if not isinstance(item, str):
        return [], False
    text = item.strip()
    if not text:
        return [], True
    text = _strip_requirement_comment(text)
    if not text:
        return [], True
    include_target = _parse_requirement_include_line(text)
    if include_target is not None:
        return [], False
    if ";" in text:
        requirement_text, marker_tail = text.split(";", 1)
        if not _requirement_marker_tail_ok(marker_tail):
            return [], False
        text = requirement_text.strip()
    if not text:
        return [], True
    editable = _parse_editable_requirement(text)
    if editable is not None:
        return editable
    if text in ("-e", "--editable"):
        return [], False
    if text.startswith("-"):
        return [], False
    text, inline_options_ok = _split_requirement_trailing_options(text)
    if not inline_options_ok:
        return [], False
    match = _REQ_URL_RE.match(text)
    if match:
        name = _python_dist_name(match.group(1))
        if _is_direct_url_payload(match.group("payload")):
            return [(name, None)], True
        return [], False
    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*):", text)
    if scheme_match and (
        scheme_match.group(1).lower() in _REQ_DIRECT_URL_SCHEMES
        or scheme_match.group(1).lower() in ("git", "hg", "svn", "bzr")
    ):
        name = _derive_requirement_name(text)
        if name is None:
            return [], False
        return [(name, None)], True
    match = _REQ_SPEC_RE.match(text)
    if match is None:
        return [], False
    name = _python_dist_name(match.group(1))
    ok, version = _requirement_spec_version(match.group(2))
    if not ok:
        return [], False
    return [(name, version)], True


def _npm_override_identity(raw_key: str) -> str:
    text = raw_key.strip().lower()
    if ">" in text:
        text = text.rsplit(">", 1)[-1].strip()
    if text.startswith("**/"):
        text = text[3:]
    if text.startswith("@"):
        slash = text.find("/")
        at = text.find("@", slash + 1 if slash != -1 else 1)
        if at != -1:
            text = text[:at]
        return text.strip()
    if "@" in text:
        text = text.split("@", 1)[0]
    if "/" in text:
        text = text.rsplit("/", 1)[-1]
    return text.strip()


def _npm_dollar_reference(spec) -> bool:
    return (
        isinstance(spec, str)
        and re.match(r"^\$[A-Za-z0-9_.@/\-]+$", spec.strip()) is not None
    )


def _prune_empty_source_table(value):
    """Drop empty dict sub-tables at any depth; keep scalars and lists."""
    if not isinstance(value, dict):
        return value
    pruned = {}
    for key, item in value.items():
        if isinstance(item, dict):
            cleaned = _prune_empty_source_table(item)
            if cleaned:
                pruned[key] = cleaned
        else:
            pruned[key] = item
    return pruned


def _canonical_source_table_json(value) -> str:
    """Canonical JSON for a manifest source table; stable key order."""
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        )
    except (ValueError, RecursionError):
        return _inline_constraint_fallback_token(value)


def _record_source_table(pairs, key: str, raw) -> None:
    """Record a pruned canonical source table; an empty table records nothing."""
    if not isinstance(raw, dict):
        return
    try:
        pruned = _prune_empty_source_table(raw)
    except RecursionError:
        pairs.source_tables[key] = _inline_constraint_fallback_token(raw)
        return
    if pruned:
        pairs.source_tables[key] = _canonical_source_table_json(pruned)


def _parse_npm_content(text: str):
    text = _strip_manifest_bom(text)
    try:
        doc = json.loads(text)
    except (json.JSONDecodeError, RecursionError, ValueError):
        return {}, True
    if not isinstance(doc, dict):
        return {}, True
    pairs = _DependencyPairs()
    bad = False

    def add_dep(name, spec, *, declared=False, override_for=None):
        nonlocal bad
        if not isinstance(name, str) or not name.strip() or not isinstance(spec, str):
            bad = True
            return
        ok, version = _version_from_spec(spec)
        if not ok:
            bad = True
            return
        alias_target = _npm_alias_target(spec)
        real_name = alias_target or name.strip().lower()
        pairs.setdefault(real_name, []).append(version)
        if declared:
            declared_key = name.strip().lower()
            pairs.declared_targets.setdefault(declared_key, set()).add(
                real_name
            )
        elif override_for is not None:
            matched_declared = set()
            if override_for in pairs.declared_targets:
                matched_declared.add(override_for)
            for declared_key, targets in pairs.declared_targets.items():
                if override_for in targets:
                    matched_declared.add(declared_key)
            for declared_key in matched_declared:
                pairs.declared_targets[declared_key].add(real_name)
        source = _manifest_url_source(spec)
        if source:
            pairs.record_source(real_name, version, source)
        elif alias_target is not None:
            # Alias source identity is the target name, not the pinned
            # version, so a same-name versionless->versioned pin stays clean.
            pairs.record_source(real_name, version, f"npm:{alias_target}")

    def resolve_pairs_key(name):
        targets = pairs.declared_targets.get(name)
        if targets:
            if name in targets and pairs.get(name) is not None:
                return name
            for candidate in sorted(targets):
                if pairs.get(candidate) is not None:
                    return candidate
            return sorted(targets)[0]
        return name

    def record_versionless_override_link(target_key, ref_name):
        ref_key = resolve_pairs_key(ref_name)
        ref_versions = sorted(
            {
                value
                for value in (pairs.get(ref_key) or [])
                if value is not None
            },
            key=_version_key,
        )
        ref_sources = sorted(
            set(
                _alias_self_free_sources(
                    ref_key, pairs.provenance.get(ref_key, {})
                ).get(None, ())
            )
        )
        if ref_versions:
            descriptor = ("versions", tuple(ref_versions))
        elif ref_sources:
            descriptor = ("sources", tuple(ref_sources))
        else:
            descriptor = ("unresolved", ref_name)
        pairs.override_links.setdefault(target_key, set()).add(descriptor)

    def resolve_dollar_ref_versions(ref_name):
        ref_key = resolve_pairs_key(ref_name)
        versions = [
            value
            for value in (pairs.get(ref_key) or [])
            if value is not None
        ]
        if versions:
            return sorted(set(versions), key=_version_key)
        tables = [doc.get(section) for section in _NPM_DEP_SECTIONS]
        overrides = doc.get("overrides")
        if isinstance(overrides, dict):
            tables.append(overrides)
        pnpm = doc.get("pnpm")
        if isinstance(pnpm, dict) and isinstance(pnpm.get("overrides"), dict):
            tables.append(pnpm["overrides"])
        resolutions = doc.get("resolutions")
        if isinstance(resolutions, dict):
            tables.append(resolutions)
        found = set()
        for table in tables:
            if not isinstance(table, dict):
                continue
            for raw_key, raw_value in table.items():
                if not isinstance(raw_key, str) or not isinstance(raw_value, str):
                    continue
                if _npm_dollar_reference(raw_value):
                    continue
                if _npm_override_identity(raw_key) != ref_name:
                    continue
                ok, version = _version_from_spec(raw_value)
                if ok and version is not None:
                    found.add(version)
        return sorted(found, key=_version_key)

    def add_dollar_ref(name, value):
        ref_name = value.strip()[1:].lower()
        target_key = resolve_pairs_key(name)
        existing = pairs.get(target_key)
        has_versioned = bool(existing) and any(
            version is not None for version in existing
        )
        if ref_name == name:
            # A one-sided self-reference on an already-versioned dependency
            # is a no-op for the version map, not a protocol switch.
            if has_versioned:
                return
            pairs.setdefault(target_key, []).append(None)
            return
        if has_versioned:
            resolved = resolve_dollar_ref_versions(ref_name)
            if resolved:
                pairs.override_refs.setdefault(target_key, set()).update(
                    resolved
                )
                return
            # Unresolvable reference on a versioned dependency stays
            # fail-closed as a versionless entry on the referenced pair.
            pairs.setdefault(target_key, []).append(None)
            return
        if name in pairs.declared_targets:
            record_versionless_override_link(target_key, ref_name)
            return
        # A legacy override-only reference (no direct dependency) stays
        # versionless.
        pairs.setdefault(target_key, []).append(None)

    def add_overrides(table, parent=None, *, top_level=True):
        nonlocal bad
        if not isinstance(table, dict):
            bad = True
            return
        for raw_key, value in table.items():
            if not isinstance(raw_key, str):
                bad = True
                continue
            key = raw_key.strip()
            if key == ".":
                if parent is not None and isinstance(value, str):
                    if _npm_dollar_reference(value):
                        add_dollar_ref(parent, value)
                    else:
                        add_dep(parent, value, override_for=parent)
                else:
                    bad = True
                continue
            name = _npm_override_identity(key)
            if not name:
                bad = True
                continue
            if isinstance(value, str):
                if _npm_dollar_reference(value):
                    add_dollar_ref(name, value)
                else:
                    add_dep(
                        name,
                        value,
                        override_for=name if top_level else None,
                    )
            elif isinstance(value, dict):
                add_overrides(value, parent=name, top_level=False)
            else:
                bad = True

    for section in _NPM_DEP_SECTIONS:
        if section not in doc:
            continue
        table = doc.get(section)
        if not isinstance(table, dict):
            bad = True
            continue
        for name, spec in table.items():
            if not isinstance(name, str) or not isinstance(spec, str):
                bad = True
                continue
            add_dep(name, spec, declared=True)
    if "overrides" in doc:
        add_overrides(doc.get("overrides"))
    if "resolutions" in doc:
        table = doc.get("resolutions")
        if not isinstance(table, dict):
            bad = True
        else:
            for raw_key, value in table.items():
                if not isinstance(raw_key, str) or not isinstance(value, str):
                    bad = True
                    continue
                name = _npm_override_identity(raw_key)
                if not name:
                    bad = True
                    continue
                if _npm_dollar_reference(value):
                    add_dollar_ref(name, value)
                else:
                    add_dep(name, value, override_for=name)
    pnpm = doc.get("pnpm")
    if pnpm is not None:
        if not isinstance(pnpm, dict):
            bad = True
        elif "overrides" in pnpm:
            add_overrides(pnpm.get("overrides"))
    for section in _NPM_DEP_LIST_SECTIONS:
        if section not in doc:
            continue
        table = doc.get(section)
        if isinstance(table, list):
            if any(not isinstance(item, str) for item in table):
                bad = True
        elif not isinstance(table, bool) and table is not None:
            bad = True
    _record_source_table(pairs, "npm.overrides", doc.get("overrides"))
    _record_source_table(pairs, "npm.resolutions", doc.get("resolutions"))
    _record_source_table(
        pairs,
        "npm.pnpmOverrides",
        pnpm.get("overrides") if isinstance(pnpm, dict) else None,
    )
    platform = {}
    for field in ("os", "cpu"):
        if field not in doc:
            continue
        value = doc.get(field)
        if not isinstance(value, list) or any(
            not isinstance(item, str) or not item.strip() for item in value
        ):
            bad = True
            continue
        platform[field] = value
    if platform:
        pairs.source_tables["npm.platform"] = _canonical_source_table_json(
            platform
        )
    return pairs, bad


def _npm_lock_path_key(value: str) -> str:
    text = value.strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.strip("/")


def _npm_lock_path_is_canonical(value: str) -> bool:
    """True when a package-lock path key is a canonical posix path.

    Rejects ``.``/empty segments, backslashes, leading or trailing slashes,
    non-normalized parent segments, non-lowercase ``node_modules`` markers and
    uppercase package names under every ``node_modules`` segment. Leading
    parent-relative ``..`` segments are data-only lock paths and allowed.
    """
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or "\\" in text or text.startswith("/") or text.endswith("/"):
        return False
    if text != posixpath.normpath(text):
        return False
    segments = text.split("/")
    if any(segment in ("", ".") for segment in segments):
        return False
    if all(segment == ".." for segment in segments):
        return False
    for segment in segments:
        if segment.lower() == "node_modules" and segment != "node_modules":
            return False
    for index, segment in enumerate(segments):
        if segment != "node_modules":
            continue
        remainder = segments[index + 1 :]
        if not remainder:
            return False
        if remainder[0].startswith("@"):
            if len(remainder) < 2:
                return False
            name_segments = remainder[:2]
            if name_segments[1] == "node_modules":
                return False
        else:
            name_segments = remainder[:1]
        if any(part != part.lower() for part in name_segments):
            return False
    return True


def _npm_alias_target(spec) -> str | None:
    if not isinstance(spec, str):
        return None
    text = spec.strip()
    if not text.lower().startswith("npm:"):
        return None
    rest = _strip_peer_parentheticals(text[4:]).strip()
    if not rest:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.-]+)?", rest):
        return None
    if rest.startswith("@"):
        slash = rest.find("/")
        if slash == -1:
            return None
        at = rest.find("@", slash + 1)
        name = rest if at == -1 else rest[:at]
    else:
        at = rest.find("@")
        name = rest if at == -1 else rest[:at]
    name = name.strip().lower()
    return name or None


def _npm_dep_alias_map(entry) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(entry, dict):
        return out
    for section in _NPM_DEP_SECTIONS:
        table = entry.get(section)
        if not isinstance(table, dict):
            continue
        for key, spec in table.items():
            if not isinstance(key, str) or not key.strip():
                continue
            target = _npm_alias_target(spec)
            if target is not None:
                out[key.strip().lower()] = target
    return out


def _npm_parent_path(path_key: str) -> str:
    if "/node_modules/" in path_key:
        return path_key.rsplit("/node_modules/", 1)[0]
    if path_key.startswith("node_modules/"):
        return ""
    return ""


def _npm_dep_alias_maps(table: dict) -> dict[str, dict[str, str]]:
    maps: dict[str, dict[str, str]] = {"": _npm_dep_alias_map(table.get(""))}
    for path, entry in table.items():
        if isinstance(path, str) and isinstance(entry, dict):
            maps[_npm_lock_path_key(path)] = _npm_dep_alias_map(entry)
    return maps


def _npm_dep_alias_index(
    alias_maps: dict[str, dict[str, str]]
) -> dict[str, dict[str, set[str]]]:
    index: dict[str, dict[str, set[str]]] = {}
    for map_key, alias_map in alias_maps.items():
        for alias_name, target in alias_map.items():
            index.setdefault(alias_name, {}).setdefault(target, set()).add(
                map_key
            )
    return index


def _npm_alias_evidence(
    alias_index,
    path_key: str,
    path_name: str,
    entry_name: str,
    *,
    allow_root: bool,
) -> bool:
    map_keys = alias_index.get(path_name, {}).get(entry_name)
    if not map_keys:
        return False
    for declaring_key in map_keys:
        if declaring_key == path_key:
            continue
        if not allow_root and declaring_key == "":
            continue
        return True
    return False


def _npm_link_entries(table: dict) -> dict[str, str]:
    entries: dict[str, str] = {}
    for path, entry in table.items():
        if not isinstance(path, str) or not isinstance(entry, dict):
            continue
        if entry.get("link") is True:
            resolved = entry.get("resolved")
            target = (
                _npm_lock_path_key(resolved)
                if isinstance(resolved, str)
                else ""
            )
            entries[_npm_lock_path_key(path)] = target
    return entries


def _npm_versioned_paths(table: dict) -> set[str]:
    paths: set[str] = set()
    for path, entry in table.items():
        if not isinstance(path, str) or not path or not isinstance(entry, dict):
            continue
        if entry.get("link") is True:
            continue
        if isinstance(entry.get("version"), str):
            paths.add(_npm_lock_path_key(path))
    return paths


def _npm_lock_prior_context(text):
    """Alias maps, link targets/entries and versioned paths from old lock."""
    try:
        doc = json.loads(text)
    except (json.JSONDecodeError, RecursionError, TypeError, ValueError):
        return {}, set(), {}, set()
    if not isinstance(doc, dict) or not isinstance(doc.get("packages"), dict):
        return {}, set(), {}, set()
    table = doc["packages"]
    link_entries = _npm_link_entries(table)
    link_targets = {target for target in link_entries.values() if target}
    return (
        _npm_dep_alias_maps(table),
        link_targets,
        link_entries,
        _npm_versioned_paths(table),
    )


def _parse_npm_lock_content(text: str, *, prior=None):
    text = _strip_manifest_bom(text)
    try:
        doc = json.loads(text)
    except (json.JSONDecodeError, RecursionError, ValueError):
        return {}, True
    if not isinstance(doc, dict):
        return {}, True
    pairs: dict[str, list[str | None]] = _DependencyPairs()
    bad = False
    lock_version = doc.get("lockfileVersion")
    has_packages = "packages" in doc
    has_dependencies = "dependencies" in doc
    if (
        not isinstance(lock_version, int)
        or isinstance(lock_version, bool)
        or lock_version not in (1, 2, 3)
    ):
        bad = True
        lock_version = None
    else:
        if lock_version == 1 and (has_packages or not has_dependencies):
            bad = True
        if lock_version == 2 and not (has_packages and has_dependencies):
            bad = True
        if lock_version >= 3 and (not has_packages or doc.get("dependencies")):
            bad = True
    packages_pairs = _DependencyPairs()
    dependencies_pairs = _DependencyPairs()
    dependencies_protocol_sources: dict[str, list[str]] = {}
    current_link_entries: dict[str, str] = {}
    prior_link_entries: dict[str, str] = {}
    if has_packages:
        table = doc.get("packages")
        if not isinstance(table, dict):
            return {}, True
        current_link_entries = _npm_link_entries(table)
        current_link_targets = {
            target for target in current_link_entries.values() if target
        }
        current_versioned_paths = _npm_versioned_paths(table)
        current_versioned_names = {
            _npm_lock_package_name(path) for path in current_versioned_paths
        }
        current_alias_maps = _npm_dep_alias_maps(table)
        current_alias_index = _npm_dep_alias_index(current_alias_maps)
        if prior is None:
            prior_alias_maps = current_alias_maps
            prior_link_targets = current_link_targets
            prior_link_entries = current_link_entries
            prior_versioned_paths = current_versioned_paths
        elif len(prior) == 2:
            prior_alias_maps, prior_link_targets = prior
            prior_versioned_paths = set()
        else:
            (
                prior_alias_maps,
                prior_link_targets,
                prior_link_entries,
                prior_versioned_paths,
            ) = prior
        prior_alias_index = _npm_dep_alias_index(prior_alias_maps)
        prior_versioned_names = {
            _npm_lock_package_name(path) for path in prior_versioned_paths
        }
        for path, entry in table.items():
            if not isinstance(path, str) or not isinstance(entry, dict):
                bad = True
                continue
            if path == "":
                continue
            if not _npm_lock_path_is_canonical(path):
                bad = True
                continue
            path_key = _npm_lock_path_key(path)
            path_segments = path_key.split("/") if path_key else []
            path_name = _npm_lock_package_name(path)
            if entry.get("link") is True:
                resolved = entry.get("resolved")
                target_key = (
                    _npm_lock_path_key(resolved)
                    if isinstance(resolved, str)
                    else ""
                )
                if not target_key or target_key not in prior_link_targets:
                    bad = True
                if path_key in prior_link_entries:
                    if prior_link_entries[path_key] != target_key:
                        bad = True
                elif path_key in prior_versioned_paths:
                    # A newly added link entry replacing a versioned package.
                    bad = True
                elif (
                    path_name
                    and path_name in prior_versioned_names
                    and path_name not in current_versioned_names
                ):
                    # A nested or renamed link path replacing the versioned
                    # package of that name.
                    bad = True
            if path_key in current_link_targets and "node_modules" not in path_segments:
                if path_key in prior_link_targets:
                    continue
                # A newly added link target is not trusted as a workspace skip.
                bad = True
            if not path_name:
                bad = True
                continue
            entry_name = entry.get("name")
            if "name" in entry and (
                not isinstance(entry_name, str) or not entry_name.strip()
            ):
                bad = True
                entry_name = None
            if isinstance(entry_name, str) and entry_name.strip():
                entry_name_norm = entry_name.strip().lower()
                if entry_name_norm == path_name:
                    name = path_name
                else:
                    allow_root = _npm_parent_path(path_key) == ""
                    if _npm_alias_evidence(
                        current_alias_index,
                        path_key,
                        path_name,
                        entry_name_norm,
                        allow_root=allow_root,
                    ) and _npm_alias_evidence(
                        prior_alias_index,
                        path_key,
                        path_name,
                        entry_name_norm,
                        allow_root=allow_root,
                    ):
                        name = entry_name_norm
                    else:
                        bad = True
                        name = path_name
            else:
                name = path_name
            if "version" not in entry:
                if entry.get("link") is True:
                    continue
                if path_key in current_link_targets and "node_modules" not in path_segments:
                    continue
                bad = True
                continue
            version = entry.get("version")
            if not isinstance(version, str):
                bad = True
                continue
            ok, parsed = _version_from_spec(version)
            if not ok or parsed is None:
                bad = True
                continue
            packages_pairs.setdefault(name, []).append(parsed)
            package_edge_map: dict[str, set[str]] = {}
            package_edges_valid = True
            for edge_field in (
                "dependencies",
                "optionalDependencies",
                "peerDependencies",
            ):
                if edge_field not in entry:
                    continue
                raw_edges = entry.get(edge_field)
                if not isinstance(raw_edges, dict):
                    bad = True
                    package_edges_valid = False
                    continue
                for edge_name, edge_spec in raw_edges.items():
                    if (
                        not isinstance(edge_name, str)
                        or not edge_name.strip()
                        or not isinstance(edge_spec, str)
                        or not edge_spec.strip()
                    ):
                        bad = True
                        package_edges_valid = False
                        continue
                    package_edge_map.setdefault(
                        edge_name.strip().lower(), set()
                    ).add(edge_spec.strip())
            if package_edges_valid:
                packages_pairs.record_package(name, parsed)
                for dependency, constraints in package_edge_map.items():
                    for constraint in constraints:
                        packages_pairs.record_package_edge(
                            name, parsed, dependency, constraint
                        )
            resolved = entry.get("resolved")
            if resolved is not None and not isinstance(resolved, str):
                bad = True
            elif isinstance(resolved, str):
                packages_pairs.record_source(
                    name, parsed, _canonical_lock_source(resolved)
                )
            integrity = entry.get("integrity")
            if integrity is not None and not isinstance(integrity, str):
                bad = True
            elif isinstance(integrity, str):
                if not integrity.strip():
                    bad = True
                else:
                    packages_pairs.record_hash(name, parsed, integrity.strip())
    elif prior is not None and len(prior) >= 3:
        prior_link_entries = prior[2]
    for prior_path, prior_target in prior_link_entries.items():
        if current_link_entries.get(prior_path) != prior_target:
            bad = True
    if has_dependencies:
        root = doc.get("dependencies")
        if not isinstance(root, dict):
            return {}, True

        def walk(node):
            nonlocal bad
            if not isinstance(node, dict):
                bad = True
                return
            for name, entry in node.items():
                if not isinstance(name, str) or not isinstance(entry, dict):
                    bad = True
                    continue
                requires_edges: list[tuple[str, str]] = []
                if "requires" in entry:
                    requires = entry.get("requires")
                    if not isinstance(requires, dict):
                        bad = True
                    else:
                        for dep_name, spec in requires.items():
                            if (
                                not isinstance(dep_name, str)
                                or not dep_name.strip()
                                or not isinstance(spec, str)
                                or not spec.strip()
                            ):
                                bad = True
                                continue
                            requires_edges.append(
                                (dep_name.strip().lower(), spec.strip())
                            )
                if "version" not in entry:
                    bad = True
                else:
                    version = entry.get("version")
                    if not isinstance(version, str):
                        bad = True
                    else:
                        ok, parsed = _version_from_spec(version)
                        if not ok:
                            bad = True
                        elif parsed is None and not (
                            _npm_alias_target(version) is not None
                            or version.strip().lower().startswith(
                                _SPEC_PROTOCOL_PREFIXES
                            )
                        ):
                            bad = True
                        else:
                            pair_name = (
                                _npm_alias_target(version) or name.lower()
                            )
                            dependencies_pairs.setdefault(
                                pair_name, []
                            ).append(parsed)
                            edge_version = (
                                parsed
                                if parsed is not None
                                else version.strip()
                            )
                            dependencies_pairs.record_package(
                                pair_name, edge_version
                            )
                            for dependency, constraint in requires_edges:
                                dependencies_pairs.record_package_edge(
                                    pair_name,
                                    edge_version,
                                    dependency,
                                    constraint,
                                )
                            resolved = entry.get("resolved")
                            if resolved is not None and not isinstance(
                                resolved, str
                            ):
                                bad = True
                            elif isinstance(resolved, str):
                                dependencies_pairs.record_source(
                                    pair_name,
                                    parsed,
                                    _canonical_lock_source(resolved),
                                )
                            integrity = entry.get("integrity")
                            if integrity is not None and not isinstance(
                                integrity, str
                            ):
                                bad = True
                            elif isinstance(integrity, str):
                                if not integrity.strip():
                                    bad = True
                                else:
                                    dependencies_pairs.record_hash(
                                        pair_name,
                                        parsed,
                                        integrity.strip(),
                                    )
                            if parsed is None and version.strip().lower().startswith(
                                _SPEC_PROTOCOL_PREFIXES
                            ):
                                protocol_source = _canonical_lock_source(version)
                                if protocol_source:
                                    bucket = dependencies_protocol_sources.setdefault(
                                        pair_name, []
                                    )
                                    if protocol_source not in bucket:
                                        bucket.append(protocol_source)
                                    dependencies_pairs.record_source(
                                        pair_name, None, protocol_source
                                    )
                            elif parsed is None and _npm_alias_target(
                                version
                            ) is not None:
                                alias_source = _canonical_lock_source(version)
                                if alias_source:
                                    dependencies_pairs.record_source(
                                        pair_name, None, alias_source
                                    )
                if "dependencies" in entry:
                    walk(entry.get("dependencies"))

        walk(root)
    if has_packages and has_dependencies:
        legacy_sources = {
            legacy_name: sorted(set(legacy_versions.get(None, ())))
            for legacy_name, legacy_versions in dependencies_pairs.provenance.items()
            if legacy_versions.get(None)
        }
        merged = _DependencyPairs(
            {name: list(values) for name, values in packages_pairs.items()}
        )
        merged.copy_sources(packages_pairs)
        for (edge_package, edge_version), edge_map in (
            packages_pairs.package_edges.items()
        ):
            merged.record_package(edge_package, edge_version)
            for dependency, constraints in edge_map.items():
                for constraint in constraints:
                    merged.record_package_edge(
                        edge_package, edge_version, dependency, constraint
                    )
        for (edge_package, edge_version), edge_map in (
            dependencies_pairs.package_edges.items()
        ):
            merged.record_package(edge_package, edge_version)
            for dependency, constraints in edge_map.items():
                for constraint in constraints:
                    merged.record_package_edge(
                        edge_package, edge_version, dependency, constraint
                    )
        for hash_name, hash_versions in dependencies_pairs.hashes.items():
            for version_key, hash_values in hash_versions.items():
                for digest in hash_values:
                    merged.record_hash(hash_name, version_key, digest)
        for name, values in dependencies_pairs.items():
            legacy_protocol = dependencies_protocol_sources.get(name, [])
            suppress_protocol_none = False
            if name in packages_pairs:
                legacy_versions = [
                    value for value in values if value is not None
                ]
                if legacy_versions and set(packages_pairs[name]) != set(
                    legacy_versions
                ):
                    bad = True
                existing = merged.setdefault(name, [])
                package_sources = [
                    source
                    for source_values in packages_pairs.provenance.get(
                        name, {}
                    ).values()
                    for source in source_values
                ]
                # The v2 legacy protocol entry duplicates the packages
                # entry's provenance; drop its None sentinel only when the
                # canonical sources match, so a v2-v3 regeneration stays
                # clean while a genuine protocol switch still flags.
                suppress_protocol_none = bool(legacy_protocol) and all(
                    any(
                        _npm_lock_source_matches(source, package_source)
                        for package_source in package_sources
                    )
                    for source in legacy_protocol
                )
                for version in values:
                    if version is None and suppress_protocol_none:
                        continue
                    if version not in existing:
                        existing.append(version)
            else:
                merged[name] = list(values)
            for version_key, source_values in dependencies_pairs.provenance.get(
                name, {}
            ).items():
                if version_key is None and suppress_protocol_none:
                    continue
                for source in source_values:
                    merged.record_source(name, version_key, source)
        merged.npm_legacy_sources = legacy_sources
        pairs = merged
    elif has_packages:
        pairs = packages_pairs
    elif has_dependencies:
        pairs = dependencies_pairs
    else:
        if lock_version is None or bad:
            return {}, True
        return {}, False
    return pairs, bad


def _parse_cargo_content(text: str):
    text = _strip_manifest_bom(text)
    try:
        doc = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError, RecursionError):
        return {}, True
    if not isinstance(doc, dict):
        return {}, True
    if not doc:
        return {}, True
    pairs = _DependencyPairs()
    bad = False

    def add_table(table):
        nonlocal bad
        if table is None:
            return
        if not isinstance(table, dict):
            bad = True
            return
        for name, spec in table.items():
            key = _cargo_dep_name(str(name))
            if isinstance(spec, str):
                ok, version = _version_from_spec(spec)
                if not ok:
                    bad = True
                    continue
                pairs.setdefault(key, []).append(version)
            elif isinstance(spec, dict):
                if any(field not in _INLINE_DEP_KEYS for field in spec):
                    bad = True
                source, source_bad = _inline_dep_source(spec)
                if source_bad:
                    bad = True
                if "package" in spec:
                    package_name = spec.get("package")
                    if not isinstance(package_name, str) or not package_name.strip():
                        bad = True
                        continue
                    key = _cargo_dep_name(package_name)
                if "version" in spec:
                    version_spec = spec.get("version")
                    if not isinstance(version_spec, str):
                        bad = True
                        continue
                    ok, version = _version_from_spec(version_spec)
                    if not ok:
                        bad = True
                        continue
                    pairs.setdefault(key, []).append(version)
                    pairs.record_source(key, version, source)
                else:
                    pairs.setdefault(key, []).append(None)
                    pairs.record_source(key, None, source)
            else:
                bad = True

    for table_name in _CARGO_DEP_TABLES:
        if table_name in doc:
            add_table(doc.get(table_name))
    workspace = doc.get("workspace")
    if workspace is not None:
        if not isinstance(workspace, dict):
            bad = True
        else:
            for table_name in _CARGO_DEP_TABLES:
                if table_name in workspace:
                    add_table(workspace.get(table_name))
    target = doc.get("target")
    if target is not None:
        if not isinstance(target, dict):
            bad = True
        else:
            for section in target.values():
                if not isinstance(section, dict):
                    bad = True
                    continue
                for table_name in _CARGO_DEP_TABLES:
                    if table_name in section:
                        add_table(section.get(table_name))
    patch = doc.get("patch")
    if patch is not None:
        if not isinstance(patch, dict):
            bad = True
        else:
            for source in patch.values():
                add_table(source)
    replace = doc.get("replace")
    if replace is not None:
        if not isinstance(replace, dict):
            bad = True
        else:
            for raw_key, spec in replace.items():
                if not isinstance(raw_key, str) or not raw_key.strip():
                    bad = True
                    continue
                key = raw_key.strip()
                has_key_version = False
                key_version = None
                if ":" in key:
                    name, version_text = key.rsplit(":", 1)
                    name = _cargo_dep_name(name)
                    version_text = version_text.strip()
                    ok, version = _version_from_spec(version_text)
                    if not name or not ok or version is None:
                        bad = True
                        continue
                    pairs.setdefault(name, []).append(version)
                    key_version = version
                    has_key_version = True
                else:
                    name = _cargo_dep_name(key)
                if isinstance(spec, str):
                    ok, version = _version_from_spec(spec)
                    if not ok:
                        bad = True
                        continue
                    pairs.setdefault(name, []).append(version)
                elif isinstance(spec, dict):
                    if any(field not in _INLINE_DEP_KEYS for field in spec):
                        bad = True
                    source, source_bad = _inline_dep_source(spec)
                    if source_bad:
                        bad = True
                    if "version" in spec:
                        version_spec = spec.get("version")
                        if not isinstance(version_spec, str):
                            bad = True
                            continue
                        ok, version = _version_from_spec(version_spec)
                        if not ok:
                            bad = True
                            continue
                        pairs.setdefault(name, []).append(version)
                        pairs.record_source(name, version, source)
                    elif not has_key_version:
                        pairs.setdefault(name, []).append(None)
                        pairs.record_source(name, None, source)
                    elif source:
                        pairs.record_source(name, key_version, source)
                else:
                    bad = True
    _record_source_table(pairs, "cargo.patch", doc.get("patch"))
    _record_source_table(pairs, "cargo.replace", doc.get("replace"))
    return pairs, bad


def _cargo_lock_dependency_edge(raw):
    """Normalised (name, constraint) for one Cargo.lock dependency string."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    parts = text.split()
    name = _cargo_dep_name(parts[0])
    if not name or any(char.isspace() for char in name):
        return None
    if len(parts) == 1:
        return name, ""
    ok, parsed_version = _version_from_spec(parts[1])
    if not ok or parsed_version is None:
        return None
    constraint = parsed_version
    if len(parts) == 2:
        return name, constraint
    rest = " ".join(parts[2:])
    if not (rest.startswith("(") and rest.endswith(")")):
        return None
    source_inner = rest[1:-1].strip()
    if not source_inner:
        return None
    canonical_source = _canonical_lock_source(source_inner)
    if canonical_source is None:
        return None
    return name, f"{constraint} ({canonical_source})"


def _parse_cargo_lock_content(text: str):
    text = _strip_manifest_bom(text)
    try:
        doc = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError, RecursionError):
        return {}, True
    if not isinstance(doc, dict):
        return {}, True
    packages = doc.get("package")
    if packages is None:
        if "version" in doc:
            return {}, False
        return {}, True
    if not isinstance(packages, list):
        return {}, True
    pairs = _DependencyPairs()
    bad = False
    for entry in packages:
        if not isinstance(entry, dict):
            bad = True
            continue
        name = entry.get("name")
        version = entry.get("version")
        if not isinstance(name, str) or not name.strip() or not isinstance(version, str):
            bad = True
            continue
        ok, parsed = _version_from_spec(version)
        if not ok or parsed is None:
            bad = True
            continue
        dep_key = _cargo_dep_name(name)
        pairs.setdefault(dep_key, []).append(parsed)
        source = entry.get("source")
        if source is not None and not isinstance(source, str):
            bad = True
        elif isinstance(source, str):
            pairs.record_source(dep_key, parsed, _canonical_lock_source(source))
        checksum = entry.get("checksum")
        if checksum is not None and not isinstance(checksum, str):
            bad = True
        elif isinstance(checksum, str):
            if not checksum.strip():
                bad = True
            else:
                pairs.record_hash(dep_key, parsed, checksum.strip())
        raw_dependencies = entry.get("dependencies")
        if raw_dependencies is not None:
            if not isinstance(raw_dependencies, list):
                bad = True
            else:
                cargo_edges = []
                for raw_edge in raw_dependencies:
                    edge = _cargo_lock_dependency_edge(raw_edge)
                    if edge is None:
                        bad = True
                        continue
                    cargo_edges.append(edge)
                if len(cargo_edges) == len(raw_dependencies):
                    pairs.record_package(dep_key, parsed)
                    for edge_name, edge_constraint in cargo_edges:
                        pairs.record_package_edge(
                            dep_key, parsed, edge_name, edge_constraint
                        )
        else:
            pairs.record_package(dep_key, parsed)
    return pairs, bad


def _lock_header_name(selector: str) -> str | None:
    text = selector.strip()
    if len(text) >= 2 and text[0] in ("'", '"') and text[-1] == text[0]:
        text = text[1:-1].strip()
    if not text:
        return None
    if text.startswith("@"):
        index = text.find("@", 1)
        name = text if index == -1 else text[:index]
    else:
        index = text.find("@")
        name = text if index == -1 else text[:index]
    name = name.strip().lower()
    if not name or any(char.isspace() for char in name):
        return None
    return name


_YARN_BERRY_PEER_SUFFIX_RE = re.compile(r"\([^()]*@[^()]*\)$")
_YARN_BERRY_QUERY_RE = re.compile(
    r"::(?:[A-Za-z][A-Za-z0-9_-]*=[^&]*(?:&[A-Za-z][A-Za-z0-9_-]*=[^&]*)*)$"
)


def _yarn_resolution_parts(value: str):
    text = value.strip()
    if text.startswith("@"):
        slash = text.find("/")
        sep = text.find("@", slash + 1) if slash != -1 else -1
    else:
        sep = text.find("@")
    if sep <= 0 or sep == len(text) - 1:
        return None, None
    return text[:sep], text[sep + 1 :]


def _normalize_yarn_locator(reference: str) -> str:
    ref = _YARN_BERRY_QUERY_RE.sub("", reference)
    while ref.startswith("virtual:"):
        hash_sep = ref.find("#")
        if hash_sep == -1:
            break
        ref = ref[hash_sep + 1 :]
    while True:
        stripped = _YARN_BERRY_PEER_SUFFIX_RE.sub("", ref)
        if stripped == ref:
            break
        ref = stripped
    if ref.startswith("patch:"):
        body = ref[len("patch:") :]
        if "#" in body:
            inner_encoded, patch_path = body.split("#", 1)
        else:
            inner_encoded, patch_path = body, ""
        inner = unquote(inner_encoded)
        inner_name, inner_ref = _yarn_resolution_parts(inner)
        if inner_name is not None:
            inner_identity = inner_name + "@" + _normalize_yarn_locator(inner_ref)
        else:
            inner_identity = _normalize_yarn_locator(inner)
        ref = f"patch:{inner_identity}"
        if patch_path:
            ref += f"#{patch_path}"
    return ref


def _yarn_berry_source(value: str) -> str | None:
    name, ref = _yarn_resolution_parts(value)
    if name is None:
        return _canonical_lock_source(value)
    normalized = _normalize_yarn_locator(ref)
    return _canonical_lock_source(f"{name}@{normalized}")


def _yarn_quoted_hash_closed(raw_value: str) -> bool:
    """True unless a hash value starts with a quote that is not one token."""
    if not raw_value or raw_value[0] not in ("'", '"'):
        return True
    quote = raw_value[0]
    index = 1
    length = len(raw_value)
    while index < length:
        char = raw_value[index]
        if quote == '"' and char == "\\":
            index += 2
            continue
        if char == quote:
            if (
                quote == "'"
                and index + 1 < length
                and raw_value[index + 1] == "'"
            ):
                index += 2
                continue
            return index == length - 1
        index += 1
    return False


_YARN_DEP_SECTIONS = (
    "dependencies",
    "optionalDependencies",
    "peerDependencies",
)


def _yarn_dependency_edge(line: str):
    """Normalised (name, constraint) for one yarn lockfile dependency line."""
    text = line.strip()
    if not text:
        return None
    if text[0] in ("'", '"'):
        name, rest = _yaml_quoted_parts(text)
        if name is None:
            return None
        name = name.strip().lower()
        rest = rest.lstrip()
        if rest.startswith(":"):
            rest = rest[1:]
        value_raw = rest.strip()
    else:
        match = re.match(r"^([^\s:]+)(.*)$", text)
        if match is None:
            return None
        name = match.group(1).strip().lower()
        rest = match.group(2).lstrip()
        if rest.startswith(":"):
            rest = rest[1:]
        value_raw = rest.strip()
    if not name or any(char.isspace() for char in name):
        return None
    constraint = _strip_pnpm_quotes(value_raw).strip() if value_raw else ""
    if not constraint:
        return None
    return name, constraint


def _parse_yarn_content(text: str):
    text = _strip_manifest_bom(text)
    pairs = _DependencyPairs()
    bad = "\ufeff" in text
    state = {
        "name": None,
        "version": None,
        "saw_version": False,
        "resolved": None,
        "saw_resolved": False,
        "berry_resolution": False,
        "hashes": [],
        "edges": [],
        "edges_valid": True,
        "indent": 0,
    }
    header_indent = None
    metadata_indent = None
    nested_indent = None
    nested_child_indent = None
    nested_section = None

    def finish():
        nonlocal bad
        if state["name"] is not None:
            if not state["saw_version"] or state["version"] is None:
                bad = True
            else:
                pairs.setdefault(state["name"], []).append(state["version"])
                if state["resolved"]:
                    source = (
                        _yarn_berry_source(state["resolved"])
                        if state["berry_resolution"]
                        else _canonical_lock_source(state["resolved"])
                    )
                    pairs.record_source(
                        state["name"],
                        state["version"],
                        source,
                    )
                for digest in state["hashes"]:
                    pairs.record_hash(
                        state["name"], state["version"], digest
                    )
                if state["edges_valid"]:
                    pairs.record_package(state["name"], state["version"])
                    for edge_name, edge_constraint in state["edges"]:
                        pairs.record_package_edge(
                            state["name"],
                            state["version"],
                            edge_name,
                            edge_constraint,
                        )
        state["name"] = None
        state["version"] = None
        state["saw_version"] = False
        state["resolved"] = None
        state["saw_resolved"] = False
        state["berry_resolution"] = False
        state["hashes"] = []
        state["edges"] = []
        state["edges_valid"] = True

    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        leading = raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        indent_invalid = len(leading) != indent
        if indent_invalid:
            bad = True
        stripped = raw_line.strip()
        if metadata_indent is not None:
            if indent_invalid or indent > metadata_indent:
                continue
            metadata_indent = None
        if nested_indent is not None:
            if indent_invalid:
                continue
            if indent > nested_indent:
                if indent == nested_indent + 2:
                    if nested_section in _YARN_DEP_SECTIONS:
                        edge = _yarn_dependency_edge(stripped)
                        if edge is None:
                            bad = True
                            state["edges_valid"] = False
                        else:
                            state["edges"].append(edge)
                        nested_child_indent = None
                        continue
                    nested_child_indent = (
                        indent if stripped.endswith(":") else None
                    )
                    continue
                if (
                    nested_child_indent is not None
                    and indent == nested_child_indent + 2
                ):
                    continue
                bad = True
                continue
            nested_indent = None
            nested_child_indent = None
            nested_section = None
        if stripped in ("integrity:", "checksum:"):
            bad = True
            continue
        if stripped.endswith(":"):
            header = stripped[:-1].strip()
            if header == "__metadata" or header.startswith("__metadata"):
                finish()
                metadata_indent = indent
                continue
            is_nested = header in (
                "dependencies",
                "optionalDependencies",
                "peerDependencies",
                "dependenciesMeta",
                "peerDependenciesMeta",
                "bin",
            )
            if is_nested:
                if state["name"] is not None and indent != state["indent"] + 2:
                    bad = True
                nested_indent = indent
                nested_child_indent = None
                nested_section = header
                continue
            if header_indent is not None and indent > header_indent:
                bad = True
                continue
            finish()
            header_indent = indent
            name = _lock_header_name(header)
            if name is None:
                bad = True
            state["name"] = name
            state["version"] = None
            state["saw_version"] = False
            state["indent"] = indent
            continue
        if state["name"] is None:
            bad = True
            continue
        if indent_invalid:
            indent = state["indent"] + 2
        if indent != state["indent"] + 2:
            bad = True
            continue
        resolved_match = _YARN_RESOLVED_RE.match(stripped)
        berry_resolution_match = _YARN_BERRY_RESOLUTION_RE.match(stripped)
        if resolved_match or berry_resolution_match:
            if state["saw_resolved"]:
                bad = True
            else:
                value = (resolved_match or berry_resolution_match).group(1).strip()
                if not value:
                    bad = True
                else:
                    state["resolved"] = value
                    state["berry_resolution"] = bool(berry_resolution_match)
                state["saw_resolved"] = True
            continue
        if re.match(r"^(?:integrity|checksum)(?:\s*:|\s|$)", stripped):
            integrity_match = re.match(r"^integrity\s+(.+)$", stripped)
            checksum_match = re.match(r"^checksum\s*:\s*(.+)$", stripped)
            hash_match = integrity_match or checksum_match
            raw_value = hash_match.group(1).strip() if hash_match else ""
            value = _strip_pnpm_quotes(raw_value) if hash_match else ""
            invalid_double_quoted = (
                len(raw_value) >= 2
                and raw_value[0] == '"'
                and raw_value[-1] == '"'
                and not _pnpm_double_quoted_escapes_ok(raw_value[1:-1])
            )
            malformed_quoted = not _yarn_quoted_hash_closed(raw_value)
            if not value:
                bad = True
            else:
                state["hashes"].append(value)
                if invalid_double_quoted or malformed_quoted:
                    bad = True
            continue
        match = _YARN_VERSION_RE.match(stripped)
        if match is None:
            match = re.match(r"^version\s*:\s*(.+)$", stripped)
        if match:
            if state["saw_version"]:
                bad = True
                continue
            value = match.group(1).strip().strip(",")
            ok, version = _version_from_spec(value)
            if not ok or version is None:
                bad = True
            else:
                state["version"] = version
                state["saw_version"] = True
            continue
        if not _YARN_BERRY_METADATA_RE.match(stripped):
            bad = True
    finish()
    if not pairs:
        bad = True
    return pairs, bad


def _strip_pnpm_quotes(text: str) -> str:
    value = text.strip()
    if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
        inner = value[1:-1]
        if value[0] == '"':
            if _pnpm_double_quoted_escapes_ok(inner):
                inner = _pnpm_unescape_double_quoted(inner)
            value = inner
        else:
            value = inner.replace("''", "'")
    return value


_PNPM_PEER_NAME_RE = re.compile(
    r"^(?=[A-Za-z0-9._~+\-]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9._~+\-]*$"
)
_PNPM_SCOPED_PEER_NAME_RE = re.compile(
    r"^@[A-Za-z0-9._~+\-]+/[A-Za-z0-9][A-Za-z0-9._~+\-]*$"
)
_PNPM_PEER_VERSION_RE = re.compile(
    r"^[vV]?(?:\d+(?:\.\d+)*|[A-Za-z][A-Za-z0-9_.-]*)"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
_PNPM_PEER_VERSION_MARKER = "__peer__"
_PNPM_PEER_VERSION_MARKER_ESCAPED = "%5F%5Fpeer%5F%5F"


def _pnpm_escape_peer_marker(text: str) -> str:
    """Keep literal marker text distinct from normalized peer versions."""
    sentinel = "\x00"
    text = text.replace(_PNPM_PEER_VERSION_MARKER_ESCAPED, sentinel)
    text = text.replace("%", "%25").replace(
        _PNPM_PEER_VERSION_MARKER, _PNPM_PEER_VERSION_MARKER_ESCAPED
    )
    return text.replace(sentinel, _PNPM_PEER_VERSION_MARKER_ESCAPED)


def _pnpm_peer_suffix_parts(content: str):
    peer, sep, version = content.rpartition("@")
    if not sep or not peer or not version:
        return None
    if (
        _PNPM_PEER_NAME_RE.fullmatch(peer) is None
        and _PNPM_SCOPED_PEER_NAME_RE.fullmatch(peer) is None
    ):
        return None
    if _PNPM_PEER_VERSION_RE.fullmatch(version) is None:
        return None
    return peer, version


def _pnpm_underscore_peer_parts(tail: str):
    """Peer (name, version) from an underscore tail; scoped peers allowed."""
    parts = _pnpm_peer_suffix_parts(tail)
    if parts is None:
        return None
    if "/" in tail and _PNPM_SCOPED_PEER_NAME_RE.fullmatch(parts[0]) is None:
        return None
    return parts


def _pnpm_pop_trailing_parenthetical(text: str):
    if not text.endswith(")"):
        return None
    depth = 0
    start = None
    for index in range(len(text) - 1, -1, -1):
        char = text[index]
        if char == ")":
            depth += 1
        elif char == "(":
            depth -= 1
            if depth == 0:
                start = index
                break
    if start is None or start == 0:
        return None
    return start, text[start + 1 : -1]


def _pnpm_strip_descriptor_peer_suffix(
    version_text: str, *, allow_underscore_peer: bool = True
) -> str:
    """Strip a trailing peer suffix from a protocol/git-host descriptor."""
    text = _strip_pnpm_quotes(version_text)
    while True:
        changed = False
        scan = text
        preserved = []
        while scan.endswith(")"):
            popped = _pnpm_pop_trailing_parenthetical(scan)
            if popped is None:
                break
            start, inner = popped
            patch_value = _pnpm_patch_hash_value(inner)
            if patch_value is not None:
                preserved.append(f"(patch_hash={patch_value})")
                scan = scan[:start]
                continue
            if (
                _pnpm_peer_suffix_parts(inner) is None
                and _pnpm_explicit_peer_marker_parts(inner) is None
            ):
                break
            scan = scan[:start].strip()
            changed = True
        if allow_underscore_peer:
            last_underscore = _pnpm_descriptor_peer_underscore(scan)
            if last_underscore > 0:
                tail = scan[last_underscore + 1 :]
                hash_index = scan.find("#")
                in_fragment = hash_index != -1 and last_underscore > hash_index
                if (
                    not in_fragment
                    and _pnpm_underscore_peer_parts(tail) is not None
                ):
                    scan = scan[:last_underscore].strip()
                    changed = True
        text = scan + "".join(reversed(preserved))
        if not changed:
            return text


def _pnpm_normalize_descriptor_peer_suffix(
    version_text: str, *, allow_underscore_peer: bool = True
) -> str:
    """Keep peer identity but normalize peer versions for descriptor compare."""
    text = _pnpm_escape_peer_marker(_strip_pnpm_quotes(version_text))
    scan = text
    preserved = []
    while scan.endswith(")"):
        popped = _pnpm_pop_trailing_parenthetical(scan)
        if popped is None:
            break
        start, inner = popped
        patch_value = _pnpm_patch_hash_value(inner)
        if patch_value is not None:
            preserved.append(f"(patch_hash={patch_value})")
            scan = scan[:start]
            continue
        parts = _pnpm_peer_suffix_parts(inner)
        if parts is None:
            marker_part = _pnpm_explicit_peer_marker_parts(inner)
            if marker_part is None:
                break
            preserved.append(f"({marker_part[0]}@{marker_part[1]})")
            scan = scan[:start]
            continue
        preserved.append(f"({parts[0]}@{_PNPM_PEER_VERSION_MARKER})")
        scan = scan[:start]
    if allow_underscore_peer:
        last_underscore = _pnpm_descriptor_peer_underscore(scan)
        if last_underscore > 0:
            tail = scan[last_underscore + 1 :]
            hash_index = scan.find("#")
            in_fragment = hash_index != -1 and last_underscore > hash_index
            if not in_fragment:
                parts = _pnpm_underscore_peer_parts(tail)
                if parts is None:
                    marker_part = _pnpm_explicit_peer_marker_parts(tail)
                    if marker_part is not None:
                        parts = marker_part
                if parts is not None:
                    if _pnpm_explicit_peer_marker_parts(tail) is not None:
                        marker_version = parts[1]
                    else:
                        marker_version = _PNPM_PEER_VERSION_MARKER
                    scan = (
                        scan[:last_underscore]
                        + "("
                        + parts[0]
                        + "@"
                        + marker_version
                        + ")"
                    )
    return scan + "".join(reversed(preserved))


_PNPM_PATCH_HASH_VALUE_RE = re.compile(
    r"patch_hash=([^()\s]+)", re.IGNORECASE
)
_PNPM_PAREN_GROUP_RE = re.compile(r"\(([^()]*)\)")
_PNPM_ALIAS_NAME_RE = re.compile(
    r"^(?:@[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._-]*$"
)


def _pnpm_patch_hash_value(inner: str):
    match = _PNPM_PATCH_HASH_VALUE_RE.fullmatch(inner.strip())
    if match is None:
        return None
    return match.group(1)


def _pnpm_is_patch_hash_inner(inner: str) -> bool:
    return _pnpm_patch_hash_value(inner) is not None


def _pnpm_patch_hash_sources(text: str) -> list[str]:
    if not isinstance(text, str):
        return []
    found = set()
    for inner in _PNPM_PAREN_GROUP_RE.findall(text):
        value = _pnpm_patch_hash_value(inner)
        if value is not None:
            found.add(f"patch_hash={value}")
    return sorted(found)


def _pnpm_peer_identity(version_text: str) -> str:
    """Normalized trailing peer-suffix identity; '' when there is none."""
    text = _pnpm_escape_peer_marker(_strip_pnpm_quotes(version_text))
    if not text:
        return ""
    tail_groups = []
    scan = text
    while scan.endswith(")"):
        popped = _pnpm_pop_trailing_parenthetical(scan)
        if popped is None:
            break
        start, inner = popped
        if _pnpm_is_patch_hash_inner(inner):
            scan = scan[:start]
            continue
        parts = _pnpm_peer_suffix_parts(inner)
        if parts is not None:
            tail_groups.append(f"({parts[0]}@{_PNPM_PEER_VERSION_MARKER})")
        else:
            marker_part = _pnpm_explicit_peer_marker_parts(inner)
            if marker_part is None:
                break
            tail_groups.append(f"({marker_part[0]}@{marker_part[1]})")
        scan = scan[:start]
    suffix = "".join(reversed(tail_groups))
    hash_index = scan.find("#")
    peer_part = _pnpm_underscore_peer_search(scan, hash_index)
    if peer_part is not None:
        if peer_part[1] in (
            _PNPM_PEER_VERSION_MARKER,
            _PNPM_PEER_VERSION_MARKER_ESCAPED,
        ):
            peer_version = peer_part[1]
        else:
            peer_version = _PNPM_PEER_VERSION_MARKER
        suffix = f"({peer_part[0]}@{peer_version})" + suffix
    return suffix


def _pnpm_peer_source(version_text: str) -> str | None:
    identity = _pnpm_peer_identity(version_text)
    if not identity:
        return None
    return _canonical_lock_source(f"pnpm-peer:{identity}")


def _pnpm_explicit_peer_marker_parts(content: str):
    """Unscoped peer (name, version) for the literal __peer__ marker forms."""
    peer, sep, version = content.rpartition("@")
    if not sep or not peer:
        return None
    if version not in (
        _PNPM_PEER_VERSION_MARKER,
        _PNPM_PEER_VERSION_MARKER_ESCAPED,
    ):
        return None
    if _PNPM_PEER_NAME_RE.fullmatch(peer) is None:
        return None
    return peer, version


def _pnpm_strip_peer_suffix(version_text: str) -> str:
    text = _strip_pnpm_quotes(version_text)
    if _pnpm_protocol_version_text(text):
        if "_" not in text and "(" not in text and ")" not in text:
            return text
        return _pnpm_strip_descriptor_peer_suffix(text)
    marker_positions = [
        position for position in (text.find("("), text.find("_")) if position > 0
    ]
    if not marker_positions:
        return text
    index = min(marker_positions)
    marker = text[index]
    head = text[:index].strip()
    ok, version = _version_from_spec(head)
    if (not ok or version is None) and "/" in head:
        ok, version = _version_from_spec(head.rsplit("/", 1)[-1])
    if not ok or version is None:
        return text
    if marker == "_":
        tail = text[index + 1 :]
        candidates = [tail]
        if "/" in head:
            slash = tail.find("/")
            if slash > 0:
                candidates.append(tail[:slash])
        if not any(
            _pnpm_underscore_peer_parts(candidate) is not None
            or _pnpm_explicit_peer_marker_parts(candidate)
            for candidate in candidates
        ):
            return text
        return head
    if marker == "(":
        tail = text[index:]
        groups = _PNPM_PAREN_GROUP_RE.findall(tail)
        if not groups or "".join(
            f"({group})" for group in groups
        ) != tail:
            return text
        for inner in groups:
            if _pnpm_patch_hash_value(inner) is not None:
                continue
            if _pnpm_peer_suffix_parts(inner) is not None:
                continue
            if _pnpm_explicit_peer_marker_parts(inner):
                continue
            return text
    return head


def _pnpm_dep_value_source(value: str) -> str | None:
    text = _strip_pnpm_quotes(value)
    if _pnpm_protocol_version_text(text):
        return _canonical_lock_source(
            _pnpm_normalize_descriptor_peer_suffix(text)
        )
    return None


def _pnpm_catalog_spec(value: str) -> str:
    text = _strip_pnpm_quotes(value)
    source = _manifest_url_source(text)
    if source is None:
        source = _pnpm_dep_value_source(text)
    if source:
        return source
    return _canonical_lock_source(text) or text


def _pnpm_bare_package_name(key: str) -> str | None:
    text = _strip_pnpm_quotes(key)
    if not text:
        return None
    lowered = text.lower()
    if lowered in _PNPM_TOP_KEYS or lowered in _PNPM_PACKAGE_FIELDS:
        return None
    if _PNPM_BARE_NAME_RE.match(text) is None:
        return None
    return lowered


def _pnpm_ignored_dep_entry_ok(text: str) -> bool:
    text = _strip_pnpm_quotes(text.strip())
    if not text or any(ch.isspace() for ch in text):
        return False
    candidate = text[1:] if text.startswith("!") else text
    if not candidate:
        return False
    if re.fullmatch(r"[A-Za-z0-9._~+@/?*\[\]{},\-]+", candidate) is None:
        return False
    return _validate_glob_pattern(candidate) is None


def _pnpm_split_inline_list(inner: str) -> list[str] | None:
    """Split a flow collection at top-level commas.

    Quote characters open a quoted scalar only at scalar start (after the
    entry start, `{`, `[`, comma or colon); elsewhere they are plain-scalar
    characters. Unclosed or malformed quoted scalars return None.
    """
    items: list[str] = []
    buf: list[str] = []
    brace = 0
    bracket = 0
    quote = None
    escaped = False
    scalar_start = True
    quote_closed = False
    index = 0
    length = len(inner)
    while index < length:
        char = inner[index]
        if quote == "'":
            buf.append(char)
            if char == "'":
                if index + 1 < length and inner[index + 1] == "'":
                    buf.append(inner[index + 1])
                    index += 2
                    continue
                quote = None
                quote_closed = True
            index += 1
            continue
        if quote == '"':
            buf.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quote = None
                quote_closed = True
            index += 1
            continue
        if quote_closed:
            if char.isspace():
                buf.append(char)
                index += 1
                continue
            if char not in ",:]}":
                return None
            quote_closed = False
        if char in ("'", '"') and scalar_start:
            quote = char
            escaped = False
            scalar_start = False
            buf.append(char)
            index += 1
            continue
        if char == "{":
            brace += 1
            scalar_start = True
        elif char == "}":
            brace = max(0, brace - 1)
            scalar_start = False
        elif char == "[":
            bracket += 1
            scalar_start = True
        elif char == "]":
            bracket = max(0, bracket - 1)
            scalar_start = False
        elif char == ":":
            scalar_start = True
        elif char == ",":
            if brace == 0 and bracket == 0:
                items.append("".join(buf))
                buf = []
                scalar_start = True
                index += 1
                continue
            scalar_start = True
        elif not char.isspace():
            scalar_start = False
        buf.append(char)
        index += 1
    if quote is not None:
        return None
    if buf or items:
        items.append("".join(buf))
    return items


def _pnpm_flow_map_entry_split(part: str):
    """Split a flow-map entry at the first top-level colon outside quotes.

    Nested `{`/`[` collections are tracked so their colons are not treated as
    the entry separator.

    Quote characters open a quoted scalar only at scalar start (entry start,
    `{`, `[`, comma or colon); mid-token quote characters are plain-scalar
    characters. Double-quoted text uses backslash escapes; single-quoted text
    follows YAML rules: backslash is literal and quotes escape by doubling.
    Unclosed or malformed quoted scalars return None.
    """
    quote = None
    escaped = False
    scalar_start = True
    quote_closed = False
    colon_index = None
    brace = 0
    bracket = 0
    index = 0
    length = len(part)
    while index < length:
        char = part[index]
        if quote == "'":
            if char == "'":
                if index + 1 < length and part[index + 1] == "'":
                    index += 2
                    continue
                quote = None
                quote_closed = True
            index += 1
            continue
        if quote == '"':
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quote = None
                quote_closed = True
            index += 1
            continue
        if quote_closed:
            if char.isspace():
                index += 1
                continue
            if char not in ",:]}":
                return None
            quote_closed = False
        if char in ("'", '"') and scalar_start:
            quote = char
            escaped = False
            scalar_start = False
            index += 1
            continue
        if char == ":":
            if brace == 0 and bracket == 0 and colon_index is None:
                colon_index = index
            scalar_start = True
        elif char == "{":
            brace += 1
            scalar_start = True
        elif char == "}":
            brace = max(0, brace - 1)
            scalar_start = False
        elif char == "[":
            bracket += 1
            scalar_start = True
        elif char == "]":
            bracket = max(0, bracket - 1)
            scalar_start = False
        elif char == ",":
            scalar_start = True
        elif not char.isspace():
            scalar_start = False
        index += 1
    if quote is not None or colon_index is None:
        return None
    return part[:colon_index], part[colon_index + 1 :]


_PNPM_DOUBLE_QUOTE_ESCAPES = {
    "\\": "\\",
    '"': '"',
    "'": "'",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "a": "\a",
    "0": "\0",
    "e": "\x1b",
    " ": " ",
    "N": "\u0085",
    "_": "\u00a0",
    "L": "\u2028",
    "P": "\u2029",
}


def _pnpm_unescape_double_quoted(text: str) -> str:
    out = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char != "\\" or index + 1 >= length:
            out.append(char)
            index += 1
            continue
        next_char = text[index + 1]
        if next_char in _PNPM_DOUBLE_QUOTE_ESCAPES:
            out.append(_PNPM_DOUBLE_QUOTE_ESCAPES[next_char])
            index += 2
            continue
        if next_char in ("x", "u", "U"):
            digits = {"x": 2, "u": 4, "U": 8}[next_char]
            hex_start = index + 2
            hex_end = hex_start + digits
            chunk = text[hex_start:hex_end]
            if len(chunk) == digits and all(
                ch in "0123456789abcdefABCDEF" for ch in chunk
            ):
                code_point = int(chunk, 16)
                if next_char == "x" or code_point <= 0x10FFFF:
                    out.append(chr(code_point))
                    index = hex_end
                    continue
        out.append(char)
        index += 1
    return "".join(out)


def _pnpm_double_quoted_escapes_ok(text: str) -> bool:
    """True when every backslash in a double-quoted body is a valid YAML escape."""
    index = 0
    length = len(text)
    while index < length:
        if text[index] != "\\":
            index += 1
            continue
        if index + 1 >= length:
            return False
        next_char = text[index + 1]
        if next_char in _PNPM_DOUBLE_QUOTE_ESCAPES:
            index += 2
            continue
        if next_char in ("x", "u", "U"):
            digits = {"x": 2, "u": 4, "U": 8}[next_char]
            chunk = text[index + 2 : index + 2 + digits]
            if len(chunk) == digits and all(
                ch in "0123456789abcdefABCDEF" for ch in chunk
            ):
                code_point = int(chunk, 16)
                if next_char == "x" or code_point <= 0x10FFFF:
                    index += 2 + digits
                    continue
        return False
    return True


def _pnpm_lock_double_quoted_escapes_ok(text: str) -> bool:
    """True when every double-quoted scalar in lock text has valid escapes."""
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        scalar_start = True
        scalar_closed = False
        prefix_token = False
        prefix_pending = False
        prefix_start = 0
        index = 0
        length = len(raw_line)
        while index < length:
            char = raw_line[index]
            if prefix_token:
                if char in ("'", '"'):
                    return False
                if char == "<":
                    if (
                        index == prefix_start + 1
                        and raw_line[prefix_start] == "!"
                    ):
                        close = raw_line.find(">", index + 1)
                        if close == -1:
                            return False
                        tag_body = raw_line[index + 1 : close]
                        if (
                            not tag_body
                            or any(
                                body_char in "{}[],<"
                                or body_char.isspace()
                                for body_char in tag_body
                            )
                        ):
                            return False
                        index = close + 1
                        prefix_token = False
                        if index < length:
                            if raw_line[index] in ("'", '"'):
                                return False
                            if not raw_line[index].isspace():
                                return False
                        prefix_pending = True
                        continue
                    return False
                if char in ("{", "[", "}", "]", ","):
                    return False
                if char.isspace():
                    prefix_token = False
                    prefix_pending = True
                    index += 1
                    continue
                index += 1
                continue
            if prefix_pending:
                if char.isspace():
                    index += 1
                    continue
                if char in ("'", '"'):
                    return False
                if char in ("!", "&", "*") or (
                    char == "?"
                    and (
                        index + 1 >= length
                        or raw_line[index + 1].isspace()
                    )
                ):
                    prefix_token = True
                    prefix_start = index
                    prefix_pending = False
                    index += 1
                    continue
                prefix_pending = False
                if char in ("{", "[", ",", ":"):
                    scalar_start = True
                    index += 1
                    continue
                if not char.isspace():
                    scalar_start = False
                index += 1
                continue
            if scalar_closed:
                if char.isspace():
                    index += 1
                    continue
                if char == "#":
                    if index == 0 or raw_line[index - 1].isspace():
                        break
                    return False
                if char == ",":
                    scalar_closed = False
                    scalar_start = True
                    index += 1
                    continue
                if char in ("}", "]"):
                    index += 1
                    continue
                if char == ":":
                    scalar_closed = False
                    scalar_start = True
                    index += 1
                    continue
                return False
            if char in ("'", '"') and scalar_start:
                quote = char
                index += 1
                if quote == "'":
                    while index < length:
                        if raw_line[index] == "'":
                            if (
                                index + 1 < length
                                and raw_line[index + 1] == "'"
                            ):
                                index += 2
                                continue
                            index += 1
                            break
                        index += 1
                    else:
                        return False
                    scalar_start = False
                    scalar_closed = True
                    continue
                inner_start = index
                while index < length:
                    current = raw_line[index]
                    if current == "\\":
                        index += 2
                        continue
                    if current == '"':
                        if not _pnpm_double_quoted_escapes_ok(
                            raw_line[inner_start:index]
                        ):
                            return False
                        index += 1
                        break
                    index += 1
                else:
                    return False
                scalar_start = False
                scalar_closed = True
                continue
            if scalar_start and (
                char in ("!", "&", "*")
                or (
                    char == "?"
                    and (
                        index + 1 >= length
                        or raw_line[index + 1].isspace()
                    )
                )
            ):
                prefix_token = True
                prefix_start = index
                index += 1
                continue
            if char in ("{", "[", ",", ":"):
                scalar_start = True
            elif char == "-" and (
                index == 0 or raw_line[index - 1].isspace()
            ):
                scalar_start = True
            elif not char.isspace():
                scalar_start = False
            index += 1
    return True


def _pnpm_flow_map_key_norm(raw_key: str) -> str:
    key = raw_key.strip()
    if len(key) >= 2 and key[0] == '"' and key[-1] == '"':
        key = _pnpm_unescape_double_quoted(key[1:-1]).strip()
    elif len(key) >= 2 and key[0] == "'" and key[-1] == "'":
        key = key[1:-1].replace("''", "'").strip()
    return key.lower()


def _yaml_flow_has_prefix(text: str) -> bool:
    stripped = text.lstrip()
    if not stripped:
        return False
    if stripped[0] in ("!", "&", "*"):
        return True
    if stripped[0] == "?" and (
        len(stripped) == 1 or stripped[1].isspace()
    ):
        return True
    return False


_YAML_FLOW_PREFIX_TOKEN_LIMIT = 2


def _yaml_flow_prefixed_collection(text: str) -> bool:
    """True when a YAML tag/anchor/explicit-key prefix precedes a flow collection."""
    length = len(text)
    index = 0
    while index < length and text[index].isspace():
        index += 1
    if index >= length:
        return False
    first = text[index]
    if first in ("!", "&", "*"):
        pass
    elif first == "?" and (
        index + 1 >= length or text[index + 1].isspace()
    ):
        pass
    else:
        return False
    tokens = 0
    while index < length:
        while index < length and text[index].isspace():
            index += 1
        if index >= length:
            return False
        char = text[index]
        if char in ("{", "["):
            return True
        tokens += 1
        if tokens > _YAML_FLOW_PREFIX_TOKEN_LIMIT:
            return True
        if char == "!" and index + 1 < length and text[index + 1] == "<":
            close = text.find(">", index + 2)
            if close == -1:
                return False
            index = close + 1
            continue
        if char in ("!", "&", "*"):
            index += 1
            while (
                index < length
                and not text[index].isspace()
                and text[index] not in "[]{}"
            ):
                index += 1
            continue
        if char == "?" and (
            index + 1 >= length or text[index + 1].isspace()
        ):
            index += 1
            continue
        return False
    return False


def _pnpm_flow_map_key_is_collection(raw_key: str) -> bool:
    key = raw_key.strip()
    if not key:
        return False
    if key[0] in ("'", '"'):
        return False
    return any(char in "{}[]" for char in key)


def _pnpm_flow_map_duplicate_keys(text: str, depth: int = 0) -> bool:
    value = text.strip()
    if _yaml_flow_has_prefix(value):
        return True
    if value.startswith("{"):
        if not value.endswith("}"):
            return False
        if depth > 32:
            return True
        seen = set()
        items = _pnpm_split_inline_list(value[1:-1])
        if items is None:
            return True
        for item in items:
            part = item.strip()
            if not part:
                continue
            if _yaml_flow_has_prefix(part):
                return True
            split = _pnpm_flow_map_entry_split(part)
            if split is not None:
                key, raw = split
                if _pnpm_flow_map_key_is_collection(key):
                    return True
                key_norm = _pnpm_flow_map_key_norm(key)
                raw_value = raw.strip()
            else:
                if _pnpm_flow_map_key_is_collection(part):
                    return True
                key_norm = _pnpm_flow_map_key_norm(part)
                raw_value = part
            if _yaml_flow_has_prefix(raw_value):
                return True
            if key_norm in seen:
                return True
            seen.add(key_norm)
            if raw_value.startswith(
                ("{", "[")
            ) and _pnpm_flow_map_duplicate_keys(raw_value, depth + 1):
                return True
        return False
    if value.startswith("["):
        if not value.endswith("]"):
            return False
        if depth > 32:
            return True
        items = _pnpm_split_inline_list(value[1:-1])
        if items is None:
            return True
        for item in items:
            part = item.strip()
            if _yaml_flow_has_prefix(part):
                return True
            if part.startswith(("{", "[")) and _pnpm_flow_map_duplicate_keys(
                part, depth + 1
            ):
                return True
        return False
    return False


def _pnpm_inline_name_list_ok(value: str) -> bool:
    text = value.strip()
    if len(text) < 2 or not (text.startswith("[") and text.endswith("]")):
        return False
    inner = text[1:-1].strip()
    if not inner:
        return True
    items = _pnpm_split_inline_list(inner)
    if items is None:
        return False
    for item in items:
        if not _pnpm_ignored_dep_entry_ok(item):
            return False
    return True


def _pnpm_list_item_ok(stripped: str) -> bool:
    if not stripped.startswith("-"):
        return False
    return _pnpm_ignored_dep_entry_ok(stripped[1:].strip())


def _pnpm_map_entry_ok(stripped: str, *, allow_flow: bool = False) -> bool:
    if stripped.endswith(":") or stripped.startswith("-") or ":" not in stripped:
        return False
    key_part, _, value_part = stripped.partition(":")
    key_part = key_part.strip()
    value_part = value_part.strip()
    if not key_part or not value_part:
        return False
    if _yaml_flow_prefixed_collection(value_part):
        return False
    if not allow_flow and value_part.startswith(("{", "[")):
        return False
    return True


def _pnpm_meta_scalar_text(raw: str) -> str:
    return _strip_pnpm_quotes(raw)


def _pnpm_flow_map_raw_entries(raw: str):
    text = raw.strip()
    if not (text.startswith("{") and text.endswith("}")):
        return None
    if not _pnpm_resolution_balance_ok(text):
        return None
    inner = text[1:-1].strip()
    if not inner:
        return {}
    items = _pnpm_split_inline_list(inner)
    if items is None:
        return None
    entries = {}
    for item in items:
        part = item.strip()
        if not part:
            return None
        split = _pnpm_flow_map_entry_split(part)
        if split is None:
            return None
        key, raw_value = split
        norm_key = _pnpm_flow_map_key_norm(key)
        if not norm_key or norm_key in entries:
            return None
        raw_value = raw_value.strip()
        if not _pnpm_resolution_balance_ok(raw_value):
            return None
        entries[norm_key] = raw_value
    return entries


def _record_pnpm_meta_entry_flow(
    pairs,
    scope: str,
    owner: str,
    section: str,
    entry: str,
    raw: str,
    *,
    version: str | None = None,
    descriptor: str = "",
) -> bool:
    fields = _pnpm_flow_map_raw_entries(raw)
    if fields is None:
        return False
    for field, field_raw in fields.items():
        pairs.record_meta(
            scope,
            owner,
            section,
            entry,
            field,
            _pnpm_meta_scalar_text(field_raw),
            version=version,
            descriptor=descriptor,
        )
    return True


def _record_pnpm_meta_entry_value(
    pairs,
    scope: str,
    owner: str,
    section: str,
    entry: str,
    raw: str,
    *,
    version: str | None = None,
    descriptor: str = "",
) -> bool:
    stripped = raw.strip()
    if not _pnpm_resolution_balance_ok(stripped):
        return False
    if stripped.startswith("{"):
        return _record_pnpm_meta_entry_flow(
            pairs,
            scope,
            owner,
            section,
            entry,
            stripped,
            version=version,
            descriptor=descriptor,
        )
    pairs.record_meta(
        scope,
        owner,
        section,
        entry,
        "",
        _pnpm_meta_scalar_text(stripped),
        version=version,
        descriptor=descriptor,
    )
    return True


def _pnpm_meta_scope(section: str | None) -> str:
    return "snapshot" if section == "snapshots" else "package"


def _pnpm_package_meta_identity(key: str, version, descriptor_source) -> str:
    """Descriptor identity for pnpm package/snapshot meta grouping."""
    raw = _strip_pnpm_quotes(key)
    text = raw[1:] if raw.startswith("/") else raw
    raw_version = None
    if text.startswith("@"):
        slash = text.find("/")
        if slash > 1:
            rest = text[slash + 1 :]
            candidates = [
                pos for pos in (rest.find("/"), rest.find("@")) if pos != -1
            ]
            if candidates:
                raw_version = rest[min(candidates) + 1 :]
    else:
        slash_at = text.find("/")
        at_index = text.find("@")
        if slash_at != -1 and (at_index == -1 or slash_at < at_index):
            raw_version = text[slash_at + 1 :]
        elif at_index != -1:
            raw_version = text[at_index + 1 :]
    source = descriptor_source or ""
    if isinstance(raw_version, str):
        base_text = _pnpm_strip_peer_suffix(raw_version)
        if base_text and raw_version.startswith(base_text):
            suffix = raw_version[len(base_text) :]
            if suffix:
                canonical = _canonical_lock_source(suffix) or suffix
                return f"{source}|{canonical}" if source else canonical
    return source


def _record_pnpm_meta_direct_flow(
    pairs,
    owner: str,
    section: str,
    raw: str,
    *,
    scope: str = "package",
    version: str | None = None,
    descriptor: str = "",
) -> bool:
    entries = _pnpm_flow_map_raw_entries(raw)
    if entries is None:
        return False
    for entry, raw_value in entries.items():
        if raw_value.startswith("{"):
            if not _record_pnpm_meta_entry_flow(
                pairs,
                scope,
                owner,
                section,
                entry,
                raw_value,
                version=version,
                descriptor=descriptor,
            ):
                return False
        else:
            pairs.record_meta(
                scope,
                owner,
                section,
                entry,
                "",
                _pnpm_meta_scalar_text(raw_value),
                version=version,
                descriptor=descriptor,
            )
    return True


_PNPM_GIT_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org"})
_PNPM_GIT_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+$"
)


def _pnpm_is_git_host(name: str) -> bool:
    lowered = name.strip().lower()
    return (
        lowered in _PNPM_GIT_HOSTS
        or _PNPM_GIT_HOSTNAME_RE.fullmatch(lowered) is not None
    )


def _pnpm_protocol_version_text(text: str) -> bool:
    lowered = text.lower()
    return (
        lowered.startswith("patch:")
        or lowered.startswith("npm:")
        or lowered.startswith(_SPEC_PROTOCOL_PREFIXES)
    )


def _pnpm_package_header_info(key: str, cache=None):
    if cache is not None:
        cached = cache.get(key)
        if cached is not None:
            return cached
    result = _compute_pnpm_package_header_info(key)
    if cache is not None:
        cache[key] = result
    return result


def _compute_pnpm_package_header_info(key: str):
    raw = _strip_pnpm_quotes(key)
    if raw.startswith("//"):
        return None, None, True, True, None
    text = raw[1:] if raw.startswith("/") else raw
    if not text:
        return None, None, False, False, None
    has_at = False
    slash_shape = False
    raw_version_text = None
    if text.startswith("@"):
        first_slash = text.find("/")
        if first_slash <= 1:
            return None, None, False, False, None
        scope = text[:first_slash]
        rest = text[first_slash + 1 :]
        if not rest or rest.startswith("/") or rest.startswith("@"):
            return None, None, False, False, None
        candidates = [pos for pos in (rest.find("/"), rest.find("@")) if pos != -1]
        if not candidates:
            return None, None, False, False, None
        sep_index = min(candidates)
        name = scope + "/" + rest[:sep_index]
        sep = rest[sep_index]
        raw_version_text = rest[sep_index + 1 :]
        version_text = raw_version_text
        if sep == "/":
            slash_shape = True
            version_text = _pnpm_strip_peer_suffix(version_text)
            if "/" in version_text and not _pnpm_protocol_version_text(
                version_text
            ):
                candidate = name.strip().lower()
                if not candidate or any(ch.isspace() for ch in candidate):
                    candidate = None
                return candidate, None, True, True, None
        else:
            has_at = True
    else:
        slash_at = text.find("/")
        at_index = text.find("@")
        if slash_at != -1 and (at_index == -1 or slash_at < at_index):
            slash_shape = True
            name = text[:slash_at]
            raw_version_text = text[slash_at + 1 :]
            version_text = _pnpm_strip_peer_suffix(raw_version_text)
            if "/" in version_text and not _pnpm_protocol_version_text(
                version_text
            ):
                git_version_text = _pnpm_strip_descriptor_peer_suffix(
                    raw_version_text, allow_underscore_peer=False
                )
                segments = git_version_text.split("/")
                if (
                    _pnpm_is_git_host(name)
                    and len(segments) >= 3
                    and all(segments)
                    and not any(ch.isspace() for ch in git_version_text)
                ):
                    host_repo, _, revision = git_version_text.rpartition("/")
                    if host_repo and revision:
                        descriptor_version_text = (
                            _pnpm_normalize_descriptor_peer_suffix(
                                raw_version_text,
                                allow_underscore_peer=False,
                            )
                        )
                        full_descriptor = (
                            f"{name.lower()}/{descriptor_version_text}"
                        )
                        return (
                            f"{name.lower()}/{host_repo}".lower(),
                            None,
                            True,
                            False,
                            _canonical_lock_source(full_descriptor),
                        )
                candidate = name.strip().lower()
                if not candidate or any(ch.isspace() for ch in candidate):
                    candidate = None
                return candidate, None, True, True, None
        elif at_index != -1:
            has_at = True
            name = text[:at_index]
            raw_version_text = text[at_index + 1 :]
            version_text = raw_version_text
        else:
            return None, None, False, False, None
    name = name.strip().lower()
    if not name or any(char.isspace() for char in name):
        if has_at or slash_shape:
            return None, None, True, True, None
        return None, None, False, False, None
    version_text = _pnpm_strip_peer_suffix(version_text)
    if "/" in version_text and not _pnpm_protocol_version_text(version_text):
        return name, None, True, True, None
    if not version_text:
        return name, None, True, True, None
    ok, version = _version_from_spec(version_text)
    if not ok:
        return name, None, True, True, None
    raw_source_text = (
        raw_version_text if raw_version_text is not None else version_text
    )
    descriptor_source = None
    if _pnpm_protocol_version_text(version_text):
        descriptor_version_text = _pnpm_normalize_descriptor_peer_suffix(
            raw_source_text
        )
        descriptor_source = _canonical_lock_source(descriptor_version_text)
    else:
        descriptor_source = _pnpm_peer_source(raw_source_text)
    patch_hash_sources = _pnpm_patch_hash_sources(raw)
    if patch_hash_sources:
        if descriptor_source:
            descriptor_source = _canonical_lock_source(
                {
                    "descriptor": descriptor_source,
                    "patch_hash": patch_hash_sources,
                }
            )
        else:
            descriptor_source = _canonical_lock_source(
                {"patch_hash": patch_hash_sources}
            )
    return name, version, True, False, descriptor_source


def _pnpm_package_header(key: str, cache=None):
    name, version, shape, malformed, _descriptor = _pnpm_package_header_info(
        key, cache=cache
    )
    return name, version, shape, malformed


def _pnpm_value_identity(value: str):
    """(ok, version, sources) for a pnpm importer dependency value.

    Accepts protocol values, package-header values (git-host form
    ``host/owner/repo/rev`` and alias form ``pkg@version``), plain versions,
    and peer/patch_hash suffixes.
    """
    text = _strip_pnpm_quotes(value)
    if not text:
        return False, None, []
    patch_sources = _pnpm_patch_hash_sources(text)
    if _pnpm_protocol_version_text(text):
        clean = _pnpm_strip_peer_suffix(text)
        ok, version = _version_from_spec(clean)
        if not ok:
            return False, None, []
        sources = []
        dep_source = _pnpm_dep_value_source(text)
        if dep_source:
            sources.append(dep_source)
        return True, version, sources + patch_sources
    stripped = _pnpm_strip_peer_suffix(text)
    if stripped != text and "@" not in stripped and "/" not in stripped:
        ok, version = _version_from_spec(stripped)
        if ok:
            sources = []
            peer_source = _pnpm_peer_source(text)
            if peer_source:
                sources.append(peer_source)
            return True, version, sources + patch_sources
    if "_" in text or "(" in text:
        marker_positions = [
            position
            for position in (text.find("("), text.find("_"))
            if position > 0
        ]
        if marker_positions and _version_from_spec(
            text[: min(marker_positions)]
        )[0]:
            return False, None, []
    name, version, is_header, malformed, descriptor = (
        _pnpm_package_header_info(text)
    )
    if is_header:
        if malformed or not name:
            return False, None, []
        alias_match = (
            version is not None and _PNPM_ALIAS_NAME_RE.fullmatch(name)
        )
        if descriptor or alias_match:
            sources = []
            if descriptor:
                sources.append(descriptor)
            if alias_match:
                sources.append(f"pnpm-alias:{name}")
            return True, version, sources + patch_sources
    clean = _pnpm_strip_peer_suffix(text)
    ok, version = _version_from_spec(clean)
    if not ok:
        return False, None, []
    return True, version, patch_sources


def _pnpm_quoted_end(text: str, index: int) -> int:
    quote = text[index]
    index += 1
    length = len(text)
    while index < length:
        cur = text[index]
        if quote == '"' and cur == "\\":
            index += 2
            continue
        if cur == quote:
            if (
                quote == "'"
                and index + 1 < length
                and text[index + 1] == "'"
            ):
                index += 2
                continue
            return index + 1
        index += 1
    return -1


def _pnpm_trailing_comment_ok(rest: str) -> bool:
    if not rest.strip():
        return True
    stripped = rest.lstrip()
    return stripped != rest and stripped.startswith("#")


def _pnpm_balanced_gap_ok(
    gap: str, *, is_last: bool, allow_colon: bool = True
) -> bool:
    """Validate depth-0 text after a balanced token (separators, bare runs)."""
    if not gap:
        return is_last
    if gap[0].isspace() and gap.lstrip().startswith("#"):
        return is_last
    if not gap.strip():
        return is_last
    stripped = gap.lstrip()
    if stripped[0] not in ":,":
        return False
    separator = stripped[0]
    if separator == ":" and not allow_colon:
        return False
    rest = stripped[1:]
    while True:
        lead = rest.lstrip()
        if lead.startswith("#"):
            # A comment may follow a key's colon (with its leading space) at
            # gap end; a comma before a comment is a dangling separator.
            return separator == ":" and rest != lead and is_last
        if not lead:
            # A separator with nothing after it is valid only when the next
            # balanced token supplies the value/key; at gap end it dangles.
            return not is_last
        if separator == ":":
            comma = lead.find(",")
            colon = lead.find(":")
            if comma == -1:
                # A bare value must reach the gap end with no further colon.
                if colon != -1:
                    return False
                return is_last
            if comma == 0 or (colon != -1 and colon < comma):
                return False
            value = lead[:comma]
            if not value.strip() or ":" in value:
                return False
            rest = lead[comma + 1 :]
            separator = ","
        else:
            # The comma branch needs a key: a balanced token (empty lead), a
            # bare key followed by ':', never '#', ':' or a stray value.
            if lead.startswith(("#", ":")):
                return False
            colon = lead.find(":")
            comma = lead.find(",")
            if colon == -1 or (comma != -1 and comma < colon):
                return False
            if not lead[:colon].strip():
                return False
            rest = lead[colon + 1 :]
            separator = ":"


def _pnpm_resolution_balance_ok(inner: str) -> bool:
    text = inner.strip()
    if not text:
        return True
    length = len(text)
    stack: list[str] = []
    balanced: list[tuple[int, int]] = []
    flow_start: int | None = None
    index = 0
    while index < length:
        char = text[index]
        if char in ("'", '"'):
            end = _pnpm_quoted_end(text, index)
            if end == -1:
                return False
            if not stack:
                balanced.append((index, end))
            index = end
            continue
        if char == "#" and index > 0:
            previous = text[index - 1]
            if stack and (
                previous.isspace()
                or previous in ("{", "[", ",", "]", "}")
            ):
                return False
            if previous == " ":
                break
        if char in "{[":
            if not stack:
                flow_start = index
            stack.append(char)
        elif char == "}":
            if not stack or stack[-1] != "{":
                return False
            stack.pop()
            if not stack and flow_start is not None:
                balanced.append((flow_start, index + 1))
                flow_start = None
        elif char == "]":
            if not stack or stack[-1] != "[":
                return False
            stack.pop()
            if not stack and flow_start is not None:
                balanced.append((flow_start, index + 1))
                flow_start = None
        index += 1
    if stack:
        return False
    if not balanced:
        return True
    if text[0] in "{[":
        return _pnpm_trailing_comment_ok(text[balanced[0][1] :])
    allow_colon = not text[: balanced[0][0]].rstrip().endswith(":")
    for position, (_start, end) in enumerate(balanced):
        next_start = (
            balanced[position + 1][0]
            if position + 1 < len(balanced)
            else length
        )
        is_last = position + 1 == len(balanced)
        gap = text[end:next_start]
        if not _pnpm_balanced_gap_ok(
            gap, is_last=is_last, allow_colon=allow_colon
        ):
            return False
        if not is_last:
            # A colon separator introduces a value token (not a key), so the
            # next gap may not start another ':' separator.
            allow_colon = not gap.rstrip().endswith(":")
    return True


def _pnpm_resolution_source(value: str) -> str | None:
    text = value.strip()
    if not text.startswith("{") or not text.endswith("}"):
        return None
    inner = text[1:-1]
    if not _pnpm_resolution_balance_ok(inner):
        return None
    items = _pnpm_split_inline_list(inner)
    if items is None:
        return None
    while items and not items[-1].strip():
        items.pop()
    if not items:
        return None
    fields = {}
    for item in items:
        part = item.strip()
        if not part:
            return None
        split = _pnpm_flow_map_entry_split(part)
        if split is None:
            return None
        key, raw = split
        source_key = _pnpm_flow_map_key_norm(key)
        if not source_key or any(ch in "{}[]" for ch in key):
            return None
        raw_value = raw.strip()
        if any(ch in "{}[]" for ch in raw_value):
            return None
        fields[source_key] = _strip_pnpm_quotes(raw_value)
    if not fields:
        return None
    return _canonical_lock_source(fields)


def _parse_pnpm_content(text: str):
    text = _strip_manifest_bom(text)
    pairs = _DependencyPairs()
    bad = not _pnpm_lock_double_quoted_escapes_ok(text)
    section = None
    current = None
    current_key = None
    current_sources = []
    package_indent = None
    importer_indent = None
    importer_name = None
    deps_section_indent = None
    dep_entry_indent = None
    importer_other_indent = None
    importer_other_name = None
    importer_meta_headers_seen = set()
    importer_meta_children_seen = set()
    importer_meta_current_entry = None
    current_dep = None
    package_block_indent = None
    package_block_list = False
    package_block_key = None
    top_dep_indent = None
    top_meta_indent = None
    catalog_indent = None
    catalog_group = None
    catalog_entry_indent = None
    catalog_entry_key = None
    catalog_entry_fields = None
    catalogs_table = {}
    patched_table = {}
    overrides_table = {}
    settings_table = {}
    scalar_table = {}
    top_dep_entry = None
    patched_entry = None
    patched_indent = None
    top_level_deps = []
    importer_dep_names = set()
    importer_meta_entries = []
    importer_child_seen = set()
    importer_dep_section_seen = set()
    importer_specifier_seen = set()
    simple_map_seen = set()
    catalog_group_seen = set()
    top_dep_seen = set()
    top_level_keys_seen = set()
    importer_names_seen = set()
    package_entry_seen = set()
    package_direct_fields_seen = set()
    package_meta_headers_seen = set()
    package_meta_children_seen = set()
    package_meta_current_entry = None
    package_block_entries_seen = set()
    package_resolution_children = 0
    lockfile_major = None
    saw_flat_top_section = False
    saw_importers = False
    saw_top_level_dep_sections = False
    saw_top_level_specifiers = False
    saw_snapshots = False
    top_level_seen = False

    def finish_package_block():
        nonlocal bad, package_resolution_children
        if (
            package_block_key == "resolution"
            and package_block_indent is not None
            and package_resolution_children == 0
        ):
            bad = True
        package_resolution_children = 0

    def finish_package():
        nonlocal current, current_key, current_sources
        nonlocal bad, package_block_indent, package_block_list
        nonlocal package_block_key, package_meta_current_entry
        finish_package_block()
        if current is not None:
            name, version, _indent, provided, _descriptor = current
            if current_key:
                pairs.edges.setdefault(current_key, {})
            if name is not None:
                if version is None and not provided:
                    bad = True
                else:
                    pairs.setdefault(name, []).append(version)
                    for source in current_sources:
                        pairs.record_source(name, version, source)
        current = None
        current_key = None
        current_sources = []
        package_block_indent = None
        package_block_list = False
        package_block_key = None
        package_meta_current_entry = None
        package_direct_fields_seen.clear()
        package_meta_headers_seen.clear()
        package_meta_children_seen.clear()
        package_block_entries_seen.clear()

    def finish_dep():
        nonlocal current_dep, bad
        if current_dep is not None:
            _name, _indent, saw_version, _saw_specifier = current_dep
            if not saw_version:
                bad = True
        current_dep = None

    def finish_importer():
        nonlocal bad, importer_dep_names, importer_meta_entries
        nonlocal importer_name, importer_meta_current_entry
        for section_name, entry_name in importer_meta_entries:
            if section_name in (
                "dependenciesmeta",
                "devdependenciesmeta",
                "optionaldependenciesmeta",
            ) and entry_name not in importer_dep_names:
                bad = True
        importer_dep_names = set()
        importer_meta_entries = []
        importer_name = None
        importer_meta_current_entry = None
        importer_meta_headers_seen.clear()
        importer_meta_children_seen.clear()
        importer_child_seen.clear()
        importer_dep_section_seen.clear()
        importer_specifier_seen.clear()

    def finish_top_dep():
        nonlocal top_dep_entry, bad
        if top_dep_entry is not None and not top_dep_entry[2]:
            bad = True
        top_dep_entry = None

    def finish_patched():
        nonlocal patched_entry, bad
        if patched_entry is not None:
            if not patched_entry[1]:
                bad = True
            elif patched_entry[3] in patched_table:
                bad = True
            else:
                patched_table[patched_entry[3]] = {
                    "hash": patched_entry[4] or "",
                    "path": patched_entry[5] or "",
                }
        patched_entry = None

    def finish_catalog_entry():
        nonlocal catalog_entry_indent, catalog_entry_key
        nonlocal catalog_entry_fields, bad
        if catalog_entry_key is None:
            return
        key = catalog_entry_key
        fields = catalog_entry_fields or {}
        catalog_entry_indent = None
        catalog_entry_key = None
        catalog_entry_fields = None
        if set(fields) != {"specifier", "version"}:
            bad = True
            return
        specifier = _strip_pnpm_quotes(fields["specifier"])
        version = _strip_pnpm_quotes(fields["version"])
        if not specifier or not version:
            bad = True
            return
        ok_spec, spec_version = _version_from_spec(specifier)
        ok_version, resolved_version = _version_from_spec(version)
        if not ok_spec or not ok_version:
            bad = True
            return
        resolved = (
            resolved_version
            if resolved_version is not None
            else spec_version
        )
        group_table = catalogs_table.setdefault(catalog_group, {})
        if key in group_table:
            bad = True
            return
        pairs.setdefault(key, []).append(resolved)
        group_table[key] = {
            "specifier": _pnpm_catalog_spec(specifier),
            "version": _pnpm_catalog_spec(version),
        }

    for raw_line in text.splitlines():
        stripped_line, unterminated = _yaml_comment_stripped(raw_line)
        if unterminated:
            bad = True
            line_text = raw_line
        elif stripped_line != raw_line and (
            _yaml_flow_bracket_outside_quotes(stripped_line)
            or stripped_line.rstrip().endswith(":")
        ):
            line_text = raw_line
        else:
            line_text = stripped_line
        stripped = line_text.strip()
        if not stripped or stripped.startswith("#"):
            continue
        leading = line_text[: len(line_text) - len(line_text.lstrip(" \t"))]
        if "\t" in leading:
            bad = True
            continue
        indent = len(leading)
        is_top = indent == 0
        if "{" in stripped or "[" in stripped:
            if _yaml_flow_prefixed_collection(stripped):
                bad = True
                continue
            flow_match = _KEY_VALUE_RE.match(stripped)
            if flow_match is not None:
                flow_value = flow_match.group(3).strip()
            elif stripped.startswith("-"):
                flow_value = stripped[1:].strip()
            elif stripped.startswith(("{", "[")):
                flow_value = stripped
            else:
                flow_value = None
            if flow_value is not None:
                if _yaml_flow_prefixed_collection(flow_value):
                    bad = True
                elif flow_value.startswith(
                    ("{", "[")
                ) and _pnpm_flow_map_duplicate_keys(flow_value):
                    bad = True
        if is_top:
            top_level_seen = True
            finish_package()
            finish_dep()
            finish_importer()
            finish_top_dep()
            finish_patched()
            finish_catalog_entry()
            package_indent = None
            importer_indent = None
            deps_section_indent = None
            dep_entry_indent = None
            importer_other_indent = None
            importer_other_name = None
            top_dep_indent = None
            top_meta_indent = None
            catalog_indent = None
            catalog_group = None
            patched_indent = None
            simple_map_seen.clear()
            catalog_group_seen.clear()
            top_dep_seen.clear()
            importer_names_seen.clear()
            package_entry_seen.clear()
            if stripped.endswith(":"):
                key = _strip_pnpm_quotes(stripped[:-1])
                key_norm = key.lower()
                if key_norm in top_level_keys_seen:
                    bad = True
                else:
                    top_level_keys_seen.add(key_norm)
                if key_norm in _PNPM_TOP_KEYS:
                    section = key_norm
                    if key_norm in _PNPM_SCALAR_SECTIONS:
                        bad = True
                    if key_norm in _PNPM_FLAT_TOP_SECTIONS:
                        saw_flat_top_section = True
                    if key_norm in _PNPM_TOP_DEP_SECTIONS:
                        saw_top_level_dep_sections = True
                    if key_norm == "specifiers":
                        saw_top_level_specifiers = True
                    if key_norm == "importers":
                        saw_importers = True
                    if key_norm == "snapshots":
                        saw_snapshots = True
                    continue
                bad = True
                continue
            match = _KEY_VALUE_RE.match(stripped)
            if match:
                key = match.group(1).lower()
                if key in top_level_keys_seen:
                    bad = True
                else:
                    top_level_keys_seen.add(key)
                if key not in _PNPM_TOP_KEYS:
                    bad = True
                    continue
                section = None
                value = match.group(3).strip()
                if key in _PNPM_FLOW_MAP_FORBIDDEN_KEYS:
                    bad = True
                if key in _PNPM_FLAT_TOP_SECTIONS:
                    saw_flat_top_section = True
                if key in _PNPM_TOP_DEP_SECTIONS:
                    saw_top_level_dep_sections = True
                if key == "specifiers":
                    saw_top_level_specifiers = True
                if key == "importers":
                    saw_importers = True
                if key == "snapshots":
                    saw_snapshots = True
                if key == "lockfileversion":
                    clean_version = _strip_pnpm_quotes(value)
                    major_match = re.match(r"^(?:v)?(\d+)", clean_version)
                    if major_match is None:
                        bad = True
                    else:
                        try:
                            lockfile_major = int(major_match.group(1))
                        except (ValueError, OverflowError):
                            bad = True
                        else:
                            scalar_table["lockfileversion"] = clean_version
                elif key == "ignoredoptionaldependencies":
                    if not _pnpm_inline_name_list_ok(value):
                        bad = True
                elif key in (
                    "packageextensionschecksum",
                    "pnpmfilechecksum",
                    "untrackedpnpmfilereadpackagehook",
                ):
                    if not value or value.startswith(("{", "[")):
                        bad = True
                    else:
                        scalar_table[key] = _strip_pnpm_quotes(value.strip())
                continue
            bad = True
            continue

        if section == "importers":
            if stripped.endswith(":"):
                key = _strip_pnpm_quotes(stripped[:-1])
                key_lower = key.lower()
                if key_lower in _PNPM_IMPORTER_DEP_SECTIONS:
                    if importer_indent is None or indent != importer_indent + 2:
                        finish_dep()
                        bad = True
                        deps_section_indent = None
                        dep_entry_indent = None
                        continue
                    finish_dep()
                    deps_section_indent = indent
                    dep_entry_indent = None
                    importer_other_indent = None
                    importer_other_name = None
                    if key_lower in importer_child_seen:
                        bad = True
                    else:
                        importer_child_seen.add(key_lower)
                    importer_dep_section_seen.clear()
                    continue
                if importer_indent is None or indent <= importer_indent:
                    finish_dep()
                    finish_importer()
                    if key_lower in importer_names_seen:
                        bad = True
                    else:
                        importer_names_seen.add(key_lower)
                    importer_name = key_lower
                    importer_indent = indent
                    deps_section_indent = None
                    dep_entry_indent = None
                    importer_other_indent = None
                    importer_other_name = None
                    continue
                if current_dep is not None and indent > current_dep[1]:
                    bad = True
                    continue
                if deps_section_indent is not None and indent <= deps_section_indent:
                    finish_dep()
                    deps_section_indent = None
                    dep_entry_indent = None
                    if (
                        indent == importer_indent + 2
                        and key_lower in _PNPM_IMPORTER_OTHER_SECTIONS
                    ):
                        if key_lower in importer_child_seen:
                            bad = True
                        else:
                            importer_child_seen.add(key_lower)
                        importer_other_indent = indent
                        importer_other_name = key_lower
                        importer_meta_headers_seen.clear()
                        importer_meta_children_seen.clear()
                        importer_meta_current_entry = None
                        if key_lower == "specifiers":
                            importer_specifier_seen.clear()
                    else:
                        bad = True
                    continue
                if deps_section_indent is not None and indent > deps_section_indent:
                    if indent != deps_section_indent + 2:
                        bad = True
                        finish_dep()
                        current_dep = None
                        continue
                    if current_dep is not None:
                        finish_dep()
                    if dep_entry_indent is None:
                        dep_entry_indent = indent
                    if not key or any(ch.isspace() for ch in key):
                        bad = True
                        current_dep = None
                    else:
                        dep_key = key.lower()
                        if dep_key in importer_dep_section_seen:
                            bad = True
                        else:
                            importer_dep_section_seen.add(dep_key)
                        current_dep = [dep_key, indent, False, False]
                        importer_dep_names.add(dep_key)
                    continue
                if importer_other_indent is not None and indent > importer_other_indent:
                    if importer_other_name in _PNPM_IMPORTER_META_SECTIONS:
                        entry = _strip_pnpm_quotes(stripped[:-1])
                        if (
                            indent == importer_other_indent + 2
                            and entry
                            and not any(ch.isspace() for ch in entry)
                        ):
                            entry_key = entry.lower()
                            if entry_key in importer_meta_headers_seen:
                                bad = True
                            else:
                                importer_meta_headers_seen.add(entry_key)
                                importer_meta_children_seen.clear()
                                importer_meta_current_entry = entry_key
                            importer_meta_entries.append(
                                (importer_other_name, entry_key)
                            )
                            continue
                    bad = True
                    continue
                if (
                    importer_indent is not None
                    and indent == importer_indent + 2
                    and key_lower in _PNPM_IMPORTER_OTHER_SECTIONS
                ):
                    if key_lower in importer_child_seen:
                        bad = True
                    else:
                        importer_child_seen.add(key_lower)
                    importer_other_indent = indent
                    importer_other_name = key_lower
                    importer_meta_headers_seen.clear()
                    importer_meta_children_seen.clear()
                    importer_meta_current_entry = None
                    if key_lower == "specifiers":
                        importer_specifier_seen.clear()
                else:
                    bad = True
                continue
            match = _KEY_VALUE_RE.match(stripped)
            if not match:
                bad = True
                continue
            key = match.group(1).strip().lower()
            value = match.group(3).strip()
            if (
                key in _PNPM_IMPORTER_META_SECTIONS
                and importer_indent is not None
                and indent == importer_indent + 2
                and value
            ):
                finish_dep()
                if deps_section_indent is not None and indent <= deps_section_indent:
                    deps_section_indent = None
                    dep_entry_indent = None
                if key in importer_child_seen:
                    bad = True
                else:
                    importer_child_seen.add(key)
                    entries = _pnpm_flow_map_raw_entries(value)
                    if entries is None or not _record_pnpm_meta_direct_flow(
                        pairs,
                        importer_name or "",
                        key,
                        value,
                        scope="importer",
                    ):
                        bad = True
                    else:
                        for entry_key in entries:
                            importer_meta_entries.append((key, entry_key))
                importer_other_indent = None
                importer_other_name = None
                importer_meta_headers_seen.clear()
                importer_meta_children_seen.clear()
                importer_meta_current_entry = None
                continue
            if re.fullmatch(r"\{\s*\}", value) and (
                importer_indent is None or indent <= importer_indent
            ):
                if key in _PNPM_IMPORTER_DEP_SECTIONS or key in _PNPM_IMPORTER_OTHER_SECTIONS:
                    bad = True
                    continue
                if key in importer_names_seen:
                    bad = True
                else:
                    importer_names_seen.add(key)
                finish_dep()
                finish_importer()
                importer_indent = None
                deps_section_indent = None
                dep_entry_indent = None
                importer_other_indent = None
                importer_other_name = None
                continue
            if importer_indent is None or indent <= importer_indent:
                bad = True
                continue
            if key in _PNPM_IMPORTER_DEP_SECTIONS:
                if re.fullmatch(r"\{\s*\}", value) and indent == importer_indent + 2:
                    if key in importer_child_seen:
                        bad = True
                    else:
                        importer_child_seen.add(key)
                    finish_dep()
                    deps_section_indent = None
                    dep_entry_indent = None
                    importer_other_indent = None
                    importer_other_name = None
                    importer_dep_section_seen.clear()
                    continue
                bad = True
                continue
            if key == "specifiers" and indent == importer_indent + 2:
                finish_dep()
                if deps_section_indent is not None and indent <= deps_section_indent:
                    deps_section_indent = None
                    dep_entry_indent = None
                importer_other_indent = None
                importer_other_name = None
                if key in importer_child_seen:
                    bad = True
                else:
                    importer_child_seen.add(key)
                importer_specifier_seen.clear()
                if not re.fullmatch(r"\{\s*\}", value):
                    bad = True
                continue
            if current_dep is not None and indent > current_dep[1]:
                if indent != current_dep[1] + 2:
                    bad = True
                    continue
                if key == "version":
                    if current_dep[2]:
                        bad = True
                    ok, version, dep_sources = _pnpm_value_identity(value)
                    if not ok:
                        bad = True
                    else:
                        pairs.setdefault(current_dep[0], []).append(version)
                        for dep_source in dep_sources:
                            pairs.record_source(
                                current_dep[0], version, dep_source
                            )
                        current_dep[2] = True
                elif key == "specifier":
                    if current_dep[3]:
                        bad = True
                        continue
                    ok_spec, spec_version, _spec_sources = (
                        _pnpm_value_identity(value)
                    )
                    if not ok_spec:
                        bad = True
                    else:
                        pairs.record_specifier(
                            current_dep[0], spec_version
                        )
                        current_dep[3] = True
                else:
                    bad = True
                continue
            if deps_section_indent is not None and indent > deps_section_indent:
                if indent != deps_section_indent + 2:
                    bad = True
                    continue
                if current_dep is not None:
                    finish_dep()
                if dep_entry_indent is None:
                    dep_entry_indent = indent
                if value.startswith(("{", "[")):
                    bad = True
                    continue
                if key in importer_dep_section_seen:
                    bad = True
                    continue
                ok, version, dep_sources = _pnpm_value_identity(value)
                if not ok:
                    bad = True
                else:
                    importer_dep_section_seen.add(key)
                    pairs.setdefault(key, []).append(version)
                    for dep_source in dep_sources:
                        pairs.record_source(key, version, dep_source)
                    importer_dep_names.add(key)
                continue
            if importer_other_indent is not None and indent > importer_other_indent:
                if importer_other_name == "specifiers":
                    if indent != importer_other_indent + 2 or not _pnpm_map_entry_ok(
                        stripped
                    ):
                        bad = True
                    else:
                        spec_key, _sep, spec_value = stripped.partition(":")
                        spec_key = _strip_pnpm_quotes(
                            spec_key.strip()
                        ).lower()
                        spec_value = _strip_pnpm_quotes(
                            spec_value.strip()
                        )
                        ok_spec, spec_version, _spec_sources = (
                            _pnpm_value_identity(spec_value)
                        )
                        if not spec_key or not ok_spec:
                            bad = True
                        elif spec_key in importer_specifier_seen:
                            bad = True
                        else:
                            importer_specifier_seen.add(spec_key)
                            pairs.record_specifier(
                                spec_key, spec_version
                            )
                elif importer_other_name in _PNPM_IMPORTER_META_SECTIONS:
                    if indent == importer_other_indent + 2:
                        if not _pnpm_map_entry_ok(stripped, allow_flow=True):
                            bad = True
                        else:
                            entry_key = _strip_pnpm_quotes(
                                match.group(1)
                            ).strip().lower()
                            if (
                                not entry_key
                                or any(ch.isspace() for ch in entry_key)
                            ):
                                bad = True
                            elif entry_key in importer_meta_headers_seen:
                                bad = True
                            else:
                                importer_meta_headers_seen.add(entry_key)
                                importer_meta_children_seen.clear()
                                importer_meta_current_entry = entry_key
                                if not _record_pnpm_meta_entry_value(
                                    pairs,
                                    "importer",
                                    importer_name or "",
                                    importer_other_name,
                                    entry_key,
                                    value,
                                ):
                                    bad = True
                            importer_meta_entries.append(
                                (importer_other_name, entry_key)
                            )
                    elif indent == importer_other_indent + 4:
                        if not _pnpm_map_entry_ok(stripped, allow_flow=True):
                            bad = True
                        else:
                            child_key = _strip_pnpm_quotes(
                                match.group(1)
                            ).strip().lower()
                            if (
                                importer_meta_current_entry is None
                                or not child_key
                                or child_key in importer_meta_children_seen
                                or not _pnpm_resolution_balance_ok(
                                    value.strip()
                                )
                            ):
                                bad = True
                            else:
                                importer_meta_children_seen.add(child_key)
                                pairs.record_meta(
                                    "importer",
                                    importer_name or "",
                                    importer_other_name,
                                    importer_meta_current_entry,
                                    child_key,
                                    _pnpm_meta_scalar_text(value),
                                )
                    else:
                        bad = True
                else:
                    bad = True
                continue
            bad = True
            continue

        if section in _PNPM_TOP_DEP_SECTIONS:
            if stripped.endswith(":"):
                if top_dep_entry is not None and indent > top_dep_entry[0]:
                    bad = True
                    continue
                finish_top_dep()
                if stripped.startswith("-"):
                    bad = True
                    continue
                key = _strip_pnpm_quotes(stripped[:-1]).strip().lower()
                if top_dep_indent is None:
                    top_dep_indent = indent
                elif indent != top_dep_indent:
                    bad = True
                    continue
                if re.fullmatch(r"[A-Za-z0-9_.@/\-]+", key) is None:
                    bad = True
                    continue
                if key in top_dep_seen:
                    bad = True
                else:
                    top_dep_seen.add(key)
                top_dep_entry = [indent, key, False, False]
                continue
            if top_dep_entry is not None and indent > top_dep_entry[0]:
                if indent != top_dep_entry[0] + 2:
                    bad = True
                    continue
                match = _KEY_VALUE_RE.match(stripped)
                if match is None:
                    bad = True
                    continue
                child_key = match.group(1).strip().lower()
                child_value = match.group(3).strip()
                if child_key not in ("specifier", "version") or child_value.startswith(
                    ("{", "[")
                ):
                    bad = True
                    continue
                if child_key == "specifier":
                    if top_dep_entry[3]:
                        bad = True
                        continue
                    top_dep_entry[3] = True
                    ok_spec, spec_version, _spec_sources = (
                        _pnpm_value_identity(child_value)
                    )
                    if not ok_spec:
                        bad = True
                        continue
                    pairs.record_specifier(
                        top_dep_entry[1], spec_version
                    )
                    continue
                if top_dep_entry[2]:
                    bad = True
                    continue
                ok, version, dep_sources = _pnpm_value_identity(child_value)
                if not ok:
                    bad = True
                    continue
                for dep_source in dep_sources or [None]:
                    top_level_deps.append(
                        (top_dep_entry[1], version, dep_source)
                    )
                top_dep_entry[2] = True
                continue
            if stripped.startswith("-"):
                bad = True
                continue
            if top_dep_entry is not None:
                finish_top_dep()
            match = _KEY_VALUE_RE.match(stripped)
            if match is None:
                bad = True
                continue
            key = match.group(1).strip().lower()
            value = match.group(3).strip()
            if top_dep_indent is None:
                top_dep_indent = indent
            elif indent != top_dep_indent:
                bad = True
                continue
            if not key or value.startswith(("{", "[")):
                bad = True
                continue
            if key in top_dep_seen:
                bad = True
                continue
            top_dep_seen.add(key)
            ok, version, dep_sources = _pnpm_value_identity(value)
            if not ok:
                bad = True
                continue
            for dep_source in dep_sources or [None]:
                top_level_deps.append((key, version, dep_source))
            continue

        if section == "patcheddependencies":
            if stripped.endswith(":"):
                if patched_entry is not None and indent > patched_entry[0]:
                    bad = True
                    continue
                finish_patched()
                if stripped.startswith("-"):
                    bad = True
                    continue
                key = _strip_pnpm_quotes(stripped[:-1])
                if patched_indent is None:
                    patched_indent = indent
                elif indent != patched_indent:
                    bad = True
                    continue
                if not key or any(ch.isspace() for ch in key):
                    bad = True
                    continue
                patched_entry = [indent, False, False, key, None, None]
                continue
            if patched_entry is not None and indent > patched_entry[0]:
                if indent != patched_entry[0] + 2:
                    bad = True
                    continue
                match = _KEY_VALUE_RE.match(stripped)
                if match is None:
                    bad = True
                    continue
                child_key = match.group(1).strip().lower()
                child_value = match.group(3).strip()
                plain_value = _strip_pnpm_quotes(child_value)
                if (
                    child_key not in ("hash", "path")
                    or child_value.startswith(("{", "["))
                    or not plain_value.strip()
                ):
                    bad = True
                    continue
                if child_key == "path":
                    if patched_entry[1]:
                        bad = True
                        continue
                    patched_entry[1] = True
                    patched_entry[5] = plain_value
                else:
                    if patched_entry[2]:
                        bad = True
                        continue
                    patched_entry[2] = True
                    patched_entry[4] = plain_value
                continue
            if stripped.startswith("-"):
                bad = True
                continue
            if patched_entry is not None:
                finish_patched()
            match = _KEY_VALUE_RE.match(stripped)
            if match is None:
                bad = True
                continue
            if patched_indent is None:
                patched_indent = indent
            elif indent != patched_indent:
                bad = True
                continue
            scalar_value = match.group(3).strip()
            scalar_key = _strip_pnpm_quotes(match.group(1))
            scalar_plain = _strip_pnpm_quotes(scalar_value)
            if (
                not scalar_key.strip()
                or scalar_value.startswith(("{", "["))
                or not scalar_plain.strip()
            ):
                bad = True
            elif scalar_key in patched_table:
                bad = True
            else:
                patched_table[scalar_key] = {
                    "hash": "",
                    "path": scalar_plain,
                }
            continue

        if section == "ignoredoptionaldependencies":
            if stripped.startswith("-") and _pnpm_list_item_ok(stripped):
                continue
            bad = True
            continue

        if section in _PNPM_SIMPLE_MAP_SECTIONS:
            if top_meta_indent is None:
                top_meta_indent = indent
            elif indent != top_meta_indent:
                bad = True
                continue
            if not _pnpm_map_entry_ok(stripped):
                bad = True
                continue
            if section == "overrides":
                override_key, _sep, override_value = stripped.partition(":")
                override_key = _strip_pnpm_quotes(override_key.strip())
                override_value = _strip_pnpm_quotes(
                    override_value.strip()
                )
                if (
                    not override_key
                    or not override_value
                    or override_key in simple_map_seen
                ):
                    bad = True
                else:
                    simple_map_seen.add(override_key)
                    overrides_table[override_key] = override_value
            elif section == "settings":
                setting_key, _sep, setting_value = stripped.partition(":")
                setting_key = _strip_pnpm_quotes(setting_key.strip())
                setting_value = _strip_pnpm_quotes(setting_value.strip())
                if (
                    not setting_key
                    or not setting_value
                    or setting_key in simple_map_seen
                ):
                    bad = True
                else:
                    simple_map_seen.add(setting_key)
                    settings_table[setting_key] = setting_value
            elif section == "specifiers":
                spec_key, _sep, spec_value = stripped.partition(":")
                spec_key = _strip_pnpm_quotes(spec_key.strip()).lower()
                spec_value = _strip_pnpm_quotes(spec_value.strip())
                ok_spec, spec_version, _spec_sources = (
                    _pnpm_value_identity(spec_value)
                )
                if (
                    not spec_key
                    or not ok_spec
                    or spec_key in simple_map_seen
                ):
                    bad = True
                else:
                    simple_map_seen.add(spec_key)
                    pairs.record_specifier(spec_key, spec_version)
            else:
                map_key, _sep, _map_value = stripped.partition(":")
                map_key = _strip_pnpm_quotes(map_key.strip())
                if map_key in simple_map_seen:
                    bad = True
                else:
                    simple_map_seen.add(map_key)
            continue

        if section == "catalogs":
            if stripped.endswith(":"):
                name = _strip_pnpm_quotes(stripped[:-1]).strip()
                if not name:
                    bad = True
                elif (
                    catalog_entry_indent is not None
                    and indent == catalog_entry_indent
                ):
                    finish_catalog_entry()
                    catalog_entry_indent = indent
                    catalog_entry_key = name.lower()
                    catalog_entry_fields = {}
                elif catalog_indent is None or indent == catalog_indent:
                    finish_catalog_entry()
                    catalog_indent = indent
                    if name in catalog_group_seen:
                        bad = True
                    else:
                        catalog_group_seen.add(name)
                    catalog_group = name
                elif (
                    indent == catalog_indent + 2
                    and catalog_group is not None
                ):
                    finish_catalog_entry()
                    catalog_entry_indent = indent
                    catalog_entry_key = name.lower()
                    catalog_entry_fields = {}
                else:
                    bad = True
                continue
            if (
                catalog_entry_indent is not None
                and indent == catalog_entry_indent + 2
            ):
                if not _pnpm_map_entry_ok(stripped):
                    bad = True
                    continue
                match = _KEY_VALUE_RE.match(stripped)
                if match is None:
                    bad = True
                    continue
                field_key = (
                    _strip_pnpm_quotes(match.group(1)).strip().lower()
                )
                field_value = _strip_pnpm_quotes(match.group(3))
                if field_key not in ("specifier", "version") or not field_value:
                    bad = True
                    continue
                if catalog_entry_fields is None:
                    catalog_entry_fields = {}
                if field_key in catalog_entry_fields:
                    bad = True
                    continue
                catalog_entry_fields[field_key] = field_value
                continue
            if catalog_entry_indent is not None:
                bad = True
                continue
            if (
                catalog_indent is None
                or catalog_group is None
                or indent != catalog_indent + 2
            ):
                bad = True
                continue
            if not _pnpm_map_entry_ok(stripped):
                bad = True
                continue
            match = _KEY_VALUE_RE.match(stripped)
            if match is None:
                bad = True
                continue
            catalog_key = _strip_pnpm_quotes(match.group(1)).strip().lower()
            catalog_value = _strip_pnpm_quotes(match.group(3))
            ok, catalog_version = _version_from_spec(catalog_value)
            if not catalog_key or not ok:
                bad = True
                continue
            group_table = catalogs_table.setdefault(catalog_group, {})
            if catalog_key in group_table:
                bad = True
                continue
            pairs.setdefault(catalog_key, []).append(catalog_version)
            group_table[catalog_key] = _pnpm_catalog_spec(catalog_value)
            continue

        if section in _PNPM_SCALAR_SECTIONS:
            bad = True
            continue

        if section is None and top_level_seen:
            bad = True
            continue

        if section in ("packages", "snapshots") or section is None:
            if stripped.endswith(":"):
                key = _strip_pnpm_quotes(stripped[:-1])
                key_lower = key.lower()
                if package_indent is not None and indent > package_indent:
                    if indent == package_indent + 2:
                        if key_lower in package_direct_fields_seen:
                            bad = True
                        else:
                            package_direct_fields_seen.add(key_lower)
                        if key_lower not in _PNPM_PACKAGE_FIELDS:
                            bad = True
                        else:
                            finish_package_block()
                            package_block_indent = indent
                            package_block_list = (
                                key_lower in _PNPM_PACKAGE_LIST_FIELDS
                            )
                            package_block_key = key_lower
                            package_meta_headers_seen.clear()
                            package_meta_children_seen.clear()
                            package_meta_current_entry = None
                            package_block_entries_seen.clear()
                    elif (
                        package_block_indent is not None
                        and indent == package_block_indent + 2
                        and package_block_key in _PNPM_PACKAGE_META_BLOCK_FIELDS
                        and not package_block_list
                    ):
                        entry = _strip_pnpm_quotes(stripped[:-1])
                        if not entry or any(ch.isspace() for ch in entry):
                            bad = True
                        elif entry.lower() in package_meta_headers_seen:
                            bad = True
                        else:
                            package_meta_headers_seen.add(entry.lower())
                            package_meta_children_seen.clear()
                            package_meta_current_entry = entry.lower()
                    else:
                        bad = True
                    continue
                if key_lower in package_entry_seen:
                    bad = True
                else:
                    package_entry_seen.add(key_lower)
                name, version, is_header, malformed, descriptor_source = (
                    _pnpm_package_header_info(
                        key, cache=pairs.pnpm_header_cache
                    )
                )
                if not is_header:
                    bare = _pnpm_bare_package_name(key)
                    if bare is None:
                        finish_package()
                        package_indent = indent
                        bad = True
                        continue
                    name = bare
                    version = None
                    malformed = False
                    descriptor_provided = False
                else:
                    descriptor_provided = version is not None or not malformed
                finish_package()
                package_indent = indent
                current = [
                    name,
                    version,
                    indent,
                    descriptor_provided,
                    _pnpm_package_meta_identity(key, version, descriptor_source),
                ]
                current_key = key
                current_sources = (
                    [descriptor_source] if descriptor_source else []
                )
                if malformed:
                    bad = True
                continue
            if package_indent is not None and stripped.startswith("-"):
                if (
                    package_block_indent is not None
                    and package_block_list
                    and indent > package_block_indent
                ):
                    continue
                bad = True
                continue
            inline_empty = re.match(r"^(?P<key>.+?):\s*\{\s*\}\s*$", stripped)
            if inline_empty and (current is None or indent <= current[2]):
                inline_key = inline_empty.group("key")
                name, version, is_header, malformed, descriptor_source = (
                    _pnpm_package_header_info(
                        inline_key, cache=pairs.pnpm_header_cache
                    )
                )
                if is_header and name is not None and not malformed:
                    entry_key = _strip_pnpm_quotes(inline_key).lower()
                    if entry_key in package_entry_seen:
                        bad = True
                    else:
                        package_entry_seen.add(entry_key)
                    finish_package()
                    package_indent = indent
                    current = [
                        name,
                        version,
                        indent,
                        True,
                        _pnpm_package_meta_identity(
                            inline_key, version, descriptor_source
                        ),
                    ]
                    current_key = _strip_pnpm_quotes(inline_key)
                    current_sources = (
                        [descriptor_source] if descriptor_source else []
                    )
                    continue
            match = _KEY_VALUE_RE.match(stripped)
            if match:
                key = match.group(1).lower()
                value = match.group(3).strip()
                if current is None or indent <= current[2]:
                    if re.fullmatch(r"\{\s*\}", value):
                        inline_key = match.group(1)
                        name, version, is_header, malformed, descriptor_source = (
                            _pnpm_package_header_info(
                                inline_key, cache=pairs.pnpm_header_cache
                            )
                        )
                        if is_header and name is not None and not malformed:
                            entry_key = _strip_pnpm_quotes(inline_key).lower()
                            if entry_key in package_entry_seen:
                                bad = True
                            else:
                                package_entry_seen.add(entry_key)
                            finish_package()
                            package_indent = indent
                            current = [
                                name,
                                version,
                                indent,
                                True,
                                _pnpm_package_meta_identity(
                                    inline_key, version, descriptor_source
                                ),
                            ]
                            current_key = _strip_pnpm_quotes(inline_key)
                            current_sources = (
                                [descriptor_source] if descriptor_source else []
                            )
                            continue
                    bad = True
                    continue
                direct_package_field = indent == current[2] + 2
                if (
                    direct_package_field
                    and key in _PNPM_PACKAGE_DEP_FIELDS
                    and (
                        value.startswith(("{", "["))
                        or _yaml_flow_prefixed_collection(value)
                    )
                    and not re.fullmatch(r"\{\s*\}", value)
                ):
                    bad = True
                    continue
                if direct_package_field:
                    if key in package_direct_fields_seen:
                        bad = True
                    else:
                        package_direct_fields_seen.add(key)
                    if key == "resolution":
                        resolution_source = _pnpm_resolution_source(value)
                        if resolution_source:
                            current_sources.append(resolution_source)
                        else:
                            bad = True
                    elif key == "tarball":
                        tarball_source = _canonical_lock_source(
                            _strip_pnpm_quotes(value)
                        )
                        if tarball_source:
                            current_sources.append(tarball_source)
                    elif key in _PNPM_PACKAGE_META_BLOCK_FIELDS:
                        owner = current[0] if current and current[0] else ""
                        version = current[1] if current and current[1] else None
                        descriptor = current[4] if current else ""
                        scope = _pnpm_meta_scope(section)
                        if value.startswith("{"):
                            if not _record_pnpm_meta_direct_flow(
                                pairs,
                                owner,
                                key,
                                value,
                                scope=scope,
                                version=version,
                                descriptor=descriptor,
                            ):
                                bad = True
                        elif value and _pnpm_resolution_balance_ok(value):
                            pairs.record_meta(
                                scope,
                                owner,
                                key,
                                "",
                                "",
                                _pnpm_meta_scalar_text(value),
                                version=version,
                                descriptor=descriptor,
                            )
                        else:
                            bad = True
                    finish_package_block()
                    package_block_indent = None
                    package_block_list = False
                    package_block_key = None
                    package_meta_current_entry = None
                    package_meta_headers_seen.clear()
                    package_meta_children_seen.clear()
                    package_block_entries_seen.clear()
                elif package_block_list:
                    bad = True
                    continue
                elif package_block_indent is None:
                    bad = True
                    continue
                if package_block_indent is not None and not package_block_list:
                    allowed_depths = (
                        (2, 4)
                        if package_block_key in _PNPM_PACKAGE_META_BLOCK_FIELDS
                        else (2,)
                    )
                    if indent - package_block_indent not in allowed_depths:
                        bad = True
                        continue
                if (
                    package_block_key in _PNPM_PACKAGE_META_BLOCK_FIELDS
                    and package_block_indent is not None
                    and indent == package_block_indent + 2
                ):
                    entry_key = _strip_pnpm_quotes(key).strip().lower()
                    if (
                        not entry_key
                        or any(ch.isspace() for ch in entry_key)
                        or entry_key in package_meta_headers_seen
                    ):
                        bad = True
                    else:
                        package_meta_headers_seen.add(entry_key)
                        package_meta_children_seen.clear()
                        package_meta_current_entry = entry_key
                        owner = current[0] if current and current[0] else ""
                        version = current[1] if current and current[1] else None
                        descriptor = current[4] if current else ""
                        scope = _pnpm_meta_scope(section)
                        if not _record_pnpm_meta_entry_value(
                            pairs,
                            scope,
                            owner,
                            package_block_key,
                            entry_key,
                            value,
                            version=version,
                            descriptor=descriptor,
                        ):
                            bad = True
                    continue
                if (
                    package_block_key in _PNPM_PACKAGE_META_BLOCK_FIELDS
                    and package_block_indent is not None
                    and indent == package_block_indent + 4
                ):
                    child_key = _strip_pnpm_quotes(key).strip().lower()
                    if (
                        package_meta_current_entry is None
                        or not child_key
                        or child_key in package_meta_children_seen
                    ):
                        bad = True
                    elif not _pnpm_resolution_balance_ok(value.strip()):
                        bad = True
                    else:
                        package_meta_children_seen.add(child_key)
                        owner = current[0] if current and current[0] else ""
                        version = current[1] if current and current[1] else None
                        descriptor = current[4] if current else ""
                        pairs.record_meta(
                            _pnpm_meta_scope(section),
                            owner,
                            package_block_key,
                            package_meta_current_entry,
                            child_key,
                            _pnpm_meta_scalar_text(value),
                            version=version,
                            descriptor=descriptor,
                        )
                    continue
                if (
                    package_block_key in _PNPM_PACKAGE_DEP_FIELDS
                    and indent - package_block_indent == 2
                    and (
                        not key
                        or value.startswith(("{", "["))
                        or _yaml_flow_prefixed_collection(value)
                    )
                ):
                    bad = True
                    continue
                if (
                    package_block_key in _PNPM_PACKAGE_DEP_FIELDS
                    and package_block_indent is not None
                    and indent == package_block_indent + 2
                    and key != "version"
                ):
                    clean_edge = _pnpm_strip_peer_suffix(value)
                    patch_sources = _pnpm_patch_hash_sources(value)
                    if patch_sources and clean_edge:
                        clean_edge = (
                            f"{clean_edge}|{'|'.join(patch_sources)}"
                        )
                    if (
                        not key
                        or not clean_edge
                        or not _pnpm_edge_value_valid(value)
                    ):
                        bad = True
                    elif key in package_block_entries_seen:
                        bad = True
                    else:
                        package_block_entries_seen.add(key)
                        pairs.record_edge(current_key, key, clean_edge)
                    continue
                if (
                    package_block_key == "resolution"
                    and package_block_indent is not None
                    and indent == package_block_indent + 2
                ):
                    if key in package_block_entries_seen:
                        bad = True
                    else:
                        package_block_entries_seen.add(key)
                    if key not in ("integrity", "tarball", "directory"):
                        bad = True
                        continue
                    raw_value = value.strip()
                    if (
                        not raw_value
                        or raw_value.startswith(("{", "["))
                        or any(ch in "{}[]" for ch in raw_value)
                    ):
                        bad = True
                        continue
                    resolution_value = _strip_pnpm_quotes(raw_value)
                    if not resolution_value:
                        bad = True
                        continue
                    current_sources.append(
                        _canonical_lock_source({key: resolution_value})
                    )
                    package_resolution_children += 1
                    continue
                if key == "version":
                    header_indent = current[2]
                    if indent == header_indent + 2:
                        clean_value = _pnpm_strip_peer_suffix(value)
                        ok, version = _version_from_spec(clean_value)
                        if not ok or version is None:
                            bad = True
                        elif current[1] is None:
                            current[1] = version
                            current[3] = True
                        elif current[1] != version:
                            bad = True
                    else:
                        bad = True
                    continue
                if indent == current[2] + 2 and key not in _PNPM_PACKAGE_FIELDS:
                    bad = True
                continue
            bad = True
            continue
        continue

    finish_package()
    finish_dep()
    finish_importer()
    finish_top_dep()
    finish_patched()
    finish_catalog_entry()
    for name, version, source in top_level_deps:
        existing = pairs.setdefault(name, [])
        if version not in existing:
            existing.append(version)
        if source:
            pairs.record_source(name, version, source)
    if lockfile_major is None or lockfile_major not in (5, 6, 9):
        bad = True
    else:
        if lockfile_major >= 9 and saw_flat_top_section:
            bad = True
        if lockfile_major < 9 and saw_snapshots:
            bad = True
    if saw_importers and (
        saw_top_level_dep_sections or saw_top_level_specifiers
    ):
        bad = True
    if catalogs_table:
        pairs.source_tables["catalogs"] = json.dumps(
            {
                group: dict(sorted(entries.items()))
                for group, entries in sorted(catalogs_table.items())
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    if patched_table:
        pairs.source_tables["patchedDependencies"] = json.dumps(
            {
                key: dict(sorted(entry.items()))
                for key, entry in sorted(patched_table.items())
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    if overrides_table:
        pairs.source_tables["overrides"] = json.dumps(
            dict(sorted(overrides_table.items())),
            sort_keys=True,
            separators=(",", ":"),
        )
    if settings_table:
        pairs.source_tables["settings"] = json.dumps(
            dict(sorted(settings_table.items())),
            sort_keys=True,
            separators=(",", ":"),
        )
    if scalar_table:
        pairs.source_tables["pnpmScalars"] = json.dumps(
            dict(sorted(scalar_table.items())),
            sort_keys=True,
            separators=(",", ":"),
        )
    if not pairs:
        bad = True
    return pairs, bad


_PNPM_WORKSPACE_DEP_SECTIONS = frozenset(
    {
        "dependencies",
        "devdependencies",
        "optionaldependencies",
        "peerdependencies",
        "catalog",
        "catalogs",
    }
)
_PNPM_WORKSPACE_RESOLUTION_SECTIONS = frozenset(
    {"overrides", "packageextensions", "patcheddependencies"}
)
_PNPM_WORKSPACE_MAX_DEPTH = 64


def _yaml_flow_bracket_outside_quotes(text: str) -> bool:
    """True when text has a YAML flow bracket outside quoted scalars."""
    quote = None
    scalar_start = True
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if quote is not None:
            if quote == '"' and char == "\\" and index + 1 < length:
                index += 2
                continue
            if char == quote:
                if (
                    quote == "'"
                    and index + 1 < length
                    and text[index + 1] == "'"
                ):
                    index += 2
                    continue
                quote = None
                scalar_start = False
            index += 1
            continue
        if char in ("'", '"') and scalar_start:
            quote = char
            index += 1
            continue
        if char in "{}[]":
            return True
        if char == ",":
            scalar_start = True
        elif char == ":" and (
            index + 1 >= length or text[index + 1].isspace()
        ):
            scalar_start = True
        elif char == "-" and (
            index == 0 or text[index - 1].isspace()
        ):
            scalar_start = True
        elif not char.isspace():
            scalar_start = False
        index += 1
    return False


def _yaml_comment_stripped(line: str):
    if "#" not in line and "'" not in line and '"' not in line:
        return line, False
    out = []
    quote = None
    scalar_start = True
    index = 0
    length = len(line)
    while index < length:
        char = line[index]
        if quote is not None:
            out.append(char)
            if quote == '"' and char == "\\" and index + 1 < length:
                out.append(line[index + 1])
                index += 2
                continue
            if char == quote:
                if (
                    quote == "'"
                    and index + 1 < length
                    and line[index + 1] == "'"
                ):
                    out.append(line[index + 1])
                    index += 2
                    continue
                quote = None
                scalar_start = False
            index += 1
            continue
        if char == "#" and (index == 0 or line[index - 1].isspace()):
            break
        if char in ("'", '"') and scalar_start:
            quote = char
            scalar_start = False
            out.append(char)
            index += 1
            continue
        out.append(char)
        if char in ("{", "[", ","):
            scalar_start = True
        elif char == ":" and (
            index + 1 >= length or line[index + 1].isspace()
        ):
            scalar_start = True
        elif char == "-" and (
            index == 0 or line[index - 1].isspace()
        ):
            scalar_start = True
        elif not char.isspace():
            scalar_start = False
        index += 1
    return "".join(out), quote is not None


def _yaml_quoted_parts(value: str):
    """(decoded_inner, rest) for a leading single/double-quoted YAML scalar."""
    if not value or value[0] not in ("'", '"'):
        return None, None
    quote = value[0]
    index = 1
    length = len(value)
    while index < length:
        char = value[index]
        if quote == '"' and char == "\\":
            if index + 1 >= length:
                return None, None
            index += 2
            continue
        if char == quote:
            if (
                quote == "'"
                and index + 1 < length
                and value[index + 1] == "'"
            ):
                index += 2
                continue
            inner = value[1:index]
            if quote == '"':
                if not _pnpm_double_quoted_escapes_ok(inner):
                    return None, None
                inner = _pnpm_unescape_double_quoted(inner)
            else:
                inner = inner.replace("''", "'")
            return inner, value[index + 1 :]
        index += 1
    return None, None


def _yaml_key_escape_bearing(content: str) -> bool:
    text = content.strip()
    if not text:
        return False
    if text[0] in ("!", "&", "*", "?"):
        return True
    if text[0] in ("'", '"'):
        quote = text[0]
        index = 1
        while index < len(text):
            char = text[index]
            if quote == '"' and char == "\\":
                return True
            if char == quote:
                if (
                    quote == "'"
                    and index + 1 < len(text)
                    and text[index + 1] == "'"
                ):
                    return True
                return False
            index += 1
        return True
    return "\\" in text.partition(":")[0]


def _yaml_value_escape_bearing(content: str) -> bool:
    """True when value text outside quotes carries a YAML anchor/alias/tag token."""
    text = content.strip()
    if not text:
        return False
    if "&" not in text and "*" not in text and "!" not in text:
        return False
    quote = None
    scalar_start = True
    index = 0
    while index < len(text):
        char = text[index]
        if quote == "'":
            if char == "'":
                if index + 1 < len(text) and text[index + 1] == "'":
                    index += 2
                    continue
                quote = None
                scalar_start = False
            index += 1
            continue
        if quote == '"':
            if char == "\\":
                index += 2
                continue
            if char == '"':
                quote = None
                scalar_start = False
            index += 1
            continue
        if char in ("'", '"') and scalar_start:
            quote = char
            scalar_start = False
            index += 1
            continue
        if char in ("&", "*", "!"):
            if index == 0:
                return True
            prev = text[index - 1]
            if prev.isspace() or prev in "[{,:(" or prev == "-":
                return True
        if char.isspace() or char in ":[{,":
            scalar_start = True
        else:
            scalar_start = False
        index += 1
    return False


def _yaml_flow_collection_end(text: str, start: int) -> int | None:
    stack = []
    quote = None
    scalar_start = True
    index = start
    length = len(text)
    while index < length:
        char = text[index]
        if quote == "'":
            if char == "'":
                if index + 1 < length and text[index + 1] == "'":
                    index += 2
                    continue
                quote = None
                scalar_start = False
            index += 1
            continue
        if quote == '"':
            if char == "\\":
                index += 2
                continue
            if char == '"':
                quote = None
                scalar_start = False
            index += 1
            continue
        if char in ("'", '"') and scalar_start:
            quote = char
            scalar_start = False
            index += 1
            continue
        if char in "{[":
            stack.append(char)
            scalar_start = True
        elif char in "}]":
            if not stack:
                return None
            opener = stack.pop()
            if (opener == "{" and char != "}") or (
                opener == "[" and char != "]"
            ):
                return None
            if not stack:
                return index
            scalar_start = False
        elif char.isspace() or char in ":,{[":
            scalar_start = True
        else:
            scalar_start = False
        index += 1
    return None


def _yaml_flow_merge_key_value_bearing_exact(value: str, depth: int = 1) -> bool:
    """Reference recursive flow-merge analysis (used for malformed fallback)."""
    if depth > _PNPM_WORKSPACE_MAX_DEPTH:
        return True
    text = value.strip()
    if not text:
        return False
    if text.startswith("{"):
        if not text.endswith("}"):
            return False
        items = _pnpm_split_inline_list(text[1:-1])
        if items is None:
            return False
        for item in items:
            part = item.strip()
            if not part:
                continue
            split = _pnpm_flow_map_entry_split(part)
            if split is None:
                key, raw_value = part, ""
            else:
                key, raw_value = split
            if _pnpm_flow_map_key_norm(key) == "<<":
                return True
            if raw_value and _yaml_flow_merge_key_value_bearing_exact(
                raw_value, depth + 1
            ):
                return True
        return False
    if text.startswith("["):
        if not text.endswith("]"):
            return False
        items = _pnpm_split_inline_list(text[1:-1])
        if items is None:
            return False
        return any(
            _yaml_flow_merge_key_value_bearing_exact(item, depth + 1)
            for item in items
        )
    return False


def _trim_span(text: str, start: int, end: int):
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


_FLOW_SPACE_CHARS = "\t\n\v\f\r "


def _flow_finalize_root(text, root, root_kind, open_index, close_index, nodes):
    if (root_kind == "{" and text[close_index] != "}") or (
        root_kind == "[" and text[close_index] != "]"
    ):
        return nodes, "unclean", None
    if root[3] < close_index or root[2]:
        root[2].append((root[3], close_index, root[4]))
    nodes[(open_index, close_index + 1)] = (root_kind, root[2])
    return nodes, "clean", close_index + 1


def _flow_parse_collection_plain(
    text: str, open_index: int, depth: int, known_end
):
    """Quote-free single-pass collection parse (fast path)."""
    limit = _PNPM_WORKSPACE_MAX_DEPTH - depth
    nodes = {}
    root_kind = text[open_index]
    root = [root_kind, open_index, [], open_index + 1, None]
    stack = [root]
    index = open_index + 1
    length = len(text)
    stop = known_end - 1 if known_end is not None else None
    while (stop is None and index < length) or (stop is not None and index < stop):
        char = text[index]
        if char == "{" or char == "[":
            if len(stack) <= limit:
                stack.append([char, index, [], index + 1, None])
            else:
                stack.append(1 if char == "{" else 0)
            index += 1
            continue
        if char == "}" or char == "]":
            if len(stack) <= 1:
                if stop is None:
                    return _flow_finalize_root(
                        text, root, root_kind, open_index, index, nodes
                    )
                return nodes, "unclean", None
            top = stack.pop()
            if type(top) is list:
                opener = top[0]
                if (opener == "{" and char != "}") or (
                    opener == "[" and char != "]"
                ):
                    return nodes, "unclean", None
                if top[3] < index or top[2]:
                    top[2].append((top[3], index, top[4]))
                nodes[(top[1], index + 1)] = (opener, top[2])
            elif (top == 1 and char != "}") or (top == 0 and char != "]"):
                return nodes, "unclean", None
            index += 1
            continue
        if char == ",":
            top = stack[-1]
            if type(top) is list:
                top[2].append((top[3], index, top[4]))
                top[3] = index + 1
                top[4] = None
            index += 1
            continue
        if char == ":":
            top = stack[-1]
            if type(top) is list and top[0] == "{" and top[4] is None:
                top[4] = index
            index += 1
            continue
        index += 1
    if stop is None:
        return nodes, "unclean", None
    if len(stack) != 1:
        return nodes, "unclean", None
    return _flow_finalize_root(text, root, root_kind, open_index, stop, nodes)


def _flow_parse_collection_quoted(
    text: str, open_index: int, depth: int, known_end
):
    """Single-pass collection parse carrying the splitter quote state."""
    limit = _PNPM_WORKSPACE_MAX_DEPTH - depth
    nodes = {}
    root_kind = text[open_index]
    root = [root_kind, open_index, [], open_index + 1, None]
    stack = [root]
    quote = None
    escaped = False
    scalar_start = True
    quote_closed = False
    index = open_index + 1
    length = len(text)
    stop = known_end - 1 if known_end is not None else None
    bound = stop if stop is not None else length
    while (stop is None and index < length) or (stop is not None and index < stop):
        char = text[index]
        if quote is not None:
            if quote == "'":
                if char == "'":
                    if index + 1 < bound and text[index + 1] == "'":
                        index += 2
                        continue
                    quote = None
                    quote_closed = True
            elif escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quote = None
                quote_closed = True
            index += 1
            continue
        if quote_closed:
            if char in _FLOW_SPACE_CHARS or (
                char > "\x7f" and char.isspace()
            ):
                index += 1
                continue
            if char not in ",:]}":
                return nodes, "unclean", None
            quote_closed = False
        if char == "{" or char == "[":
            if len(stack) <= limit:
                stack.append([char, index, [], index + 1, None])
            else:
                stack.append(1 if char == "{" else 0)
            scalar_start = True
            index += 1
            continue
        if char == "}" or char == "]":
            if len(stack) <= 1:
                if stop is None:
                    return _flow_finalize_root(
                        text, root, root_kind, open_index, index, nodes
                    )
                return nodes, "unclean", None
            top = stack.pop()
            if type(top) is list:
                opener = top[0]
                if (opener == "{" and char != "}") or (
                    opener == "[" and char != "]"
                ):
                    return nodes, "unclean", None
                if top[3] < index or top[2]:
                    top[2].append((top[3], index, top[4]))
                nodes[(top[1], index + 1)] = (opener, top[2])
            elif (top == 1 and char != "}") or (top == 0 and char != "]"):
                return nodes, "unclean", None
            scalar_start = False
            index += 1
            continue
        if char == ",":
            top = stack[-1]
            if type(top) is list:
                top[2].append((top[3], index, top[4]))
                top[3] = index + 1
                top[4] = None
            scalar_start = True
            index += 1
            continue
        if char == ":":
            top = stack[-1]
            if type(top) is list and top[0] == "{" and top[4] is None:
                top[4] = index
            scalar_start = True
            index += 1
            continue
        if char in ("'", '"') and scalar_start:
            quote = char
            escaped = False
            scalar_start = False
            index += 1
            continue
        if char not in _FLOW_SPACE_CHARS and not (
            char > "\x7f" and char.isspace()
        ):
            scalar_start = False
        index += 1
    if stop is None:
        return nodes, "unclean", None
    if quote is not None:
        return nodes, "unclosed_quote", None
    if len(stack) != 1:
        return nodes, "unclean", None
    return _flow_finalize_root(text, root, root_kind, open_index, stop, nodes)


def _flow_parse_collection(
    text: str, open_index: int, depth: int, known_end=None
):
    """Parse one flow collection span in a single pass.

    Builds per-frame item spans and first top-level colon positions for every
    frame that recursive evaluation can reach (depth + relative_nesting <=
    the depth cap), so evaluation never rescans nested text. Returns
    (nodes, status, root_end) where status is "clean", "unclosed_quote" (the
    root splitter returns None, hence False, without recursion) or "unclean"
    (the fast parser cannot guarantee parity; caller falls back to the
    reference recursive implementation).
    """
    end = known_end if known_end is not None else len(text)
    if (
        text.find("'", open_index, end) == -1
        and text.find('"', open_index, end) == -1
    ):
        return _flow_parse_collection_plain(text, open_index, depth, known_end)
    return _flow_parse_collection_quoted(text, open_index, depth, known_end)


def _flow_eval_value(text: str, start: int, end: int, depth: int, nodes):
    if depth > _PNPM_WORKSPACE_MAX_DEPTH:
        return True, True
    a, b = _trim_span(text, start, end)
    if a >= b:
        return False, True
    opener = text[a]
    if opener not in ("{", "["):
        return False, True
    closer = "}" if opener == "{" else "]"
    if text[b - 1] != closer:
        return False, True
    node = nodes.get((a, b))
    if node is None:
        return False, False
    return _flow_eval_node(text, node, depth, nodes)


def _flow_eval_node(text: str, node, depth: int, nodes):
    kind, items = node
    if kind == "[":
        for item_start, item_end, _colon in items:
            result, clean = _flow_eval_value(
                text, item_start, item_end, depth + 1, nodes
            )
            if not clean:
                return False, False
            if result:
                return True, True
        return False, True
    for item_start, item_end, colon in items:
        a, b = _trim_span(text, item_start, item_end)
        if a >= b:
            continue
        if colon is not None:
            key = text[a:colon]
            has_value = colon + 1 < b
        else:
            key = text[a:b]
            has_value = False
        if _pnpm_flow_map_key_norm(key) == "<<":
            return True, True
        if has_value:
            result, clean = _flow_eval_value(
                text, colon + 1, b, depth + 1, nodes
            )
            if not clean:
                return False, False
            if result:
                return True, True
    return False, True


def _flow_value_bearing(text: str, start: int, end: int, depth: int):
    """Fast (result, clean) for a value span; clean=False means fall back."""
    if depth > _PNPM_WORKSPACE_MAX_DEPTH:
        return True, True
    a, b = _trim_span(text, start, end)
    if a >= b:
        return False, True
    opener = text[a]
    if opener not in ("{", "["):
        return False, True
    closer = "}" if opener == "{" else "]"
    if text[b - 1] != closer:
        return False, True
    nodes, status, _root_end = _flow_parse_collection(
        text, a, depth, known_end=b
    )
    if status == "unclean":
        return False, False
    if status == "unclosed_quote":
        return False, True
    return _flow_eval_node(text, nodes[(a, b)], depth, nodes)


def _yaml_flow_merge_key_bearing(content: str, depth: int = 1) -> bool:
    """True when a flow collection in content has a nested `<<` mapping key."""
    if depth > _PNPM_WORKSPACE_MAX_DEPTH:
        return True
    text = content.strip()
    if not text:
        return False
    quote_free = "'" not in text and '"' not in text
    quote = None
    scalar_start = True
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if quote == "'":
            if char == "'":
                if index + 1 < length and text[index + 1] == "'":
                    index += 2
                    continue
                quote = None
                scalar_start = False
            index += 1
            continue
        if quote == '"':
            if char == "\\":
                index += 2
                continue
            if char == '"':
                quote = None
                scalar_start = False
            index += 1
            continue
        if char in ("'", '"') and scalar_start:
            quote = char
            scalar_start = False
            index += 1
            continue
        if char in "{[":
            if quote_free:
                nodes, status, root_end = _flow_parse_collection(
                    text, index, depth
                )
                if status == "clean":
                    result, clean = _flow_eval_node(
                        text, nodes[(index, root_end)], depth, nodes
                    )
                    if clean:
                        if result:
                            return True
                        index = root_end
                        scalar_start = False
                        continue
            end = _yaml_flow_collection_end(text, index)
            if end is not None:
                result, clean = _flow_value_bearing(text, index, end + 1, depth)
                if not clean:
                    result = _yaml_flow_merge_key_value_bearing_exact(
                        text[index : end + 1], depth
                    )
                if result:
                    return True
                index = end + 1
                scalar_start = False
                continue
            result, clean = _flow_value_bearing(text, index, length, depth)
            if not clean:
                result = _yaml_flow_merge_key_value_bearing_exact(
                    text[index:], depth
                )
            return result
        if char.isspace() or char in ":[{,":
            scalar_start = True
        else:
            scalar_start = False
        index += 1
    return False


def _yaml_scalar_value(text: str):
    value = text.strip()
    if not value:
        return None, True
    if value[0] in ("!", "&", "?") or (
        value[0] == "*" and len(value) > 1
    ):
        return None, False
    if value.startswith(("{", "[")):
        if value == "{}":
            return {}, True
        if value == "[]":
            return [], True
        return None, False
    if value[0] in ("'", '"'):
        inner, rest = _yaml_quoted_parts(value)
        if inner is None or rest.strip():
            return None, False
        return inner, True
    return value, True


def _yaml_split_key_value(text: str):
    value = text.strip()
    if not value:
        return None, None
    if value[0] in ("!", "&", "*", "?"):
        return None, None
    if value.startswith(("'", '"')):
        inner, rest = _yaml_quoted_parts(value)
        if inner is None:
            return None, None
        rest = rest.strip()
        if not rest.startswith(":"):
            return None, None
        return inner, rest[1:].strip()
    if ":" not in value:
        return None, None
    key, _sep, rest = value.partition(":")
    key = key.strip()
    if not key:
        return None, None
    return key, rest.strip()


def _yaml_root_sequence_mapping_item(stripped: str) -> bool:
    if not stripped.startswith("-"):
        return False
    item = stripped[1:].strip()
    if not item:
        return False
    quote = None
    index = 0
    length = len(item)
    while index < length:
        char = item[index]
        if quote == "'":
            if char == "'":
                if index + 1 < length and item[index + 1] == "'":
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        if quote == '"':
            if char == "\\":
                index += 2
                continue
            if char == '"':
                quote = None
            index += 1
            continue
        if char in ("'", '"') and index == 0:
            quote = char
            index += 1
            continue
        if char == ":" and (
            index + 1 == length or item[index + 1].isspace()
        ):
            return True
        index += 1
    return False


def _parse_pnpm_workspace_content(text: str):
    text = _strip_manifest_bom(text)
    entries = []
    bad = "\ufeff" in text or not _pnpm_lock_double_quoted_escapes_ok(text)
    for raw_line in text.splitlines():
        line, unterminated = _yaml_comment_stripped(raw_line)
        if unterminated:
            bad = True
        stripped = line.strip()
        if not stripped or stripped in ("---", "..."):
            continue
        leading = line[: len(line) - len(line.lstrip())]
        if "\t" in leading:
            bad = True
            continue
        if not leading and _yaml_root_sequence_mapping_item(stripped):
            bad = True
        pre_probe = (
            stripped[1:].strip() if stripped.startswith("-") else stripped
        )
        pre_key, _pre_rest = _yaml_split_key_value(pre_probe)
        if pre_key is not None and pre_key.strip() == "<<":
            bad = True
        entries.append((len(leading), stripped))
    pairs = _DependencyPairs()
    nonlocal_bad = [bad or not entries]

    def parse_scalar(raw):
        value, ok = _yaml_scalar_value(raw)
        if not ok:
            nonlocal_bad[0] = True
        return value

    def parse_map(index, end, indent, depth):
        result = {}
        while index < end:
            cur_indent, content = entries[index]
            if cur_indent < indent:
                break
            if cur_indent > indent:
                nonlocal_bad[0] = True
                index += 1
                continue
            if content.startswith("-"):
                nonlocal_bad[0] = True
                index += 1
                continue
            key, rest = _yaml_split_key_value(content)
            if not key:
                nonlocal_bad[0] = True
                index += 1
                while index < end and entries[index][0] > indent:
                    index += 1
                continue
            if key in result:
                nonlocal_bad[0] = True
            index += 1
            if rest:
                value = parse_scalar(rest)
                if index < end and entries[index][0] > indent:
                    nonlocal_bad[0] = True
                    while index < end and entries[index][0] > indent:
                        index += 1
            elif index < end and entries[index][0] > indent:
                value, index = parse_node(
                    index, end, entries[index][0], depth + 1
                )
            else:
                value = None
            result[key] = value
        return result, index

    def parse_seq(index, end, indent, depth):
        result = []
        while index < end:
            cur_indent, content = entries[index]
            if cur_indent < indent:
                break
            if cur_indent > indent:
                nonlocal_bad[0] = True
                index += 1
                continue
            if not content.startswith("-"):
                break
            rest = content[1:].strip()
            index += 1
            if rest:
                result.append(parse_scalar(rest))
                if index < end and entries[index][0] > indent:
                    nonlocal_bad[0] = True
                    while index < end and entries[index][0] > indent:
                        index += 1
            elif index < end and entries[index][0] > indent:
                value, index = parse_node(
                    index, end, entries[index][0], depth + 1
                )
                result.append(value)
            else:
                result.append(None)
        return result, index

    def parse_node(index, end, indent, depth):
        if depth > _PNPM_WORKSPACE_MAX_DEPTH:
            nonlocal_bad[0] = True
            while index < end and entries[index][0] >= indent:
                index += 1
            return {}, index
        if entries[index][1].startswith("-"):
            return parse_seq(index, end, indent, depth)
        return parse_map(index, end, indent, depth)

    def add_workspace_dep(name, raw_spec, source_context=None):
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(raw_spec, str)
            or not raw_spec.strip()
        ):
            nonlocal_bad[0] = True
            return
        spec = raw_spec.strip()
        ok, version = _version_from_spec(spec)
        if not ok:
            nonlocal_bad[0] = True
            return
        alias_target = _npm_alias_target(spec)
        dep_key = name.strip().lower()
        pairs.setdefault(dep_key, []).append(version)
        source = _manifest_url_source(spec)
        if source:
            pairs.record_source(dep_key, version, source)
        elif alias_target is not None:
            pairs.record_source(dep_key, version, f"npm:{alias_target}")
        if source_context:
            pairs.record_source(dep_key, version, source_context)

    def parse_workspace_overrides(section_value):
        table = {}
        for override_key, raw_spec in section_value.items():
            if (
                not isinstance(override_key, str)
                or not override_key.strip()
                or not isinstance(raw_spec, str)
                or not raw_spec.strip()
            ):
                nonlocal_bad[0] = True
                continue
            table[override_key.strip()] = raw_spec.strip()
        return table

    def parse_workspace_patches(section_value):
        table = {}
        for patch_key, raw_entry in section_value.items():
            if (
                not isinstance(patch_key, str)
                or not patch_key.strip()
                or any(ch.isspace() for ch in patch_key)
            ):
                nonlocal_bad[0] = True
                continue
            if isinstance(raw_entry, str):
                path = raw_entry
                if not path.strip():
                    nonlocal_bad[0] = True
                    continue
                table[patch_key] = {"hash": "", "path": path}
                continue
            if not isinstance(raw_entry, dict):
                nonlocal_bad[0] = True
                continue
            fields = {}
            for child_key, child_value in raw_entry.items():
                if not isinstance(child_key, str):
                    nonlocal_bad[0] = True
                    continue
                norm = child_key.casefold()
                if norm not in ("hash", "path") or norm in fields:
                    nonlocal_bad[0] = True
                    continue
                if (
                    not isinstance(child_value, str)
                    or not child_value.strip()
                ):
                    nonlocal_bad[0] = True
                    continue
                fields[norm] = child_value
            if "path" not in fields:
                nonlocal_bad[0] = True
                continue
            table[patch_key] = {
                "hash": fields.get("hash", ""),
                "path": fields["path"],
            }
        return table

    def parse_workspace_extensions(section_value):
        table = {}
        for ext_key, raw_ext in section_value.items():
            if (
                not isinstance(ext_key, str)
                or not ext_key.strip()
                or any(ch.isspace() for ch in ext_key)
                or not isinstance(raw_ext, dict)
            ):
                nonlocal_bad[0] = True
                continue
            ext_fields = {}
            for field_key, raw_deps in raw_ext.items():
                if not isinstance(field_key, str):
                    nonlocal_bad[0] = True
                    continue
                norm_field = field_key.casefold()
                if (
                    norm_field
                    not in _PNPM_IMPORTER_DEP_SECTIONS
                    + ("peerdependencies",)
                    or norm_field in ext_fields
                    or not isinstance(raw_deps, dict)
                ):
                    nonlocal_bad[0] = True
                    continue
                deps_out = {}
                for dep_name, raw_spec in raw_deps.items():
                    if (
                        not isinstance(dep_name, str)
                        or not dep_name.strip()
                        or not isinstance(raw_spec, str)
                        or not raw_spec.strip()
                    ):
                        nonlocal_bad[0] = True
                        continue
                    ok, _version = _version_from_spec(raw_spec.strip())
                    if not ok:
                        nonlocal_bad[0] = True
                        continue
                    deps_out[dep_name.strip()] = raw_spec.strip()
                ext_fields[norm_field] = deps_out
            table[ext_key.strip()] = ext_fields
        return table

    index = 0
    total = len(entries)
    seen_top_keys = set()
    while index < total:
        indent, content = entries[index]
        if indent != 0:
            nonlocal_bad[0] = True
            index += 1
            continue
        if content.startswith(("{", "[")):
            nonlocal_bad[0] = True
            index += 1
            continue
        if content.startswith("-"):
            nonlocal_bad[0] = True
            index += 1
            continue
        key, rest = _yaml_split_key_value(content)
        if not key:
            nonlocal_bad[0] = True
            index += 1
            continue
        index += 1
        block_start = index
        while index < total and (
            entries[index][0] > 0
            or (
                not rest
                and entries[index][0] == 0
                and entries[index][1].startswith("-")
            )
        ):
            index += 1
        block_end = index
        section = key.casefold()
        if section in seen_top_keys:
            nonlocal_bad[0] = True
        else:
            seen_top_keys.add(section)
        if (
            section not in _PNPM_WORKSPACE_DEP_SECTIONS
            and section not in _PNPM_WORKSPACE_RESOLUTION_SECTIONS
        ):
            if (
                _yaml_key_escape_bearing(content)
                or _yaml_value_escape_bearing(content)
                or _yaml_flow_merge_key_bearing(content)
                or "\\" in key
                or key.strip() == "<<"
            ):
                nonlocal_bad[0] = True
            for inner_index in range(block_start, block_end):
                _inner_indent, inner_content = entries[inner_index]
                inner_key, _inner_rest = _yaml_split_key_value(inner_content)
                if (
                    _yaml_key_escape_bearing(inner_content)
                    or _yaml_value_escape_bearing(inner_content)
                    or _yaml_flow_merge_key_bearing(inner_content)
                    or (
                        inner_key is not None
                        and inner_key.strip() == "<<"
                    )
                ):
                    nonlocal_bad[0] = True
            continue
        if rest:
            if rest == "{}" and block_start == block_end:
                section_value = {}
            else:
                nonlocal_bad[0] = True
                continue
        elif block_start < block_end:
            section_value, consumed = parse_node(
                block_start, block_end, entries[block_start][0], 1
            )
            if consumed != block_end:
                nonlocal_bad[0] = True
        else:
            section_value = {}
        if not isinstance(section_value, dict):
            nonlocal_bad[0] = True
            continue
        if section == "catalog":
            for dep_name, raw_spec in section_value.items():
                add_workspace_dep(
                    dep_name,
                    raw_spec,
                    "pnpm-workspace-catalog:default",
                )
        elif section == "catalogs":
            for group_name, group_entries in section_value.items():
                if not isinstance(group_name, str) or not isinstance(
                    group_entries, dict
                ):
                    nonlocal_bad[0] = True
                    continue
                source_context = (
                    f"pnpm-workspace-catalog:{group_name.strip()}"
                )
                for dep_name, raw_spec in group_entries.items():
                    add_workspace_dep(
                        dep_name, raw_spec, source_context
                    )
        elif section == "overrides":
            table = parse_workspace_overrides(section_value)
            if table:
                pairs.source_tables["overrides"] = json.dumps(
                    dict(sorted(table.items())),
                    sort_keys=True,
                    separators=(",", ":"),
                )
        elif section == "patcheddependencies":
            table = parse_workspace_patches(section_value)
            if table:
                pairs.source_tables["patchedDependencies"] = json.dumps(
                    {
                        patch_key: dict(sorted(entry.items()))
                        for patch_key, entry in sorted(table.items())
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                )
        elif section == "packageextensions":
            table = parse_workspace_extensions(section_value)
            if table:
                pairs.source_tables["packageExtensions"] = json.dumps(
                    {
                        ext_key: {
                            field: dict(sorted(deps.items()))
                            for field, deps in sorted(ext_fields.items())
                        }
                        for ext_key, ext_fields in sorted(table.items())
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                )
        else:
            for dep_name, raw_spec in section_value.items():
                add_workspace_dep(dep_name, raw_spec)
    return pairs, nonlocal_bad[0]


_UV_PYPROJECT_SOURCE_KEYS = frozenset(
    {
        "git",
        "url",
        "path",
        "workspace",
        "index",
        "rev",
        "tag",
        "branch",
        "subdirectory",
        "editable",
        "marker",
        "lfs",
        "extra",
    }
)
_UV_PYPROJECT_PRIMARY_KEYS = frozenset(
    {"git", "url", "path", "workspace", "index"}
)


def _uv_pyproject_source_entry(entry):
    if not isinstance(entry, dict) or not entry:
        return None, True
    if any(key not in _UV_PYPROJECT_SOURCE_KEYS for key in entry):
        return None, True
    fields = {}
    for key, value in entry.items():
        if key in ("workspace", "editable", "lfs"):
            if not isinstance(value, bool):
                return None, True
            fields[key] = value
        else:
            if not isinstance(value, str) or not value.strip():
                return None, True
            fields[key] = value
    if not (set(fields) & _UV_PYPROJECT_PRIMARY_KEYS):
        return None, True
    return _canonical_lock_source(fields), False


def _uv_pyproject_source(entry):
    if isinstance(entry, list):
        if not entry:
            return None, True
        sources = []
        for item in entry:
            source, source_bad = _uv_pyproject_source_entry(item)
            if source_bad or source is None:
                return None, True
            sources.append(source)
        return json.dumps(sorted(sources), separators=(",", ":")), False
    return _uv_pyproject_source_entry(entry)


_PYPROJECT_INDEX_IDENTITY_KEYS = frozenset(
    {"name", "url", "priority", "default", "explicit"}
)


def _pyproject_index_table_identity(value):
    """Canonical identity for [[tool.poetry.source]] / [[tool.uv.index]]."""
    if isinstance(value, dict):
        entries = [value]
    elif isinstance(value, list):
        entries = value
    else:
        return None, True
    normalized = []
    for item in entries:
        if not isinstance(item, dict):
            return None, True
        if set(item) - _PYPROJECT_INDEX_IDENTITY_KEYS:
            return None, True
        name = item.get("name")
        url = item.get("url")
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(url, str)
            or not url.strip()
        ):
            return None, True
        entry = {
            "name": name.strip(),
            "url": _canonical_lock_source(url),
        }
        if "priority" in item:
            priority = item.get("priority")
            if not isinstance(priority, str) or not priority.strip():
                return None, True
            entry["priority"] = priority.strip()
        for key in ("default", "explicit"):
            if key in item:
                flag = item.get(key)
                if not isinstance(flag, bool):
                    return None, True
                entry[key] = flag
        normalized.append(entry)
    if not normalized:
        return None, False
    normalized.sort(
        key=lambda entry: (
            entry["name"],
            entry["url"] or "",
            json.dumps(entry, sort_keys=True, separators=(",", ":")),
        )
    )
    return (
        json.dumps(normalized, sort_keys=True, separators=(",", ":")),
        False,
    )


# Dependency keys whose effect is already carried by version/source
# comparison; every other accepted inline key is recorded as a constraint token.
_INLINE_DEP_HANDLED_KEYS = frozenset(
    {
        "version",
        "path",
        "git",
        "url",
        "branch",
        "tag",
        "rev",
        "subdirectory",
        "workspace",
        "registry",
        "source",
    }
)


_INLINE_FALLBACK_MAX_DEPTH = 64


def _inline_constraint_fallback_token(value, depth: int = 0) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return hex(value)
    if depth >= _INLINE_FALLBACK_MAX_DEPTH:
        return f"<{type(value).__name__}:depth>"
    if isinstance(value, list):
        members = ",".join(
            _inline_constraint_fallback_token(item, depth + 1) for item in value
        )
        return f"[{members}]"
    if isinstance(value, tuple):
        members = ",".join(
            _inline_constraint_fallback_token(item, depth + 1) for item in value
        )
        if len(value) == 1:
            members += ","
        return f"({members})"
    if isinstance(value, dict):
        # Render each key/value once: sorting and joining from the cached
        # strings keeps a depth-d nested dict linear instead of exponential.
        rendered = [
            (
                _inline_constraint_fallback_token(key, depth + 1),
                _inline_constraint_fallback_token(item, depth + 1),
            )
            for key, item in value.items()
        ]
        rendered.sort()
        return "{" + ",".join(key + ":" + item for key, item in rendered) + "}"
    try:
        return repr(value)
    except (ValueError, RecursionError):
        return f"<{type(value).__name__}:unrepresentable>"


def _inline_constraint_repr_key(value) -> str:
    try:
        return repr(value)
    except (ValueError, RecursionError):
        return _inline_constraint_fallback_token(value)


def _inline_constraint_scalar(value) -> str:
    if isinstance(value, str):
        return json.dumps(re.sub(r"\s+", " ", value.strip()))
    if isinstance(value, list):
        try:
            ordered = sorted(value)
        except TypeError:
            ordered = sorted(value, key=_inline_constraint_repr_key)
        try:
            return json.dumps(ordered)
        except (TypeError, ValueError):
            try:
                return repr(ordered)
            except (ValueError, RecursionError):
                return _inline_constraint_fallback_token(ordered)
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        try:
            return repr(value)
        except (ValueError, RecursionError):
            return _inline_constraint_fallback_token(value)


def _constraint_token(field: str, value) -> str:
    return f"{field}={_inline_constraint_scalar(value)}"


def _inline_constraint_tokens(spec: dict) -> list[str]:
    tokens = []
    for field in sorted(spec):
        if field not in _INLINE_DEP_KEYS or field in _INLINE_DEP_HANDLED_KEYS:
            continue
        tokens.append(_constraint_token(field, spec[field]))
    return tokens


# Depth-990 [tool.*] tables stay valid; deeper tool tables fail closed.
_TOML_TOOL_WALK_MAX_DEPTH = 990


def _parse_toml_content(text: str):
    text = _strip_manifest_bom(text)
    try:
        doc = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError, RecursionError):
        return {}, True
    if not isinstance(doc, dict):
        return {}, True
    pairs = _DependencyPairs()
    bad = False
    uv_sources: dict[str, list[str]] = {}
    source_tables: dict[str, str] = {}

    def add_spec(name, value):
        nonlocal bad
        if not isinstance(name, str) or not name.strip():
            bad = True
            return
        if isinstance(value, str):
            ok, version = _version_from_spec(value, pep440=True)
            if not ok:
                bad = True
                return
            dist_name = _python_dist_name(name)
            pairs.setdefault(dist_name, []).append(version)
            pairs.record_source(
                dist_name, version, _python_spec_source(value)
            )
        elif isinstance(value, dict):
            if any(field not in _INLINE_DEP_KEYS for field in value):
                bad = True
            source, source_bad = _inline_dep_source(value)
            if source_bad:
                bad = True
            dist_name = _python_dist_name(name)
            if "version" in value:
                version_spec = value.get("version")
                if not isinstance(version_spec, str):
                    bad = True
                    return
                ok, version = _version_from_spec(version_spec, pep440=True)
                if not ok:
                    bad = True
                    return
                pairs.setdefault(dist_name, []).append(version)
                pairs.record_source(dist_name, version, source)
            else:
                pairs.setdefault(dist_name, []).append(None)
                pairs.record_source(dist_name, None, source)
            for token in _inline_constraint_tokens(value):
                pairs.record_marker(dist_name, token)
        else:
            bad = True

    def add_list(items):
        nonlocal bad
        if not isinstance(items, list):
            bad = True
            return
        for item in items:
            if isinstance(item, str):
                parsed, ok = _parse_requirement_item(item)
                if not ok:
                    bad = True
                    continue
                source = _requirement_item_source(item)
                editable_path = _editable_path_provenance(item)
                marker = _requirement_marker_tail(item)
                extras_marker = _requirement_extras_token(item)
                for name, version in parsed:
                    pairs.setdefault(name, []).append(version)
                    pairs.record_source(name, version, source)
                    if marker:
                        pairs.record_marker(name, marker)
                    if extras_marker:
                        pairs.record_marker(name, extras_marker)
                    if editable_path:
                        pairs.editable_provenance.setdefault(
                            name, set()
                        ).add(editable_path)
            elif isinstance(item, dict):
                if set(item.keys()) <= {"include-group"} and isinstance(
                    item.get("include-group"), str
                ):
                    continue
                bad = True
            else:
                bad = True

    def add_mapping(table, allow_group_lists=False):
        nonlocal bad
        if not isinstance(table, dict):
            bad = True
            return
        for name, value in table.items():
            if isinstance(value, list):
                if allow_group_lists:
                    add_list(value)
                else:
                    bad = True
                continue
            add_spec(name, value)

    def add_pep_section(section):
        nonlocal bad
        if "dependencies" in section:
            value = section.get("dependencies")
            if isinstance(value, list):
                add_list(value)
            elif isinstance(value, dict):
                add_mapping(value)
            else:
                bad = True
        if "optional-dependencies" in section:
            optional = section.get("optional-dependencies")
            if not isinstance(optional, dict):
                bad = True
            else:
                for items in optional.values():
                    add_list(items)

    project = doc.get("project")
    if project is not None:
        if not isinstance(project, dict):
            bad = True
        else:
            add_pep_section(project)
    dep_groups = doc.get("dependency-groups")
    if dep_groups is not None:
        if not isinstance(dep_groups, dict):
            bad = True
        else:
            for items in dep_groups.values():
                add_list(items)
    build_system = doc.get("build-system")
    if build_system is not None:
        if not isinstance(build_system, dict):
            bad = True
        elif "requires" in build_system:
            add_list(build_system.get("requires"))
    tool = doc.get("tool")
    if tool is not None:
        if not isinstance(tool, dict):
            bad = True
        else:
            poetry = tool.get("poetry")
            if isinstance(poetry, dict):
                groups = poetry.get("group")
                if isinstance(groups, dict) and any(
                    not isinstance(group, dict) for group in groups.values()
                ):
                    bad = True

            stack = [(iter(tool.items()), (), 0)]
            while stack:
                iterator, path, depth = stack[-1]
                try:
                    key, value = next(iterator)
                except StopIteration:
                    stack.pop()
                    continue
                if (
                    key == "dependency-groups"
                    and len(path) >= 2
                    and path[0] == "hatch"
                    and path[1] == "envs"
                ):
                    continue
                if key == "sources" and path == ("uv",):
                    if not isinstance(value, dict):
                        bad = True
                    else:
                        for raw_name, entry in value.items():
                            if (
                                not isinstance(raw_name, str)
                                or not raw_name.strip()
                            ):
                                bad = True
                                continue
                            source, source_bad = _uv_pyproject_source(
                                entry
                            )
                            if source_bad or not source:
                                bad = True
                                continue
                            uv_sources.setdefault(
                                _python_dist_name(raw_name), []
                            ).append(source)
                    continue
                if path == ("uv",) and key in (
                    "override-dependencies",
                    "constraint-dependencies",
                ):
                    if isinstance(value, list):
                        add_list(value)
                    else:
                        bad = True
                    continue
                if path == ("poetry",) and key == "source":
                    identity, table_bad = (
                        _pyproject_index_table_identity(value)
                    )
                    if table_bad:
                        bad = True
                    if identity:
                        source_tables["poetry.source"] = identity
                    continue
                if path == ("uv",) and key == "index":
                    identity, table_bad = (
                        _pyproject_index_table_identity(value)
                    )
                    if table_bad:
                        bad = True
                    if identity:
                        source_tables["uv.index"] = identity
                    continue
                if key in _TOOL_DEP_KEYS:
                    if isinstance(value, dict):
                        if path and path[0] == "poetry":
                            # Poetry's [tool.poetry.dependencies]
                            # python constraint is the interpreter
                            # range, not a package dependency.
                            value = {
                                dep: spec
                                for dep, spec in value.items()
                                if dep != "python"
                            }
                        add_mapping(
                            value,
                            allow_group_lists=key
                            in (
                                "dev-dependencies",
                                "optional-dependencies",
                                "dependency-groups",
                            ),
                        )
                    elif isinstance(value, list):
                        add_list(value)
                    else:
                        bad = True
                    continue
                if isinstance(value, dict):
                    if depth + 1 > _TOML_TOOL_WALK_MAX_DEPTH:
                        return {}, True
                    stack.append(
                        (iter(value.items()), path + (key,), depth + 1)
                    )
                elif isinstance(value, list):
                    children = [
                        item for item in value if isinstance(item, dict)
                    ]
                    if children:
                        if depth + 1 > _TOML_TOOL_WALK_MAX_DEPTH:
                            return {}, True
                        for item in reversed(children):
                            stack.append(
                                (iter(item.items()), path + (key,), depth + 1)
                            )
    for section_name in ("dependencies", "dev-dependencies", "optional-dependencies"):
        if section_name in doc:
            value = doc.get(section_name)
            if isinstance(value, dict):
                add_mapping(value)
            elif isinstance(value, list):
                add_list(value)
            else:
                bad = True
    for key, value in doc.items():
        key_lower = str(key).lower()
        if key_lower in (
            "project",
            "tool",
            "build-system",
            "dependency-groups",
            "workspace",
            "package",
            "dependencies",
            "dev-dependencies",
            "optional-dependencies",
        ):
            continue
        if key_lower in _METADATA_KEYS:
            continue
        if isinstance(value, str):
            add_spec(key, value)
    for dep_name, sources in uv_sources.items():
        versions = pairs.get(dep_name)
        if versions:
            for version in dict.fromkeys(versions):
                for source in sources:
                    pairs.record_source(dep_name, version, source)
        else:
            pairs.setdefault(dep_name, []).append(None)
            for source in sources:
                pairs.record_source(dep_name, None, source)
    pairs.source_tables = source_tables
    return pairs, bad


_UV_SOURCE_KEYS = frozenset({"registry", "git", "url", "path"})
_POETRY_KNOWN_SOURCE_TYPES = frozenset({"legacy", "git", "url"})
_POETRY_LOCAL_SOURCE_TYPES = frozenset({"directory", "file"})
_POETRY_SOURCE_COMPANION_KEYS = frozenset(
    {"url", "reference", "resolved_reference", "subdirectory"}
)


def _classify_lock_source(source) -> tuple[bool, bool]:
    """Return (is_local, is_valid) for a poetry/uv lock package source dict."""
    if not isinstance(source, dict):
        return False, False
    keys = set(source.keys())
    if "type" in keys:
        source_type = source.get("type")
        if not isinstance(source_type, str):
            return False, False
        if (keys - {"type"}) - _POETRY_SOURCE_COMPANION_KEYS:
            return False, False
        if source_type in _POETRY_LOCAL_SOURCE_TYPES:
            return True, True
        if source_type in _POETRY_KNOWN_SOURCE_TYPES:
            return False, True
        return False, False
    if keys in ({"editable"}, {"virtual"}, {"directory"}):
        value = source[next(iter(keys))]
        if isinstance(value, str) and value.strip():
            return True, True
        return False, False
    for primary in _UV_SOURCE_KEYS:
        if keys == {primary} or keys == {primary, "subdirectory"}:
            if not isinstance(source.get(primary), str):
                return False, False
            if "subdirectory" in keys and not isinstance(
                source.get("subdirectory"), str
            ):
                return False, False
            return False, True
    return False, False


def _lock_artifact_url_identity(url) -> str | None:
    """Normalized artifact URL identity: scheme, host and filename only."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return None
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return None
    netloc = (parsed.netloc or "").strip().lower()
    if not netloc or not parsed.path:
        return None
    basename = parsed.path.rsplit("/", 1)[-1]
    if not basename:
        return None
    return f"artifact:{scheme}://{netloc}/{basename}"


def _json_sorted_value(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None


def _record_python_lock_edges(pairs, package, version, raw, *, uv):
    if raw is None:
        pairs.record_package(package, version)
        return False
    entries: list[tuple[str, str]] = []
    bad = False
    if uv:
        if isinstance(raw, dict):
            for dep_name, spec in raw.items():
                if not isinstance(dep_name, str) or not dep_name.strip():
                    bad = True
                    continue
                constraint = _json_sorted_value(spec)
                if constraint is None:
                    bad = True
                    continue
                entries.append((_python_dist_name(dep_name), constraint))
        elif isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    bad = True
                    continue
                dep_name = item.get("name")
                if not isinstance(dep_name, str) or not dep_name.strip():
                    bad = True
                    continue
                extra = {
                    field: value
                    for field, value in item.items()
                    if field != "name"
                }
                constraint = _json_sorted_value(extra) if extra else ""
                if constraint is None:
                    bad = True
                    continue
                entries.append((_python_dist_name(dep_name), constraint))
        else:
            bad = True
    elif isinstance(raw, dict):
        for dep_name, spec in raw.items():
            if not isinstance(dep_name, str) or not dep_name.strip():
                bad = True
                continue
            dep = _python_dist_name(dep_name)
            if isinstance(spec, str):
                constraint = spec.strip()
                if not constraint:
                    bad = True
                    continue
                entries.append((dep, constraint))
            elif isinstance(spec, (dict, list)):
                items = spec if isinstance(spec, list) else [spec]
                for item in items:
                    if isinstance(item, str):
                        constraint = item.strip()
                        if not constraint:
                            bad = True
                            continue
                        entries.append((dep, constraint))
                    elif isinstance(item, dict):
                        constraint = _json_sorted_value(item)
                        if constraint is None:
                            bad = True
                            continue
                        entries.append((dep, constraint))
                    else:
                        bad = True
            else:
                bad = True
    else:
        bad = True
    if bad:
        return True
    pairs.record_package(package, version)
    for dependency, constraint in entries:
        pairs.record_package_edge(package, version, dependency, constraint)
    return False


def _record_uv_group_edges(pairs, package, version, raw, table_name) -> bool:
    if not isinstance(raw, dict):
        return True
    bad = False
    for group, items in raw.items():
        if not isinstance(group, str) or not group.strip():
            bad = True
            continue
        if not isinstance(items, list):
            bad = True
            continue
        for item in items:
            if not isinstance(item, dict):
                bad = True
                continue
            if "group" in item or "table" in item:
                bad = True
                continue
            dep_name = item.get("name")
            if not isinstance(dep_name, str) or not dep_name.strip():
                bad = True
                continue
            extra = {
                field: value
                for field, value in item.items()
                if field != "name"
            }
            constraint = _json_sorted_value(
                {"table": table_name, "group": group, **extra}
            )
            if constraint is None:
                bad = True
                continue
            pairs.record_package_edge(
                package, version, _python_dist_name(dep_name), constraint
            )
    return bad


def _parse_poetry_lock_content(text: str, *, uv: bool = False):
    text = _strip_manifest_bom(text)
    try:
        doc = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError, RecursionError):
        return {}, True
    if not isinstance(doc, dict):
        return {}, True
    package_present = "package" in doc
    packages = doc.get("package", [])
    if not isinstance(packages, list):
        return {}, True
    pairs = _DependencyPairs()
    bad = False
    metadata_files: dict[str, list[str]] = {}
    matched_metadata_keys: set[str] = set()
    if uv:
        pairs.uv_artifact_provenance = True
        uv_version = doc.get("version")
        if (
            not package_present
            or not isinstance(uv_version, int)
            or isinstance(uv_version, bool)
            or uv_version <= 0
        ):
            bad = True
    else:
        metadata = doc.get("metadata")
        if metadata is not None and not isinstance(metadata, dict):
            bad = True
        lock_version = (
            metadata.get("lock-version") if isinstance(metadata, dict) else None
        )
        if (
            isinstance(metadata, dict)
            and "lock-version" in metadata
            and not isinstance(lock_version, str)
        ):
            bad = True
        has_poetry_evidence = (
            package_present
            or (
                isinstance(lock_version, str)
                and bool(lock_version.strip())
            )
        )
        if not packages and not has_poetry_evidence:
            bad = True
        if isinstance(metadata, dict) and "files" in metadata:
            raw_metadata_files = metadata.get("files")
            if not isinstance(raw_metadata_files, dict):
                bad = True
            else:
                for raw_name, raw_entries in raw_metadata_files.items():
                    if not isinstance(raw_name, str) or not raw_name.strip():
                        bad = True
                        continue
                    if not isinstance(raw_entries, list):
                        bad = True
                        continue
                    dist_key = _python_dist_name(raw_name)
                    bucket = metadata_files.setdefault(dist_key, [])
                    for item in raw_entries:
                        if not isinstance(item, dict):
                            bad = True
                            continue
                        digest = item.get("hash")
                        if not isinstance(digest, str) or not digest.strip():
                            bad = True
                            continue
                        file_name = item.get("file")
                        if file_name is not None and (
                            not isinstance(file_name, str)
                            or not file_name.strip()
                        ):
                            bad = True
                            continue
                        if digest.strip() not in bucket:
                            bucket.append(digest.strip())
    for entry in packages:
        if not isinstance(entry, dict):
            bad = True
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            bad = True
            continue
        key = _python_dist_name(name)
        source = entry.get("source")
        source_identity = None
        is_local = False
        if source is not None:
            source_local, source_valid = _classify_lock_source(source)
            is_local = source_local
            if not source_valid:
                bad = True
            else:
                source_identity = _canonical_lock_source(source)
        if "develop" in entry:
            develop = entry.get("develop")
            if develop is True:
                is_local = True
            elif develop is not False:
                bad = True
        files_hashes = []
        files = entry.get("files")
        if files is not None:
            if not isinstance(files, list):
                bad = True
            else:
                for item in files:
                    if not isinstance(item, dict):
                        bad = True
                        continue
                    digest = item.get("hash")
                    if not isinstance(digest, str) or not digest.strip():
                        bad = True
                        continue
                    if digest.strip() not in files_hashes:
                        files_hashes.append(digest.strip())
        artifact_sources = []
        artifact_entries = []
        sdist = entry.get("sdist")
        if sdist is not None:
            artifact_entries.append(sdist)
        wheels = entry.get("wheels")
        if wheels is not None:
            if not isinstance(wheels, list):
                bad = True
            else:
                artifact_entries.extend(wheels)
        for item in artifact_entries:
            if not isinstance(item, dict):
                bad = True
                continue
            digest = item.get("hash")
            if not isinstance(digest, str) or not digest.strip():
                bad = True
            elif digest.strip() not in files_hashes:
                files_hashes.append(digest.strip())
            identity = _lock_artifact_url_identity(item.get("url"))
            if identity is None:
                bad = True
            elif identity not in artifact_sources:
                artifact_sources.append(identity)
            size = item.get("size")
            if size is not None and (
                not isinstance(size, int)
                or isinstance(size, bool)
                or size < 0
            ):
                bad = True
        if key in metadata_files:
            matched_metadata_keys.add(key)
        for digest in metadata_files.get(key, []):
            if digest not in files_hashes:
                files_hashes.append(digest)
        if is_local:
            pairs.setdefault(key, []).append(None)
            pairs.record_source(key, None, source_identity)
            for artifact_source in artifact_sources:
                pairs.record_source(key, None, artifact_source)
            for digest in files_hashes:
                pairs.record_hash(key, None, digest)
            continue
        version = entry.get("version")
        if not isinstance(version, str):
            bad = True
            continue
        ok, parsed = _version_from_spec(version, pep440=True)
        if not ok or parsed is None:
            bad = True
            continue
        pairs.setdefault(key, []).append(parsed)
        pairs.record_source(key, parsed, source_identity)
        for artifact_source in artifact_sources:
            pairs.record_source(key, parsed, artifact_source)
        for digest in files_hashes:
            pairs.record_hash(key, parsed, digest)
        edge_bad = _record_python_lock_edges(
            pairs, key, parsed, entry.get("dependencies"), uv=uv
        )
        if uv:
            for table_name in ("optional-dependencies", "dev-dependencies"):
                if table_name in entry and _record_uv_group_edges(
                    pairs, key, parsed, entry[table_name], table_name
                ):
                    edge_bad = True
        if edge_bad:
            bad = True
            if uv:
                pairs.package_edges.pop((key, parsed), None)
    if any(key not in matched_metadata_keys for key in metadata_files):
        bad = True
    return pairs, bad


_PIPFILE_SOURCE_KEYS = (
    "git",
    "ref",
    "path",
    "file",
    "editable",
    "url",
    "resolved",
    "index",
)
_PIPFILE_INLINE_CONSTRAINT_KEYS = ("extras", "markers")
_PIPFILE_ALLOWED_KEYS = frozenset(
    {"version", "extras", "markers", *_PIPFILE_SOURCE_KEYS}
)
_PIPFILE_LOCK_ALLOWED_KEYS = frozenset(
    {"version", "hashes", "extras", "markers", *_PIPFILE_SOURCE_KEYS}
)


def _pipfile_constraint_tokens(spec: dict) -> list[str]:
    return [
        _constraint_token(field, spec[field])
        for field in _PIPFILE_INLINE_CONSTRAINT_KEYS
        if field in spec
    ]


def _pipfile_source(spec, accepted_keys=_PIPFILE_ALLOWED_KEYS):
    if not isinstance(spec, dict):
        return None, False
    fields = {}
    bad = False
    if any(key not in accepted_keys for key in spec):
        bad = True
    for key in _PIPFILE_SOURCE_KEYS:
        if key not in spec:
            continue
        value = spec[key]
        if key == "editable":
            if not isinstance(value, bool):
                bad = True
                continue
        elif not isinstance(value, str) or not value.strip():
            bad = True
            continue
        fields[key] = value
    if not fields:
        return None, bad
    return _canonical_lock_source(fields), bad


_PIPFILE_SOURCE_TABLE_KEYS = frozenset({"name", "url", "verify_ssl"})


def _pipfile_source_table_identity(doc):
    """Canonical identity for a Pipfile [[source]] table."""
    raw = doc.get("source")
    if raw is None:
        return None, False
    if not isinstance(raw, list):
        return None, True
    entries = []
    for item in raw:
        if not isinstance(item, dict):
            return None, True
        if set(item) - _PIPFILE_SOURCE_TABLE_KEYS:
            return None, True
        name = item.get("name")
        url = item.get("url")
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(url, str)
            or not url.strip()
        ):
            return None, True
        entry = {
            "name": name.strip(),
            "url": _canonical_lock_source(url),
        }
        verify_ssl = item.get("verify_ssl", True)
        if not isinstance(verify_ssl, bool):
            return None, True
        entry["verify_ssl"] = verify_ssl
        entries.append(entry)
    if not entries:
        return None, False
    entries.sort(
        key=lambda entry: (
            entry["name"],
            entry["url"] or "",
            json.dumps(entry, sort_keys=True, separators=(",", ":")),
        )
    )
    return json.dumps(entries, sort_keys=True, separators=(",", ":")), False


def _parse_pipfile_lock_content(text: str):
    text = _strip_manifest_bom(text)
    try:
        doc = json.loads(text)
    except (json.JSONDecodeError, RecursionError, ValueError):
        return {}, True
    if not isinstance(doc, dict):
        return {}, True
    pairs = _DependencyPairs()
    bad = False
    meta = doc.get("_meta")
    if meta is not None:
        if not isinstance(meta, dict):
            bad = True
        else:
            meta_sources = meta.get("sources")
            if meta_sources is not None:
                identity, sources_bad = _pipfile_source_table_identity(
                    {"source": meta_sources}
                )
                if sources_bad:
                    bad = True
                elif identity:
                    pairs.source_tables[
                        "pipfile_lock.meta_sources"
                    ] = identity
    found = False
    for section in ("default", "develop"):
        table = doc.get(section)
        if table is None:
            continue
        if not isinstance(table, dict):
            bad = True
            continue
        found = True
        for name, spec in table.items():
            if not isinstance(name, str) or not name.strip() or not isinstance(spec, dict):
                bad = True
                continue
            key = _python_dist_name(name)
            source, source_bad = _pipfile_source(spec, _PIPFILE_LOCK_ALLOWED_KEYS)
            if source_bad:
                bad = True
            for token in _pipfile_constraint_tokens(spec):
                pairs.record_marker(key, token)
            hashes = []
            if "hashes" in spec:
                raw_hashes = spec.get("hashes")
                if not isinstance(raw_hashes, list):
                    bad = True
                else:
                    for item in raw_hashes:
                        if not isinstance(item, str) or not item.strip():
                            bad = True
                            continue
                        if item.strip() not in hashes:
                            hashes.append(item.strip())
            if "version" not in spec:
                pairs.setdefault(key, []).append(None)
                pairs.record_source(key, None, source)
                for digest in hashes:
                    pairs.record_hash(key, None, digest)
                continue
            raw = spec.get("version")
            if not isinstance(raw, str):
                bad = True
                continue
            ok, parsed = _version_from_spec(raw, pep440=True)
            if not ok:
                bad = True
                continue
            pairs.setdefault(key, []).append(parsed)
            pairs.record_source(key, parsed, source)
            for digest in hashes:
                pairs.record_hash(key, parsed, digest)
            pairs.record_version_name(parsed, key)
    if not found:
        return {}, True
    return pairs, bad


def _parse_pipfile_content(text: str):
    text = _strip_manifest_bom(text)
    try:
        doc = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError, RecursionError):
        return {}, True
    if not isinstance(doc, dict):
        return {}, True
    pairs = _DependencyPairs()
    bad = False
    source_table, source_table_bad = _pipfile_source_table_identity(doc)
    if source_table_bad:
        bad = True
    if source_table:
        pairs.source_tables["pipfile.source"] = source_table
    found = False
    for section in ("packages", "dev-packages"):
        table = doc.get(section)
        if table is None:
            continue
        if not isinstance(table, dict):
            bad = True
            continue
        found = True
        for name, spec in table.items():
            if not isinstance(name, str) or not name.strip():
                bad = True
                continue
            key = _python_dist_name(name)
            if isinstance(spec, str):
                ok, parsed = _version_from_spec(spec, pep440=True)
                if not ok:
                    bad = True
                    continue
                pairs.setdefault(key, []).append(parsed)
                if source_table:
                    pairs.record_source(key, parsed, source_table)
            elif isinstance(spec, dict):
                source, source_bad = _pipfile_source(spec, _PIPFILE_ALLOWED_KEYS)
                if source_bad:
                    bad = True
                for token in _pipfile_constraint_tokens(spec):
                    pairs.record_marker(key, token)
                if "version" in spec:
                    raw = spec.get("version")
                    if not isinstance(raw, str):
                        bad = True
                        continue
                    ok, parsed = _version_from_spec(raw, pep440=True)
                    if not ok:
                        bad = True
                        continue
                    pairs.setdefault(key, []).append(parsed)
                    pairs.record_source(key, parsed, source)
                    if source_table:
                        pairs.record_source(key, parsed, source_table)
                else:
                    pairs.setdefault(key, []).append(None)
                    pairs.record_source(key, None, source)
                    if source_table:
                        pairs.record_source(key, None, source_table)
            else:
                bad = True
    if not found:
        return {}, True
    return pairs, bad


def _parse_manifest_content(text: str, kind: str, path: str | None = None, *, npm_prior=None):
    if kind == "npm":
        return _parse_npm_content(text)
    if kind == "npm_lock":
        return _parse_npm_lock_content(text, prior=npm_prior)
    if kind == "cargo":
        return _parse_cargo_content(text)
    if kind == "cargo_lock":
        return _parse_cargo_lock_content(text)
    if kind == "yarn":
        return _parse_yarn_content(text)
    if kind == "pnpm":
        return _parse_pnpm_content(text)
    if kind == "pnpm_workspace":
        return _parse_pnpm_workspace_content(text)
    if kind in ("poetry_lock", "uv_lock"):
        return _parse_poetry_lock_content(text, uv=(kind == "uv_lock"))
    if kind == "pipfile_lock":
        return _parse_pipfile_lock_content(text)
    if kind == "pipfile":
        return _parse_pipfile_content(text)
    if kind == "toml":
        return _parse_toml_content(text)
    if kind in _LINE_MANIFEST_KINDS:
        return _manifest_pairs_for_lines(text.splitlines(), kind)
    return {}, True


_LOCKFILE_MANIFEST_KINDS = frozenset(
    {
        "npm_lock",
        "cargo_lock",
        "yarn",
        "pnpm",
        "poetry_lock",
        "uv_lock",
        "pipfile_lock",
        "go_sum",
    }
)


_UV_NON_REGISTRY_SOURCE_KEYS = frozenset({"git", "url", "path", "workspace"})


def _is_http_index_url(url) -> bool:
    """True when a Pipfile [[source]] URL is an http(s) index URL with a host."""
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url.strip())
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        return False
    return parsed.scheme.lower() in ("http", "https") and bool(hostname)


def _is_registry_index_source(source, kind: str) -> bool:
    """True when a provenance source identity is a registry index source."""
    if not isinstance(source, str):
        return False
    try:
        parsed = json.loads(source)
    except (TypeError, ValueError):
        return False
    if kind == "pipfile":
        if isinstance(parsed, list):
            return bool(parsed) and all(
                isinstance(entry, dict)
                and not (set(entry) - _PIPFILE_SOURCE_TABLE_KEYS)
                and isinstance(entry.get("name"), str)
                and bool(entry["name"].strip())
                and _is_http_index_url(entry.get("url"))
                for entry in parsed
            )
        return (
            isinstance(parsed, dict)
            and set(parsed) == {"index"}
            and isinstance(parsed.get("index"), str)
            and bool(parsed["index"].strip())
        )
    if kind == "toml":
        if isinstance(parsed, list):
            return bool(parsed) and all(
                isinstance(item, str)
                and _is_registry_index_source(item, kind)
                for item in parsed
            )
        return (
            isinstance(parsed, dict)
            and "index" in parsed
            and not (set(parsed) & _UV_NON_REGISTRY_SOURCE_KEYS)
            and not (set(parsed) - _UV_PYPROJECT_SOURCE_KEYS)
            and isinstance(parsed.get("index"), str)
            and bool(parsed["index"].strip())
        )
    return False


def _new_non_registry_source_major(
    old_pairs, new_pairs, kind: str
) -> bool:
    """True when a new-only dependency carries a non-registry source."""
    if kind in _LOCKFILE_MANIFEST_KINDS:
        return False
    new_sources = getattr(new_pairs, "provenance", None) or {}
    for name in new_pairs:
        if name in old_pairs:
            continue
        for sources in (new_sources.get(name) or {}).values():
            for source in sources or ():
                if not _is_registry_index_source(source, kind):
                    return True
    return False


def _analyse_manifest_content_pair(
    kind, old_text, new_text, old_error, new_error, path: str | None = None
):
    if old_error or new_error:
        return False, True
    old_pairs: dict[str, list[str | None]] = {}
    new_pairs: dict[str, list[str | None]] = {}
    bad = False
    npm_prior = None
    if kind == "npm_lock":
        npm_prior = (
            _npm_lock_prior_context(_strip_manifest_bom(old_text))
            if isinstance(old_text, str)
            else ({}, set(), {}, set())
        )
    if old_text is not None:
        if not isinstance(old_text, str):
            bad = True
        else:
            try:
                old_pairs, parsed_bad = _parse_manifest_content(
                    old_text, kind, path
                )
            except RecursionError:
                old_pairs, parsed_bad = {}, True
            bad = bad or parsed_bad
    if new_text is not None:
        if not isinstance(new_text, str):
            bad = True
        else:
            try:
                new_pairs, parsed_bad = _parse_manifest_content(
                    new_text, kind, path, npm_prior=npm_prior
                )
            except RecursionError:
                new_pairs, parsed_bad = {}, True
            bad = bad or parsed_bad
    major, disjoint = _compare_dependency_maps(
        old_pairs,
        new_pairs,
        strict_identity=kind in ("go_mod", "go_sum", "npm_lock"),
    )
    if _new_non_registry_source_major(old_pairs, new_pairs, kind):
        major = True
    if (
        kind
        in ("cargo_lock", "pipfile", "pipfile_lock", "poetry_lock", "uv_lock")
        and old_pairs
        and not new_pairs
    ):
        bad = True
    if (
        kind == "requirements"
        and old_text is None
        and getattr(new_pairs, "source_tables", {}).get(
            "requirements.options"
        )
    ):
        bad = True
    return major, bad or disjoint


def _analyse_manifests(paths, added, deleted, manifest_contents=None):
    major = False
    unparseable = False
    for path in paths:
        if not _is_major_update_manifest(path):
            continue
        kind = _manifest_kind(path)
        if manifest_contents is not None:
            if path not in manifest_contents:
                unparseable = True
                continue
            content = manifest_contents.get(path)
            if not isinstance(content, dict):
                unparseable = True
                continue
            path_major, path_unparseable = _analyse_manifest_content_pair(
                kind,
                content.get("old"),
                content.get("new"),
                content.get("old_error"),
                content.get("new_error"),
                path,
            )
            major = major or path_major
            unparseable = unparseable or path_unparseable
            continue
        if kind not in _LINE_MANIFEST_KINDS:
            unparseable = True
            continue
        added_lines = added.get(path) or []
        deleted_lines = deleted.get(path) or []
        if not added_lines and not deleted_lines:
            continue
        old_pairs, old_bad = _manifest_pairs_for_lines(deleted_lines, kind)
        new_pairs, new_bad = _manifest_pairs_for_lines(added_lines, kind)
        if old_bad or new_bad:
            unparseable = True
        path_major, path_unparseable = _compare_dependency_maps(
            old_pairs,
            new_pairs,
            strict_identity=kind in ("go_mod", "go_sum", "npm_lock"),
        )
        if _new_non_registry_source_major(old_pairs, new_pairs, kind):
            path_major = True
        major = major or path_major
        unparseable = unparseable or path_unparseable
    return major, unparseable


def classify_boundary(diff_facts: dict, policy: dict) -> list[str]:
    """Classify the boundary classes over parsed diff facts.

    fewer_tests reads the unified diff's added/deleted lines
    (`git diff --no-renames -U0`), counting effective lines and excluding
    blank, comment-only and import-only lines; a deleted test file is
    fewer_tests directly. major_updates compares full old/new manifest blobs
    structurally when `manifest_contents` is supplied (JSON/TOML parse,
    lockfile package-identity pairing); unreadable, over-size or unparseable
    blobs fail closed as unclassified. Without contents, only go.mod/go.sum/
    requirements use the line parser; every structured manifest kind fails
    closed as unclassified. Any raw-diff path absent from numstat, numstat
    path absent from the raw diff, or raw-diff path containing control
    characters also fails closed as unclassified.
    """
    files = diff_facts.get("files") or []
    paths = [entry["path"] for entry in files] or list(diff_facts.get("paths") or [])
    numstat = diff_facts.get("numstat") or {}
    added = diff_facts.get("added_lines") or {}
    deleted = diff_facts.get("deleted_lines") or {}
    added_hunks = diff_facts.get("added_line_hunks")
    deleted_hunks = diff_facts.get("deleted_line_hunks")
    added_position_map = diff_facts.get("added_line_positions")
    deleted_position_map = diff_facts.get("deleted_line_positions")
    non_test_added_lines = [
        line
        for path, lines in added.items()
        if not _is_test_path(path)
        for line in lines
    ]

    matched = {name: False for name in BOUNDARY_CLASS_ORDER}
    if set(paths) != set(numstat):
        matched["unclassified"] = True
    if set(added) - set(paths) or set(deleted) - set(paths):
        matched["unclassified"] = True
    if any(_path_has_control_chars(path) for path in paths):
        matched["unclassified"] = True

    if any(_boundary_matches_any(PERMISSION_GLOBS, path) for path in paths):
        matched["permissions"] = True

    if any(
        _boundary_matches_any(DATA_DELETION_PATH_GLOBS, path)
        for path in paths
    ) or any(
        pattern.search(line)
        for pattern in _DATA_DELETION_PATTERNS
        for line in non_test_added_lines
    ):
        matched["data_deletion_or_migration"] = True

    if any(_boundary_matches_any(SECRET_PATH_GLOBS, path) for path in paths) or any(
        _line_has_secret(line) for line in non_test_added_lines
    ):
        matched["secrets"] = True

    if any(
        _BILLING_RE.search(segment) for path in paths for segment in path.split("/")
    ):
        matched["billing"] = True

    if any(_is_release_path(path) for path in paths):
        matched["releases"] = True

    major, manifest_unparseable = _analyse_manifests(
        paths, added, deleted, diff_facts.get("manifest_contents")
    )
    if major:
        matched["major_updates"] = True

    file_status = {entry["path"]: entry.get("status") for entry in files}
    for path in paths:
        is_test_path = _is_test_path(path)
        rust_path = path.casefold().endswith(".rs")
        if not is_test_path and not rust_path:
            continue
        path_added = added.get(path) or []
        path_deleted = deleted.get(path) or []
        if rust_path and not is_test_path:
            added_groups = (
                (added_hunks.get(path) or [])
                if isinstance(added_hunks, dict)
                else []
            )
            deleted_groups = (
                (deleted_hunks.get(path) or [])
                if isinstance(deleted_hunks, dict)
                else []
            )
            rust_groups = [
                hunk
                for hunk in list(added_groups) + list(deleted_groups)
                if hunk
            ]
            if rust_groups:
                # Scan each hunk on its own so an unclosed raw-string opener
                # in one hunk cannot hide a test marker in a later hunk.
                marker_found = any(
                    _has_rust_test_marker(hunk) for hunk in rust_groups
                )
            else:
                # Empty or partial hunk maps carry no group for this path:
                # fall back to the flat added/deleted line lists.
                marker_found = (
                    _has_rust_test_marker(path_added)
                    or _has_rust_test_marker(path_deleted)
                )
            contents = diff_facts.get("manifest_contents")
            entry = (
                contents.get(path)
                if isinstance(contents, dict)
                else None
            )
            # Content-scope accounting runs whenever the base blob is
            # available, even when a hunk carries a test marker: production
            # additions must not offset deleted tests through the generic
            # whole-diff effective-line count. Marker-only counting remains
            # the fallback when content is unavailable (missing/new-file).
            content_available = (
                isinstance(entry, dict) and entry.get("old") is not None
            )
            if not marker_found or content_available:
                if not path_deleted:
                    if not marker_found or file_status.get(path) != "D":
                        continue
                else:
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("old_error") or entry.get("new_error"):
                        matched["unclassified"] = True
                        continue
                    old_text = entry.get("old")
                    new_text = entry.get("new")
                    if old_text is None or (
                        new_text is None and file_status.get(path) != "D"
                    ):
                        continue
                    if not isinstance(old_text, str) or (
                        new_text is not None and not isinstance(new_text, str)
                    ):
                        matched["unclassified"] = True
                        continue
                    # Match the unified-diff parser: split on "\n" only so
                    # CRLF/odd line separators stay in line content and line
                    # indices agree with the hunk positions.
                    old_lines = old_text.split("\n")
                    old_scope, old_malformed = _rust_test_scope_lines(old_lines)
                    if old_malformed:
                        matched["unclassified"] = True
                        continue
                    if new_text is not None:
                        new_lines = new_text.split("\n")
                        new_scope, new_malformed = _rust_test_scope_lines(new_lines)
                        if new_malformed:
                            matched["unclassified"] = True
                            continue
                    else:
                        new_lines = []
                        new_scope = set()
                    deleted_positions = (
                        deleted_position_map.get(path)
                        if isinstance(deleted_position_map, dict)
                        else None
                    )
                    added_positions = (
                        added_position_map.get(path)
                        if isinstance(added_position_map, dict)
                        else None
                    )
                    (
                        deleted_content_positions,
                        added_content_positions,
                    ) = _rust_diff_positions(
                        old_lines,
                        new_lines,
                        path_deleted,
                        path_added,
                        deleted_positions,
                        added_positions,
                    )
                    deleted_test_effective = _rust_count_effective_lines_in_scope(
                        old_lines,
                        old_scope,
                        path_deleted,
                        deleted_content_positions,
                    )
                    added_test_effective = _rust_count_effective_lines_in_scope(
                        new_lines,
                        new_scope,
                        path_added,
                        added_content_positions,
                    )
                    if deleted_test_effective > added_test_effective:
                        matched["fewer_tests"] = True
                    continue
        if file_status.get(path) == "D":
            matched["fewer_tests"] = True
            break
        stats = numstat.get(path)
        if stats is None:
            matched["unclassified"] = True
            continue
        if stats.get("binary"):
            continue
        added_effective = sum(
            1 for line in path_added if _is_effective_line(line)
        )
        deleted_effective = sum(
            1 for line in path_deleted if _is_effective_line(line)
        )
        if deleted_effective > added_effective:
            matched["fewer_tests"] = True
            break

    if any(
        (
            not _is_bench_task_fixture(path, case_insensitive=True)
            and _boundary_matches_any(CI_SCRIPT_JUDGE_GLOBS, path)
        )
        or path.casefold() == _PINNED_POLICY_PATH_CASEFOLDED
        for path in paths
    ):
        matched["ci_scripts_instructions"] = True

    if any(
        _boundary_matches_any(policy.get("judges") or [], path)
        for path in paths
    ):
        matched["judges"] = True

    if any(
        _boundary_matches_any(policy.get("boundary_extra_paths") or [], path)
        for path in paths
    ):
        matched["policy_extra"] = True

    if diff_facts.get("diff_error"):
        matched["unclassified"] = True
    if manifest_unparseable:
        matched["unclassified"] = True
    for entry in files:
        path = entry["path"]
        status = entry.get("status") or ""
        old_mode = entry.get("old_mode") or ""
        new_mode = entry.get("new_mode") or ""
        if status in ("R", "C") or entry.get("renamed"):
            matched["unclassified"] = True
        if "120000" in (old_mode, new_mode):
            matched["unclassified"] = True
        if "160000" in (old_mode, new_mode):
            matched["unclassified"] = True
        if (
            old_mode
            and new_mode
            and old_mode != "000000"
            and new_mode != "000000"
            and old_mode != new_mode
        ):
            matched["unclassified"] = True
        if status == "D" and not _is_test_path(path):
            matched["unclassified"] = True
        if status not in ("A", "M", "D", "R", "C", "T"):
            matched["unclassified"] = True
        stats = numstat.get(path) or {}
        if stats.get("binary"):
            matched["unclassified"] = True

    return [name for name in BOUNDARY_CLASS_ORDER if matched[name]]


def gate_decision(
    pr: int,
    head_sha: str,
    base_sha: str,
    policy_sha: str,
    policy: dict,
    ledger: list[dict],
    applicable_checks,
    diff_facts: dict,
    author_login: str,
) -> dict:
    reasons: set[str] = set()
    trusted = {author.lower() for author in policy["trusted_authors"]}
    if not author_login or author_login.lower() not in trusted:
        reasons.add("untrusted_author")
    recorded_base, base_reason = _resolve_pr_base(ledger, pr)
    if base_reason is not None:
        reasons.add(base_reason)
    if recorded_base is not None and recorded_base != base_sha:
        reasons.add("moved_base")

    for check in applicable_checks:
        receipt = latest_receipt(ledger, kind="check", pr=pr, name=check["name"])
        if receipt is None:
            reasons.add("receipt_missing")
            continue
        if receipt.get("head_sha") != head_sha:
            reasons.add("moved_head")
        if receipt.get("base_sha") != base_sha:
            reasons.add("moved_base")
        if receipt.get("policy_sha") != policy_sha:
            reasons.add("policy_changed")
        if receipt.get("result") != "pass":
            reasons.add("check_failed")

    review = latest_receipt(ledger, kind="review", pr=pr)
    if review is None:
        reasons.add("receipt_missing")
    else:
        if review.get("head_sha") != head_sha:
            reasons.add("moved_head")
        if review.get("base_sha") != base_sha:
            reasons.add("moved_base")
        if review.get("policy_sha") != policy_sha:
            reasons.add("policy_changed")
        if review.get("verdict") != "merge-ready":
            reasons.add("review_not_merge_ready")

    boundary = classify_boundary(diff_facts, policy)
    ordered = [reason for reason in GATE_REASON_ORDER if reason in reasons]
    ordered.extend(f"boundary:{name}" for name in boundary)
    decision = "allow" if not ordered else "deny"
    return {"decision": decision, "reasons": ordered, "merge_ready": decision == "allow"}


# ---------------------------------------------------------------------------
# Digest (pure)
# ---------------------------------------------------------------------------


def render_digest(data: dict) -> str:
    def digest_single_line(value) -> str:
        if not isinstance(value, str):
            return ""
        normalized = normalize_title(value)
        return "".join(
            char
            for char in normalized
            if ord(char) >= 0x20
            and not 0x7F <= ord(char) <= 0x9F
            and unicodedata.category(char) != "Cf"
        )

    def digest_title(entry: dict) -> str:
        return digest_single_line(entry.get("title"))

    def digest_join(values) -> str:
        if not isinstance(values, (list, tuple)):
            return ""
        return ", ".join(
            digest_single_line(value)
            for value in values
            if isinstance(value, str)
        )

    def digest_pr(value) -> str:
        return digest_single_line(str(value))

    lines = [
        "# PACT auto-mode digest",
        "",
        f"Generated: {digest_single_line(data.get('generated_at'))}",
        f"Policy: {digest_single_line(data.get('policy_sha'))} "
        f"({digest_single_line(data.get('policy_tip'))})",
        "",
        "## Merge-ready (open pull requests parked for the owner's merge)",
    ]
    merge_ready = data.get("merge_ready") or []
    if merge_ready:
        for entry in merge_ready:
            url = digest_single_line(entry.get("url"))
            suffix = f" {url}" if url else ""
            lines.append(
                f"- PR #{digest_pr(entry.get('pr'))}: {digest_title(entry)} — "
                f"{digest_single_line(entry.get('item_key'))}{suffix}"
            )
    else:
        lines.append("- None.")
    stale = data.get("stale_merge_ready") or []
    if stale:
        lines.append("")
        lines.append("## Stale merge-ready (re-gate needed)")
        for entry in stale:
            reasons = digest_join(entry.get("reasons"))
            url = digest_single_line(entry.get("url"))
            suffix = f" {url}" if url else ""
            lines.append(
                f"- STALE PR #{digest_pr(entry.get('pr'))}: {digest_title(entry)} — "
                f"{digest_single_line(entry.get('item_key'))}{suffix} — re-gate needed "
                f"(gated head {digest_single_line(entry.get('gated_head_sha'))}, base "
                f"{digest_single_line(entry.get('gated_base_sha'))}, policy "
                f"{digest_single_line(entry.get('gated_policy_sha'))}; "
                f"reasons: {reasons})"
            )
    lines.append("")
    lines.append("## Parked for another need")
    parked = data.get("parked_for_other") or []
    if parked:
        for entry in parked:
            pieces = [
                f"- {digest_single_line(entry.get('item_key'))} — needs "
                f"{digest_single_line(entry.get('needs'))}"
            ]
            reason = digest_single_line(entry.get("reason"))
            recommendation = digest_single_line(entry.get("recommendation"))
            tried = digest_single_line(entry.get("tried"))
            if reason:
                pieces.append(f"reason: {reason}")
            if recommendation:
                pieces.append(f"recommendation: {recommendation}")
            if tried:
                pieces.append(f"tried: {tried}")
            lines.append("; ".join(pieces))
    else:
        lines.append("- None.")
    lines.append("")
    lines.append("## In flight")
    in_flight = data.get("in_flight") or []
    if in_flight:
        for entry in in_flight:
            lines.append(
                f"- {digest_single_line(entry.get('item_key'))} "
                f"({digest_single_line(entry.get('motion'))}, stage "
                f"{digest_single_line(entry.get('stage'))}) job "
                f"{digest_single_line(entry.get('job_id'))}"
            )
    else:
        lines.append("- None.")
    lines.append("")
    lines.append("## Main health")
    main_health = data.get("main_health") or {}
    failing = digest_join(main_health.get("failing_checks"))
    suffix = f"; failing: {failing}" if failing else ""
    lines.append(
        f"- state: {digest_single_line(main_health.get('state'))} "
        f"(tip {digest_single_line(main_health.get('tip'))}{suffix})"
    )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Git helpers for check/review/gate
# ---------------------------------------------------------------------------


def _has_commit(repo: Path, sha: str) -> bool:
    proc = _git(repo, ["cat-file", "-e", f"{sha}^{{commit}}"], code="ref_unreadable", text=True)
    return proc.returncode == 0


def _ensure_commit_local(repo: Path, sha: str, ref_name: str | None = None) -> None:
    if _has_commit(repo, sha):
        return
    _git(repo, ["fetch", "--no-tags", "origin", sha], code="ref_unreadable", timeout=120)
    if _has_commit(repo, sha):
        return
    if ref_name:
        fetch = _git(
            repo,
            ["fetch", "--no-tags", "origin", "--", ref_name],
            code="ref_unreadable",
            timeout=120,
        )
        if fetch.returncode == 0:
            head = _git(repo, ["rev-parse", "FETCH_HEAD"], code="ref_unreadable", text=True)
            if head.returncode == 0 and head.stdout.strip() == sha and _has_commit(repo, sha):
                return
    raise FactError(
        "ref_unreadable",
        f"commit {sha} is not available locally and could not be fetched from origin",
    )


def _merge_bases(repo: Path, base_sha: str, head_sha: str) -> list[str]:
    proc = _git(repo, ["merge-base", "--all", base_sha, head_sha], code="ref_unreadable", text=True)
    lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    if proc.returncode != 0 or not lines:
        raise FactError("ref_unreadable", f"git merge-base {base_sha} {head_sha} failed")
    return lines


def _main_checkout_root(repo: Path) -> Path | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            env=git_env_without_location(),
        )
        common = proc.stdout.strip() if proc.returncode == 0 else ""
        if not common:
            proc = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                env=git_env_without_location(),
            )
            common = proc.stdout.strip() if proc.returncode == 0 else ""
            if common and not os.path.isabs(common):
                common = os.path.join(str(repo), common)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if not common:
        return None
    common_path = Path(common)
    if common_path.name == ".git":
        return common_path.parent
    return None


def _run_policy_check(cwd: Path, check: dict, env) -> dict:
    name = check["name"]
    timeout = check["timeout_seconds"]
    combined = b""
    try:
        proc = subprocess.Popen(
            ["/bin/bash", "-c", check["run"]],
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            start_new_session=True,
        )
    except (FileNotFoundError, OSError) as exc:
        combined = str(exc).encode("utf-8", "replace")
        exit_code = 127
    else:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            combined = (stdout or b"") + (stderr or b"")
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            try:
                stdout, stderr = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        stream.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                stdout, stderr = b"", b""
            combined = (stdout or b"") + (stderr or b"")
            exit_code = 124
    result = "pass" if exit_code == 0 else "fail"
    digest = hashlib.sha256(combined).hexdigest()
    return {
        "name": name,
        "result": result,
        "exit_code": exit_code,
        "output_digest": digest,
    }


def _run_checks_in_fresh_worktree(
    ctx: "Context",
    head_sha: str,
    checks,
    base_sha: str,
    *,
    lease_root: Path | None = None,
    lease_token: str | None = None,
) -> list[dict]:
    """Run policy checks in a fresh detached worktree checked out at head_sha.

    The worktree holds only the committed tree at head_sha, so untracked or
    ignored files in the job worktree can never execute; the trusted main
    checkout's .venv is symlinked in when present. Cleanup runs in `finally`.
    Each check receives the pinned base/head SHAs in its environment. When
    lease_root and lease_token are given, the lease is refreshed before the
    first check and after every check, including the last, so each check
    starts with a full TTL and the subsequent receipt recording sees a valid
    lease.
    """
    if checks and lease_root is not None and lease_token is not None:
        _record_rows_with_lease(lease_root, lease_token, [])
    temp_root = None
    worktree_added = False
    try:
        temp_root = Path(tempfile.mkdtemp(prefix="pact-auto-mode-check-"))
        worktree = temp_root / "wt"
        add = _git(
            ctx.repo,
            ["worktree", "add", "--detach", str(worktree), head_sha],
            code="ref_unreadable",
            timeout=120,
            text=True,
        )
        if add.returncode != 0:
            raise FactError(
                "ref_unreadable",
                f"git worktree add failed: {(add.stderr or '').strip()[:200]}",
            )
        worktree_added = True
        main_root = _main_checkout_root(ctx.repo)
        if main_root is not None and (main_root / ".venv").exists():
            try:
                os.symlink(str(main_root / ".venv"), str(worktree / ".venv"))
            except OSError as exc:
                raise FactError("ref_unreadable", f"cannot link .venv into check worktree: {exc}")
        check_env = git_env_without_location()
        check_env["PACT_AUTO_MODE_BASE_SHA"] = base_sha
        check_env["PACT_AUTO_MODE_HEAD_SHA"] = head_sha
        results = []
        if checks and lease_root is not None and lease_token is not None:
            _record_rows_with_lease(lease_root, lease_token, [])
        for check in checks:
            results.append(_run_policy_check(worktree, check, env=check_env))
            if lease_root is not None and lease_token is not None:
                _record_rows_with_lease(lease_root, lease_token, [])
        return results
    finally:
        if worktree_added and temp_root is not None:
            try:
                _git(
                    ctx.repo,
                    ["worktree", "remove", "--force", str(temp_root / "wt")],
                    code="ref_unreadable",
                    timeout=120,
                )
            except FactError:
                pass
            try:
                _git(ctx.repo, ["worktree", "prune"], code="ref_unreadable", timeout=60)
            except FactError:
                pass
        if temp_root is not None:
            shutil.rmtree(temp_root, ignore_errors=True)


def _fetch_manifest_blob(repo: Path, sha: str, path: str):
    spec = f"{sha}:{path}"
    try:
        size_proc = _git(repo, ["cat-file", "-s", spec], code="ref_unreadable", timeout=60)
    except FactError as exc:
        return None, str(exc)
    if size_proc.returncode != 0:
        return None, "manifest blob unreadable"
    size_out = size_proc.stdout or b""
    if isinstance(size_out, bytes):
        try:
            size_text = size_out.decode("ascii").strip()
        except UnicodeDecodeError:
            return None, "manifest blob size unreadable"
    else:
        size_text = str(size_out).strip()
    try:
        size = int(size_text)
    except ValueError:
        return None, "manifest blob size unreadable"
    if size < 0 or size > _MAX_MANIFEST_BLOB_BYTES:
        return None, "manifest blob exceeds size cap"
    try:
        proc = _git(repo, ["show", spec], code="ref_unreadable", timeout=60)
    except FactError as exc:
        return None, str(exc)
    if proc.returncode != 0:
        return None, "manifest blob unreadable"
    data = proc.stdout or b""
    if isinstance(data, str):
        data = data.encode("utf-8", "replace")
    if len(data) > _MAX_MANIFEST_BLOB_BYTES:
        return None, "manifest blob exceeds size cap"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError as exc:
        return None, f"manifest blob is not UTF-8: {exc}"


def _collect_diff_facts(repo: Path, merge_bases, head_sha: str) -> dict:
    bases = [merge_bases] if isinstance(merge_bases, str) else list(merge_bases or [])
    if len(bases) != 1:
        return {
            "files": [],
            "paths": [],
            "numstat": {},
            "added_lines": {},
            "deleted_lines": {},
            "added_line_hunks": {},
            "deleted_line_hunks": {},
            "added_line_positions": {},
            "deleted_line_positions": {},
            "manifest_contents": {},
            "diff_error": f"criss-cross merge: {len(bases)} merge bases ({', '.join(bases)})",
        }
    merge_base = bases[0]
    diff_error = None
    try:
        raw = _git(
            repo,
            [
                "diff",
                "--raw",
                "--no-abbrev",
                "-M",
                "-z",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=none",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                merge_base,
                head_sha,
            ],
            code="ref_unreadable",
            timeout=120,
        )
        numstat_proc = _git(
            repo,
            [
                "diff",
                "--numstat",
                "--no-renames",
                "-z",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=none",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                merge_base,
                head_sha,
            ],
            code="ref_unreadable",
            timeout=120,
        )
        unified = _git(
            repo,
            [
                "diff",
                "--no-color",
                "--no-renames",
                "-U0",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=none",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                merge_base,
                head_sha,
            ],
            code="ref_unreadable",
            timeout=120,
        )
    except FactError as exc:
        return {
            "files": [],
            "paths": [],
            "numstat": {},
            "added_lines": {},
            "deleted_lines": {},
            "added_line_hunks": {},
            "deleted_line_hunks": {},
            "added_line_positions": {},
            "deleted_line_positions": {},
            "manifest_contents": {},
            "diff_error": str(exc),
        }
    if raw.returncode != 0 or numstat_proc.returncode != 0 or unified.returncode != 0:
        diff_error = "git diff exited non-zero"
    raw_text = (raw.stdout or b"").decode("utf-8", "replace")
    numstat_text = (numstat_proc.stdout or b"").decode("utf-8", "replace")
    unified_text = (unified.stdout or b"").decode("utf-8", "replace")
    try:
        numstat = parse_numstat(numstat_text)
    except ValueError as exc:
        numstat = {}
        diff_error = diff_error or f"numstat parse error: {exc}"
    try:
        (
            added_lines,
            deleted_lines,
            added_line_hunks,
            deleted_line_hunks,
            added_line_positions,
            deleted_line_positions,
        ) = _parse_diff_line_hunks_detail(unified_text)
    except DiffParseError as exc:
        added_lines, deleted_lines = {}, {}
        added_line_hunks, deleted_line_hunks = {}, {}
        added_line_positions, deleted_line_positions = {}, {}
        diff_error = diff_error or f"unified diff parse error: {exc}"
    try:
        files = parse_raw_diff(raw_text)
    except DiffParseError as exc:
        files = []
        diff_error = diff_error or f"raw diff parse error: {exc}"
    manifest_contents = {}
    if diff_error is None:
        for entry in files:
            path = entry.get("path")
            if not isinstance(path, str):
                continue
            # Non-test Rust source contents share the blob map so
            # classify_boundary can detect inline test scope deletions.
            if not (
                _is_major_update_manifest(path)
                or (
                    path.casefold().endswith(".rs")
                    and not _is_test_path(path)
                )
            ):
                continue
            status = entry.get("status") or ""
            old_path = entry.get("old_path") or path
            old_content = None
            new_content = None
            old_error = None
            new_error = None
            if status != "A":
                old_content, old_error = _fetch_manifest_blob(repo, merge_base, old_path)
            if status != "D":
                new_content, new_error = _fetch_manifest_blob(repo, head_sha, path)
            manifest_contents[path] = {
                "old": old_content,
                "new": new_content,
                "old_error": old_error,
                "new_error": new_error,
            }
    return {
        "files": files,
        "paths": [entry["path"] for entry in files],
        "numstat": numstat,
        "added_lines": added_lines,
        "deleted_lines": deleted_lines,
        "added_line_hunks": added_line_hunks,
        "deleted_line_hunks": deleted_line_hunks,
        "added_line_positions": added_line_positions,
        "deleted_line_positions": deleted_line_positions,
        "manifest_contents": manifest_contents,
        "diff_error": diff_error,
    }


def _current_holder(repo: Path) -> str:
    try:
        data = _gh_json(repo, ["api", "user"], code="gh_unreadable", timeout=10)
        if isinstance(data, dict) and isinstance(data.get("login"), str) and data["login"]:
            return data["login"]
    except FactError:
        pass
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - holder is informational; fall back to env
        return os.environ.get("USER", "unknown")


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------


class Context:
    def __init__(self, repo, state_dir, policy_ref):
        self.repo = Path(repo).resolve()
        self.state_dir_override = Path(state_dir).resolve() if state_dir else None
        self.policy_ref = policy_ref
        self._repo_info = None
        self._state_root = None
        self._policy = None

    def repo_info(self) -> dict:
        if self._repo_info is None:
            self._repo_info = _gh_repo_info(self.repo)
        return self._repo_info

    def state_root(self) -> Path:
        if self._state_root is None:
            self._state_root = _state_root_for(self)
        return self._state_root

    def policy(self) -> dict:
        if self._policy is None:
            if self.policy_ref:
                self._policy = _load_policy_ref(self, self.policy_ref)
            else:
                self._policy = _load_policy_live(self)
        return self._policy


# ---------------------------------------------------------------------------
# CLI handlers
# ---------------------------------------------------------------------------


def cmd_policy(ctx: Context, args):
    return _policy_view(ctx.policy()), 0


def cmd_begin(ctx: Context, args):
    policy = ctx.policy()
    root = ctx.state_root()
    holder = _current_holder(ctx.repo)
    now = utcnow()
    dry = bool(getattr(args, "dry_run", False))
    if dry:
        state = _read_state_readonly(root)
        lease = state.get("lease")
        if lease is not None and lease_is_live(lease, now):
            raise DenyError(
                ["lease_held"],
                {"holder": lease.get("holder"), "expires_at": lease.get("expires_at")},
            )
        token = secrets.token_hex(16)
        run_id = secrets.token_hex(6)
        started = iso_z(now)
        expires = iso_z(now + LEASE_TTL)
        return {
            "run_id": run_id,
            "token": token,
            "holder": holder,
            "started_at": started,
            "expires_at": expires,
            "reclaimed": bool(lease is not None),
            "would_acquire": True,
            "policy_sha": policy["policy_sha"],
            "policy_tip": policy["policy_tip"],
            "source": policy["source"],
        }, 0
    with _locked(root):
        state = _read_state_unlocked(root)
        now = utcnow()
        lease = state.get("lease")
        if lease is not None and lease_is_live(lease, now):
            raise DenyError(
                ["lease_held"],
                {"holder": lease.get("holder"), "expires_at": lease.get("expires_at")},
            )
        reclaimed = bool(lease is not None)
        token = secrets.token_hex(16)
        run_id = secrets.token_hex(6)
        started = iso_z(now)
        expires = iso_z(now + LEASE_TTL)
        # Append the run row before persisting the lease so a failed append
        # cannot leave a live lease whose token was never returned.
        _append_ledger_unlocked(
            root,
            {
                "v": 1,
                "event": "run",
                "run_id": run_id,
                "holder": holder,
                "reclaimed": reclaimed,
                "at": started,
            },
        )
        state["lease"] = {
            "token": token,
            "run_id": run_id,
            "holder": holder,
            "started_at": started,
            "updated_at": started,
            "expires_at": expires,
        }
        _write_state_unlocked(root, state)
    return {
        "run_id": run_id,
        "token": token,
        "holder": holder,
        "started_at": started,
        "expires_at": expires,
        "reclaimed": reclaimed,
        "policy_sha": policy["policy_sha"],
        "policy_tip": policy["policy_tip"],
        "source": policy["source"],
    }, 0


def cmd_end(ctx: Context, args):
    _require_token_option(args)
    root = ctx.state_root()
    now = utcnow()
    _require_lease_readonly(root, args.token, now)
    with _locked(root):
        state = _read_state_unlocked(root)
        now = utcnow()
        lease = _lease_guard(state, args.token, now)
        run_id = lease.get("run_id")
        # Append the run-end row before persisting the lease-cleared state so a
        # failed append cannot leave the lease cleared with no run-end row.
        _append_ledger_unlocked(
            root,
            {
                "v": 1,
                "event": "run-end",
                "run_id": run_id,
                "why": args.why,
                "at": iso_z(now),
            },
        )
        state["lease"] = None
        _write_state_unlocked(root, state)
    return {"released": True}, 0


def cmd_heartbeat(ctx: Context, args):
    _require_token_option(args)
    root = ctx.state_root()
    now = utcnow()
    _require_lease_readonly(root, args.token, now)
    with _locked(root):
        state = _read_state_unlocked(root)
        now = utcnow()
        _lease_guard(state, args.token, now)
        _refresh_lease(state["lease"], now)
        _write_state_unlocked(root, state)
        expires = state["lease"]["expires_at"]
    return {"expires_at": expires}, 0


def cmd_select(ctx: Context, args):
    policy = ctx.policy()
    root = ctx.state_root()
    ledger = read_ledger(root)
    observation = build_observation(
        ctx, policy, ledger, proposal=getattr(args, "proposal", None)
    )
    main_health = evaluate_main_health(
        policy["effective"],
        policy["policy_sha"],
        observation["default_tip"],
        observation["check_runs"],
        ledger,
    )
    selection = select_next(
        policy["effective"],
        main_health,
        observation["default_tip"],
        observation["open_issues"],
        observation["open_prs"],
        observation["alerts"],
        observation["pr_files"],
        ledger,
        proposal=getattr(args, "proposal", None),
        policy_sha=policy["policy_sha"],
        default_branch=observation["default_branch"],
        pr_states=observation.get("pr_states"),
    )
    payload = {
        "policy_sha": policy["policy_sha"],
        "policy_tip": policy["policy_tip"],
        "main_health": main_health,
        "cap": selection["cap"],
        "in_flight": [_job_summary(job) for job in open_jobs(ledger)],
        "action": selection["action"],
        "create_ready": selection["create_ready"],
        "job": selection["job"],
        "item": selection["item"],
        "reason": selection["reason"],
    }
    if selection["skipped"]:
        payload["skipped"] = selection["skipped"]
    return payload, 0


def _reject_opens_pr_update(args, existing):
    if existing is None:
        return
    existing_pr = existing.get("pr")
    item_key = existing.get("item_key")
    pr_attached = existing_pr is not None or (
        isinstance(item_key, str) and item_key.startswith("pr:")
    )
    if args.opens_pr is True and pr_attached:
        raise UsageError(
            "--opens-pr cannot be used when updating a PR-attached job; a PR-attached job opens no new PR"
        )
    if args.opens_pr is True and bool(existing.get("opens_pr")):
        raise UsageError(
            "--opens-pr cannot be used when updating a job that already records opens_pr=true; job updates omit --opens-pr"
        )
    if args.opens_pr is True and getattr(args, "stage", None) == "reviewed":
        raise UsageError(
            "--stage reviewed must omit --opens-pr"
        )
    if (
        args.opens_pr is False
        and bool(existing.get("opens_pr"))
        and existing_pr is None
        and not pr_attached
    ):
        raise UsageError(
            "--no-opens-pr cannot be used when updating a new-PR job that has no recorded PR"
        )


def _reject_pr_attach_without_opens_pr(args, existing) -> None:
    if existing is None:
        return
    requested_pr = args.pr
    if not (
        isinstance(requested_pr, int)
        and not isinstance(requested_pr, bool)
        and requested_pr > 0
    ):
        return
    if existing.get("pr") is not None:
        return
    if bool(existing.get("opens_pr")):
        return
    item_key = existing.get("item_key")
    if isinstance(item_key, str) and item_key.startswith("pr:"):
        return
    raise UsageError(
        "--pr cannot be recorded on a job that did not record --opens-pr at creation"
    )


def cmd_job(ctx: Context, args):
    _require_token_option(args)
    if args.pr is not None:
        _require_positive_pr(args.pr)
    if args.stage == "reviewed" and args.opens_pr is True:
        raise UsageError("--stage reviewed must omit --opens-pr")
    if args.opens_pr is True and args.pr is not None:
        raise UsageError(
            "--opens-pr cannot be used with --pr; a PR-attached job opens no new PR"
        )
    if (
        args.opens_pr is True
        and isinstance(args.item, str)
        and args.item.startswith("pr:")
    ):
        early_root = _remote_state_root_for(ctx)
        if early_root is None:
            raise UsageError(
                "--opens-pr cannot be used with a pr: item; a PR-attached job opens no new PR"
            )
        try:
            early_ledger = read_ledger(early_root)
        except FactError:
            # A corrupt ledger or unreadable lock must not preempt the normal
            # policy/lease error precedence.
            early_ledger = None
        if early_ledger is not None:
            existing_pr_item = next(
                (
                    job
                    for job in open_jobs(early_ledger)
                    if job.get("item_key") == args.item
                ),
                None,
            )
            if existing_pr_item is None:
                raise UsageError(
                    "--opens-pr cannot be used with a pr: item; a PR-attached job opens no new PR"
                )
    provided_base = None
    if args.base is not None:
        candidate = args.base.strip() if isinstance(args.base, str) else ""
        if not candidate or not _is_sha(candidate):
            raise UsageError("--base must be a full 40-hex commit SHA")
        provided_base = candidate.lower()
    provided_head = None
    if args.head is not None:
        candidate = args.head.strip() if isinstance(args.head, str) else ""
        if not candidate or not _is_sha(candidate):
            raise UsageError("--head must be a full 40-hex commit SHA")
        provided_head = candidate.lower()
    if not isinstance(args.item, str) or not args.item.strip():
        raise UsageError("--item must be non-empty")
    if args.review_doc is not None and (
        not isinstance(args.review_doc, str) or not args.review_doc.strip()
    ):
        raise UsageError("--review-doc must be non-empty")
    for option, value in (
        ("--branch", args.branch),
        ("--worktree", args.worktree),
        ("--plan-path", args.plan_path),
        ("--motion", args.motion),
    ):
        if value is not None and (
            not isinstance(value, str) or not value.strip()
        ):
            raise UsageError(f"{option} must be non-empty")
    if args.stage == "reviewed":
        if provided_base is None:
            raise UsageError(
                "--stage reviewed requires --base with a full 40-hex commit SHA"
            )
        if args.pr is None:
            raise UsageError(
                "--stage reviewed requires --pr with a positive integer"
            )
        if provided_head is None:
            raise UsageError(
                "--stage reviewed requires --head with a full 40-hex commit SHA"
            )
        if args.review_doc is None:
            raise UsageError(
                "--stage reviewed requires --review-doc"
            )
    policy = ctx.policy()
    root = ctx.state_root()
    _require_lease_readonly(root, args.token, utcnow())
    existing_before_job = next(
        (
            job
            for job in open_jobs(read_ledger(root))
            if job.get("item_key") == args.item
        ),
        None,
    )
    existing_before = existing_before_job is not None
    _reject_opens_pr_update(args, existing_before_job)
    _reject_pr_attach_without_opens_pr(args, existing_before_job)
    if args.title is not None and (
        not isinstance(args.title, str) or not args.title.strip()
    ):
        raise UsageError("--title must be non-empty")
    if (
        not existing_before
        and (
            not args.motion
            or args.title is None
        )
    ):
        raise UsageError(
            "creating a job requires --motion and a non-empty --title"
        )
    _record_rows_with_lease(root, args.token, [])
    if existing_before_job is None:
        prelock_needs_cap_check = bool(args.opens_pr) or args.pr is not None
    else:
        existing_opens_pr = bool(existing_before_job.get("opens_pr"))
        existing_pr = existing_before_job.get("pr")
        requested_opens_pr = (
            bool(args.opens_pr)
            if args.opens_pr is not None
            else existing_opens_pr
        )
        requested_pr = (
            args.pr if args.pr is not None else existing_pr
        )
        prelock_needs_cap_check = (
            requested_opens_pr and not existing_opens_pr
        ) or (requested_pr != existing_pr)
    prefetched_open_prs = None
    if prelock_needs_cap_check:
        prefetched_open_prs = _fetch_open_prs(ctx.repo)
    with _locked(root):
        now = utcnow()
        state = _read_state_unlocked(root)
        lease = _lease_guard(state, args.token, now)
        ledger = read_ledger(root)
        existing = None
        for job in open_jobs(ledger):
            if job.get("item_key") == args.item:
                existing = job
                break
        if existing is None:
            if (
                args.opens_pr is True
                and isinstance(args.item, str)
                and args.item.startswith("pr:")
            ):
                raise UsageError(
                    "--opens-pr cannot be used with a pr: item; "
                    "a PR-attached job opens no new PR"
                )
            if not args.motion or args.title is None or not args.title.strip():
                raise UsageError("creating a job requires --motion and a non-empty --title")
            job_id = secrets.token_hex(6)
            record = {
                "job_id": job_id,
                "item_key": args.item,
                "motion": args.motion,
                "title": args.title,
                "opens_pr": bool(args.opens_pr) if args.opens_pr is not None else False,
                "stage": args.stage or "planned",
                "branch": args.branch,
                "worktree": args.worktree,
                "plan_path": args.plan_path,
                "pr": args.pr,
                "head_sha": provided_head,
                "base_sha": provided_base,
                "review_doc": args.review_doc,
            }
        else:
            _reject_opens_pr_update(args, existing)
            _reject_pr_attach_without_opens_pr(args, existing)
            job_id = existing["job_id"]
            record = {
                key: existing.get(key)
                for key in (
                    "job_id",
                    "item_key",
                    "motion",
                    "title",
                    "opens_pr",
                    "stage",
                    "branch",
                    "worktree",
                    "plan_path",
                    "pr",
                    "head_sha",
                    "base_sha",
                    "review_doc",
                )
            }
            if args.motion is not None:
                record["motion"] = args.motion
            if args.title is not None:
                record["title"] = args.title
            if args.opens_pr is not None:
                record["opens_pr"] = bool(args.opens_pr)
            if args.stage is not None:
                record["stage"] = args.stage
            if args.branch is not None:
                record["branch"] = args.branch
            if args.worktree is not None:
                record["worktree"] = args.worktree
            if args.plan_path is not None:
                record["plan_path"] = args.plan_path
            if args.pr is not None:
                record["pr"] = args.pr
            if args.head is not None:
                record["head_sha"] = provided_head
            if args.base is not None:
                record["base_sha"] = provided_base
            if args.review_doc is not None:
                record["review_doc"] = args.review_doc
        if record["motion"] not in policy["effective"]["motions"]:
            raise DenyError(
                ["motion_disabled"],
                {"detail": f"motion {record['motion']!r} is not enabled by policy"},
            )
        if parked_unanswered(args.item, ledger):
            raise DenyError(["parked_skip"], {"item_key": args.item})
        existing_opens_pr = bool(existing.get("opens_pr")) if existing is not None else False
        existing_pr = existing.get("pr") if existing is not None else None
        if existing is None:
            record_pr = record.get("pr")
            carries_pr = (
                isinstance(record_pr, int)
                and not isinstance(record_pr, bool)
                and record_pr > 0
            )
            needs_cap_check = bool(record.get("opens_pr")) or carries_pr
        else:
            needs_cap_check = (
                bool(record.get("opens_pr")) and not existing_opens_pr
            ) or (record.get("pr") != existing_pr)
        if needs_cap_check:
            open_prs = prefetched_open_prs
            if open_prs is None:
                raise FactError(
                    "gh_unreadable",
                    "open PR cap check requires a pre-lock fetch",
                )
            now = utcnow()
            _lease_guard(state, args.token, now)
            cap = cap_counts(policy["effective"], ledger, open_prs)
            closed = closed_job_ids(ledger)
            unfinished_other = sum(
                1
                for jid, job in latest_jobs(ledger).items()
                if jid not in closed
                and jid != record["job_id"]
                and job.get("opens_pr")
                and not job.get("pr")
            )
            record_pr = record.get("pr")
            pr_already_owned = (
                isinstance(record_pr, int)
                and not isinstance(record_pr, bool)
                and record_pr
                in open_owned_pr_numbers(policy["effective"], ledger, open_prs)
            )
            new_jobs = 0 if pr_already_owned else 1
            if (
                not pr_already_owned
                and cap["open_auto_owned"] + unfinished_other + new_jobs
                > policy["effective"]["open_pr_cap"]
            ):
                raise DenyError(["cap_reached"], {"cap": cap})
        row = {
            "v": 1,
            "event": "job",
            "job_id": record["job_id"],
            "run_id": lease.get("run_id"),
            "item_key": record["item_key"],
            "motion": record["motion"],
            "title": record["title"],
            "opens_pr": record["opens_pr"],
            "stage": record["stage"],
            "branch": record.get("branch"),
            "worktree": record.get("worktree"),
            "plan_path": record.get("plan_path"),
            "pr": record.get("pr"),
            "head_sha": record.get("head_sha"),
            "base_sha": record.get("base_sha"),
            "review_doc": record.get("review_doc"),
            "at": iso_z(now),
        }
        _append_ledger_unlocked(root, row)
        _refresh_lease(state["lease"], now)
        _write_state_unlocked(root, state)
    return {
        "job_id": record["job_id"],
        "item_key": record["item_key"],
        "motion": record["motion"],
        "stage": record["stage"],
        "opens_pr": record["opens_pr"],
    }, 0


def cmd_job_end(ctx: Context, args):
    _require_token_option(args)
    root = ctx.state_root()
    now = utcnow()
    _require_lease_readonly(root, args.token, now)
    policy = ctx.policy() if args.outcome == "merge-ready" else None
    with _locked(root):
        state = _read_state_unlocked(root)
        now = utcnow()
        _lease_guard(state, args.token, now)
        ledger = read_ledger(root)
        job = latest_jobs(ledger).get(args.job)
        if job is None:
            raise UsageError(f"unknown job: {args.job}")
        if args.outcome == "merge-ready":
            pr = job.get("pr")
            if not (isinstance(pr, int) and not isinstance(pr, bool) and pr > 0):
                raise DenyError(
                    ["missing_recorded_pr"],
                    {
                        "job_id": args.job,
                        "detail": "merge-ready requires a recorded PR on the job",
                    },
                )
            # Stale allows after pin drift are handled by gate_allow_open_prs;
            # this ledger check closes the no-allow/mismatched-PR gap without I/O.
            latest_gate = None
            for row in ledger:
                if row.get("event") != "gate":
                    continue
                row_pr = row.get("pr")
                if (
                    isinstance(row_pr, int)
                    and not isinstance(row_pr, bool)
                    and row_pr == pr
                ):
                    latest_gate = row
            head_sha = job.get("head_sha")
            base_sha = job.get("base_sha")
            gate_head = latest_gate.get("head_sha") if latest_gate else None
            gate_base = latest_gate.get("base_sha") if latest_gate else None
            if not (
                isinstance(head_sha, str)
                and head_sha.strip()
                and isinstance(base_sha, str)
                and base_sha.strip()
                and latest_gate is not None
                and latest_gate.get("decision") == "allow"
                and isinstance(gate_head, str)
                and isinstance(gate_base, str)
                and gate_head.lower() == head_sha.lower()
                and gate_base.lower() == base_sha.lower()
            ):
                raise DenyError(
                    ["missing_gate_allow"],
                    {
                        "job_id": args.job,
                        "pr": pr,
                        "detail": (
                            "merge-ready requires a latest allow gate row for the "
                            "job's recorded PR at its recorded head and base"
                        ),
                    },
                )
            gate_policy = latest_gate.get("policy_sha")
            live_policy = (
                policy.get("policy_sha") if isinstance(policy, dict) else None
            )
            if not (
                isinstance(gate_policy, str)
                and gate_policy.strip()
                and isinstance(live_policy, str)
                and gate_policy.lower() == live_policy.lower()
            ):
                raise DenyError(
                    ["stale_gate_allow"],
                    {
                        "job_id": args.job,
                        "pr": pr,
                        "detail": (
                            "merge-ready requires the latest gate allow to "
                            "match the current policy"
                        ),
                    },
                )
        _append_ledger_unlocked(
            root,
            {
                "v": 1,
                "event": "job-end",
                "job_id": args.job,
                "outcome": args.outcome,
                "why": args.why,
                "at": iso_z(now),
            },
        )
        _refresh_lease(state["lease"], now)
        _write_state_unlocked(root, state)
    return {"job_id": args.job, "outcome": args.outcome}, 0


def _require_positive_pr(value) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise UsageError("--pr must be a positive integer")


def _require_token_option(args) -> str:
    token = getattr(args, "token", None)
    if not isinstance(token, str) or not token.strip():
        raise UsageError("--token must be non-empty")
    return token


def _cmd_check_main(ctx: Context, policy: dict, root: Path, token: str):
    _record_rows_with_lease(root, token, [])
    info = ctx.repo_info()
    owner, name, branch = info["owner"], info["repo"], info["default_branch"]
    tip = _gh_base_tip(ctx.repo, owner, name, branch, code="gh_unreadable")
    _ensure_commit_local(ctx.repo, tip, branch)
    checks = policy["effective"]["checks"]
    results: list[dict] = (
        _run_checks_in_fresh_worktree(
            ctx, tip, checks, tip, lease_root=root, lease_token=token
        )
        if checks
        else []
    )
    failed = any(result["result"] != "pass" for result in results)
    reasons = ["check_failed"] if failed else []
    at = iso_z(utcnow())
    row = {
        "v": 1,
        "event": "main-check",
        "tip_sha": tip,
        "policy_sha": policy["policy_sha"],
        "checks": results,
        "reasons": reasons,
        "at": at,
    }
    _record_rows_with_lease(root, token, [row])
    payload = {
        "subject": f"main:{tip}",
        "tip_sha": tip,
        "policy_sha": policy["policy_sha"],
        "checks": results,
        "reasons": reasons,
    }
    return payload, (1 if failed else 0)


def cmd_check(ctx: Context, args):
    has_pair = args.head is not None or args.base is not None
    modes = [args.pr is not None, bool(args.main), has_pair]
    if sum(1 for mode in modes if mode) != 1:
        raise UsageError("check requires exactly one of --pr, --head/--base, or --main")
    if (args.head is None) != (args.base is None):
        raise UsageError("--head and --base must be supplied together")
    _require_token_option(args)
    if args.pr is not None:
        _require_positive_pr(args.pr)
    if has_pair and (
        not _is_sha(str(args.head)) or not _is_sha(str(args.base))
    ):
        raise UsageError("--head/--base must be full 40-hex commit SHAs")
    policy = ctx.policy()
    root = ctx.state_root()
    _require_lease_readonly(root, args.token, utcnow())
    _record_rows_with_lease(root, args.token, [])
    if args.main:
        return _cmd_check_main(ctx, policy, root, args.token)

    if args.pr is not None:
        info = ctx.repo_info()
        pr_view = _gh_pr_view(
            ctx.repo, args.pr, "headRefOid,baseRefName", code="gh_unreadable"
        )
        head_sha = pr_view.get("headRefOid")
        base_ref = pr_view.get("baseRefName")
        if not _is_sha(head_sha) or not isinstance(base_ref, str) or not base_ref:
            raise FactError(
                "gh_unreadable", f"gh pr view {args.pr} missing headRefOid/baseRefName"
            )
        head_sha = head_sha.lower()
        base_sha = _gh_base_tip(
            ctx.repo, info["owner"], info["repo"], base_ref, code="gh_unreadable"
        )
        recorded_base, base_reason = _resolve_pr_base(read_ledger(root), args.pr)
        if base_reason is not None:
            raise DenyError(
                [base_reason],
                {
                    "detail": (
                        f"PR {args.pr} has job rows but no unambiguous valid "
                        "40-hex recorded base"
                    )
                },
            )
        if recorded_base is not None and recorded_base != base_sha:
            raise DenyError(
                ["moved_base"],
                {
                    "detail": (
                        f"recorded reviewed base {recorded_base} for PR {args.pr} "
                        f"does not match live base {base_sha}"
                    )
                },
            )
        subject = f"pr:{args.pr}"
        pr_number = args.pr
    else:
        head_sha = str(args.head).lower()
        base_sha = str(args.base).lower()
        base_ref = None
        subject = f"head:{head_sha}"
        pr_number = 0

    if not _has_commit(ctx.repo, head_sha):
        raise FactError(
            "ref_unreadable",
            f"head commit {head_sha} is not available locally; fetch the reviewed head before checking",
        )
    _ensure_commit_local(ctx.repo, base_sha, base_ref)
    merge_bases = _merge_bases(ctx.repo, base_sha, head_sha)
    diff_facts = _collect_diff_facts(ctx.repo, merge_bases, head_sha)
    boundary = classify_boundary(diff_facts, policy["effective"])
    if boundary:
        # Refuse before executing any policy check: a diff crossing the
        # boundary could modify code or config the check loads.
        raise DenyError(
            [f"boundary:{name}" for name in boundary],
            {"detail": "policy checks refused: the diff crosses the boundary"},
        )
    changed = diff_facts["paths"]
    applicable = apply_check_paths(policy["effective"]["checks"], changed)
    results = (
        _run_checks_in_fresh_worktree(
            ctx,
            head_sha,
            applicable,
            base_sha,
            lease_root=root,
            lease_token=args.token,
        )
        if applicable
        else []
    )
    at = iso_z(utcnow())
    rows = [
        {
            "v": 1,
            "event": "receipt",
            "kind": "check",
            "pr": pr_number,
            "head_sha": head_sha,
            "base_sha": base_sha,
            "policy_sha": policy["policy_sha"],
            "name": result["name"],
            "result": result["result"],
            "exit_code": result["exit_code"],
            "output_digest": result["output_digest"],
            "recorded_at": at,
            "at": at,
        }
        for result in results
    ]
    if rows:
        _record_rows_with_lease(root, args.token, rows)
    else:
        _require_lease_readonly(root, args.token, utcnow())
    failed = any(result["result"] != "pass" for result in results)
    payload = {
        "subject": subject,
        "head_sha": head_sha,
        "base_sha": base_sha,
        "policy_sha": policy["policy_sha"],
        "checks": results,
        "reasons": ["check_failed"] if failed else [],
    }
    return payload, (1 if failed else 0)


def cmd_review(ctx: Context, args):
    _require_token_option(args)
    _require_positive_pr(args.pr)
    reviewed_head = str(args.head).lower() if isinstance(args.head, str) else ""
    if not _is_sha(reviewed_head):
        raise UsageError("--head must be a full 40-hex commit SHA")
    reviewed_base = str(args.base).lower() if isinstance(args.base, str) else ""
    if not _is_sha(reviewed_base):
        raise UsageError("--base must be a full 40-hex commit SHA")
    if not isinstance(args.review_doc, str) or not args.review_doc.strip():
        raise UsageError("--review-doc must be non-empty")
    policy = ctx.policy()
    root = ctx.state_root()
    _require_lease_readonly(root, args.token, utcnow())
    _record_rows_with_lease(root, args.token, [])
    info = ctx.repo_info()
    pr_view = _gh_pr_view(
        ctx.repo, args.pr, "headRefOid,baseRefName", code="gh_unreadable"
    )
    head_sha = pr_view.get("headRefOid")
    base_ref = pr_view.get("baseRefName")
    if not _is_sha(head_sha) or not isinstance(base_ref, str) or not base_ref:
        raise FactError(
            "gh_unreadable", f"gh pr view {args.pr} missing headRefOid/baseRefName"
        )
    head_sha = head_sha.lower()
    base_sha = _gh_base_tip(
        ctx.repo, info["owner"], info["repo"], base_ref, code="gh_unreadable"
    )
    recorded_base, base_reason = _resolve_pr_base(read_ledger(root), args.pr)
    reasons = []
    if reviewed_head != head_sha:
        reasons.append("moved_head")
    if reviewed_base != base_sha or (
        recorded_base is not None and reviewed_base != recorded_base
    ):
        reasons.append("moved_base")
    if base_reason is not None:
        reasons.append(base_reason)
    if reasons:
        raise DenyError(
            reasons,
            {
                "detail": (
                    "the reviewed head/base does not match the live PR pins: "
                    f"reviewed head {reviewed_head}, live head {head_sha}; "
                    f"reviewed base {reviewed_base}, live base {base_sha}; "
                    f"recorded reviewed base {recorded_base}"
                )
            },
        )
    doc_path = Path(args.review_doc)
    try:
        fd = os.open(doc_path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        raise FactError(
            "report_unreadable",
            f"cannot read review document {doc_path}: {exc}",
        )
    try:
        try:
            st = os.fstat(fd)
        except OSError as exc:
            raise FactError(
                "report_unreadable",
                f"cannot read review document {doc_path}: {exc}",
            )
        if not stat.S_ISREG(st.st_mode):
            raise FactError(
                "report_unreadable",
                f"review document {doc_path} is not a regular file",
            )
        if st.st_size > _MAX_MANIFEST_BLOB_BYTES:
            raise FactError(
                "report_unreadable",
                f"review document {doc_path} exceeds size cap",
            )
        chunks = []
        remaining = _MAX_MANIFEST_BLOB_BYTES + 1
        while remaining > 0:
            try:
                chunk = os.read(fd, remaining)
            except OSError as exc:
                raise FactError(
                    "report_unreadable",
                    f"cannot read review document {doc_path}: {exc}",
                )
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    if len(data) > _MAX_MANIFEST_BLOB_BYTES:
        raise FactError(
            "report_unreadable",
            f"review document {doc_path} exceeds size cap",
        )
    if not data.strip():
        raise FactError("report_unreadable", f"review document {doc_path} is empty")
    digest = hashlib.sha256(data).hexdigest()
    at = iso_z(utcnow())
    receipt = {
        "kind": "review",
        "pr": args.pr,
        "head_sha": reviewed_head,
        "base_sha": reviewed_base,
        "policy_sha": policy["policy_sha"],
        "verdict": args.verdict,
        "output_digest": digest,
    }
    row = {"v": 1, "event": "receipt", **receipt, "recorded_at": at, "at": at}
    _record_rows_with_lease(root, args.token, [row])
    return {"receipt": receipt}, 0


def cmd_gate(ctx: Context, args):
    _require_token_option(args)
    pr = args.pr
    _require_positive_pr(pr)
    policy = ctx.policy()
    root = ctx.state_root()
    _require_lease_readonly(root, args.token, utcnow())
    _record_rows_with_lease(root, args.token, [])
    info = ctx.repo_info()
    pr_view = _gh_pr_view(
        ctx.repo, pr, "headRefOid,baseRefName,author,state", code="gh_unreadable"
    )
    head_sha = pr_view.get("headRefOid")
    base_ref = pr_view.get("baseRefName")
    pr_state = pr_view.get("state")
    if (
        not _is_sha(head_sha)
        or not isinstance(base_ref, str)
        or not base_ref
        or not isinstance(pr_state, str)
        or not pr_state.strip()
    ):
        raise FactError(
            "gh_unreadable",
            f"gh pr view {pr} missing headRefOid/baseRefName/state",
        )
    head_sha = head_sha.lower()
    default_branch = info["default_branch"]
    if base_ref != default_branch:
        raise DenyError(
            ["non_default_base"],
            {
                "decision": "deny",
                "detail": (
                    f"PR base {base_ref!r} is not the default branch "
                    f"{default_branch!r}"
                ),
            },
        )
    if pr_state != "OPEN":
        raise DenyError(
            ["pr_not_open"],
            {
                "decision": "deny",
                "detail": f"PR state {pr_state!r} is not OPEN",
            },
        )
    author_login = _norm_author(pr_view.get("author"))
    base_sha = _gh_base_tip(
        ctx.repo, info["owner"], info["repo"], base_ref, code="gh_unreadable"
    )
    _ensure_commit_local(ctx.repo, head_sha, f"refs/pull/{pr}/head")
    _ensure_commit_local(ctx.repo, base_sha, base_ref)
    merge_bases = _merge_bases(ctx.repo, base_sha, head_sha)
    diff_facts = _collect_diff_facts(ctx.repo, merge_bases, head_sha)
    applicable = apply_check_paths(policy["effective"]["checks"], diff_facts["paths"])
    ledger = read_ledger(root)
    decision = gate_decision(
        pr,
        head_sha,
        base_sha,
        policy["policy_sha"],
        policy["effective"],
        ledger,
        applicable,
        diff_facts,
        author_login,
    )
    row = {
        "v": 1,
        "event": "gate",
        "pr": pr,
        "head_sha": head_sha,
        "base_sha": base_sha,
        "policy_sha": policy["policy_sha"],
        "decision": decision["decision"],
        "reasons": decision["reasons"],
    }
    _record_rows_with_lease(root, args.token, [row])
    payload = {
        "decision": decision["decision"],
        "reasons": decision["reasons"],
        "pr": pr,
        "head_sha": head_sha,
        "base_sha": base_sha,
        "policy_sha": policy["policy_sha"],
        "merge_ready": decision["decision"] == "allow",
    }
    return payload, (0 if decision["decision"] == "allow" else 1)


def cmd_park(ctx: Context, args):
    _require_token_option(args)
    if not isinstance(args.item, str) or not args.item.strip():
        raise UsageError("--item must be non-empty")
    root = ctx.state_root()
    now = utcnow()
    _require_lease_readonly(root, args.token, now)
    with _locked(root):
        state = _read_state_unlocked(root)
        now = utcnow()
        _lease_guard(state, args.token, now)
        row = {
            "v": 1,
            "event": "park",
            "item_key": args.item,
            "motion": args.motion,
            "needs": args.needs,
            "tried": args.tried,
            "recommendation": args.recommendation,
            "reason": args.reason,
            "at": iso_z(now),
        }
        _append_ledger_unlocked(root, row)
        _refresh_lease(state["lease"], now)
        _write_state_unlocked(root, state)
    return {"parked": True, "item_key": args.item, "needs": args.needs}, 0


def cmd_answer(ctx: Context, args):
    if not isinstance(args.item, str) or not args.item.strip():
        raise UsageError("--item must be non-empty")
    root = ctx.state_root()
    if not (root / "ledger.jsonl").exists():
        raise UsageError(f"unknown item: {args.item}")
    with _locked(root):
        ledger = read_ledger(root)
        if not known_item(args.item, ledger):
            raise UsageError(f"unknown item: {args.item}")
        row = {
            "v": 1,
            "event": "answer",
            "item_key": args.item,
            "text": args.text,
            "at": iso_z(utcnow()),
        }
        _append_ledger_unlocked(root, row)
    return {"item_key": args.item, "answered": True}, 0


def _parked_rows(ledger: list[dict]) -> list[dict]:
    order: list[str] = []
    for row in ledger:
        key = row.get("item_key")
        if row.get("event") in ("park", "answer") and isinstance(key, str) and key not in order:
            order.append(key)
    out = []
    for key in order:
        row = latest_park_row(key, ledger)
        if row is not None:
            out.append(row)
    return out


def _pr_item_key_map(ledger: list[dict]) -> dict[int, str]:
    mapping: dict[int, str] = {}
    for row in ledger:
        if row.get("event") != "job":
            continue
        pr = row.get("pr")
        if not (isinstance(pr, int) and not isinstance(pr, bool) and pr > 0):
            continue
        item_key = row.get("item_key")
        if isinstance(item_key, str):
            mapping[pr] = item_key
    return mapping


def cmd_status(ctx: Context, args):
    policy = ctx.policy()
    root = ctx.state_root()
    ledger = read_ledger(root)
    state = _read_state_readonly(root)
    now = utcnow()
    observation = build_observation(ctx, policy, ledger, include_pr_files=False)
    main_health = evaluate_main_health(
        policy["effective"],
        policy["policy_sha"],
        observation["default_tip"],
        observation["check_runs"],
        ledger,
    )
    open_prs = observation["open_prs"]
    pr_by_number = {}
    for entry in open_prs:
        try:
            pr_by_number[int(entry.get("number"))] = entry
        except (TypeError, ValueError):
            pass
    gate_state = gate_allow_open_prs(
        ledger,
        open_prs,
        observation["default_tip"],
        policy["policy_sha"],
        observation["default_branch"],
    )
    pr_to_item = _pr_item_key_map(ledger)
    merge_ready = [
        {
            "pr": entry["pr"],
            "item_key": pr_to_item.get(entry["pr"], f"pr:{entry['pr']}"),
            "title": (pr_by_number.get(entry["pr"]) or {}).get("title", ""),
            "head_sha": entry["head_sha"],
            "base_sha": entry["base_sha"],
            "policy_sha": entry["policy_sha"],
        }
        for entry in gate_state["fresh"]
    ]
    stale_merge_ready = [
        {
            "pr": entry["pr"],
            "item_key": pr_to_item.get(entry["pr"], f"pr:{entry['pr']}"),
            "title": (pr_by_number.get(entry["pr"]) or {}).get("title", ""),
            "reasons": entry["reasons"],
            "gated_head_sha": entry["head_sha"],
            "gated_base_sha": entry["base_sha"],
            "gated_policy_sha": entry["policy_sha"],
            "live_head_sha": entry["live_head_sha"],
            "live_base_sha": entry["live_base_sha"],
            "current_policy_sha": entry["live_policy_sha"],
        }
        for entry in gate_state["stale"]
    ]
    parked = [
        {
            "item_key": row.get("item_key"),
            "needs": row.get("needs"),
            "reason": row.get("reason"),
            "tried": row.get("tried"),
            "recommendation": row.get("recommendation"),
        }
        for row in _parked_rows(ledger)
    ]
    lease = state.get("lease")
    lease_live = lease is not None and lease_is_live(lease, now)
    lease_out = {
        "held": lease_live,
        "holder": lease.get("holder") if lease_live else None,
        "expires_at": lease.get("expires_at") if lease_live else None,
    }
    run_end: dict[str, str] = {}
    for row in ledger:
        if row.get("event") == "run-end" and isinstance(row.get("run_id"), str):
            run_end[row["run_id"]] = row.get("at")
    runs = [
        {
            "run_id": row["run_id"],
            "started_at": row.get("at"),
            "ended_at": run_end.get(row["run_id"]),
        }
        for row in ledger
        if row.get("event") == "run" and isinstance(row.get("run_id"), str)
    ]
    payload = {
        "policy": _policy_view(policy),
        "state_dir": str(root),
        "lease": lease_out,
        "in_flight": [_job_summary(job) for job in open_jobs(ledger)],
        "parked": parked,
        "merge_ready": merge_ready,
        "stale_merge_ready": stale_merge_ready,
        "main_health": _main_health_brief(main_health),
        "cap": cap_counts(policy["effective"], ledger, open_prs),
        "recent_runs": runs[-10:],
    }
    return payload, 0


def cmd_dry_run(ctx: Context, args):
    policy = ctx.policy()
    root = ctx.state_root()
    ledger = read_ledger(root)
    state = _read_state_readonly(root)
    now = utcnow()
    lease = state.get("lease")
    held = lease is not None and lease_is_live(lease, now)
    observation = build_observation(
        ctx, policy, ledger, proposal=getattr(args, "proposal", None)
    )
    main_health = evaluate_main_health(
        policy["effective"],
        policy["policy_sha"],
        observation["default_tip"],
        observation["check_runs"],
        ledger,
    )
    cap = cap_counts(policy["effective"], ledger, observation["open_prs"])
    if held:
        return {
            "action": "would_refuse",
            "item": None,
            "job": None,
            "reasons": ["lease_held"],
            "create_ready": False,
            "main_health": main_health,
            "cap": cap,
            "policy": _policy_view(policy),
            "lease": {"would_acquire": False, "held": True},
        }, 0
    selection = select_next(
        policy["effective"],
        main_health,
        observation["default_tip"],
        observation["open_issues"],
        observation["open_prs"],
        observation["alerts"],
        observation["pr_files"],
        ledger,
        proposal=getattr(args, "proposal", None),
        policy_sha=policy["policy_sha"],
        default_branch=observation["default_branch"],
        pr_states=observation.get("pr_states"),
    )
    if selection["action"] == "resume":
        action, item, job, reasons, create_ready = "would_run", None, selection["job"], [], False
    elif selection["action"] == "start":
        action, item, job, reasons, create_ready = "would_run", selection["item"], None, [], False
    else:
        action = "would_refuse"
        item = None
        job = None
        reasons = [selection["reason"]]
        create_ready = bool(selection["create_ready"])
    return {
        "action": action,
        "item": item,
        "job": job,
        "reasons": reasons,
        "create_ready": create_ready,
        "main_health": main_health,
        "cap": cap,
        "policy": _policy_view(policy),
        "lease": {"would_acquire": True, "held": False},
    }, 0


def cmd_digest(ctx: Context, args):
    policy = ctx.policy()
    root = ctx.state_root()
    ledger = read_ledger(root)
    observation = build_observation(ctx, policy, ledger, include_pr_files=False)
    main_health = evaluate_main_health(
        policy["effective"],
        policy["policy_sha"],
        observation["default_tip"],
        observation["check_runs"],
        ledger,
    )
    pr_by_number = {}
    for entry in observation["open_prs"]:
        try:
            pr_by_number[int(entry.get("number"))] = entry
        except (TypeError, ValueError):
            pass
    gate_state = gate_allow_open_prs(
        ledger,
        observation["open_prs"],
        observation["default_tip"],
        policy["policy_sha"],
        observation["default_branch"],
    )
    pr_to_item = _pr_item_key_map(ledger)
    host = observation.get("host") or "github.com"
    merge_ready = [
        {
            "pr": entry["pr"],
            "item_key": pr_to_item.get(entry["pr"], f"pr:{entry['pr']}"),
            "title": (pr_by_number.get(entry["pr"]) or {}).get("title", ""),
            "url": f"https://{host}/{observation['owner']}/{observation['repo']}/pull/{entry['pr']}",
            "head_sha": entry["head_sha"],
            "base_sha": entry["base_sha"],
            "policy_sha": entry["policy_sha"],
        }
        for entry in gate_state["fresh"]
    ]
    stale_merge_ready = [
        {
            "pr": entry["pr"],
            "item_key": pr_to_item.get(entry["pr"], f"pr:{entry['pr']}"),
            "title": (pr_by_number.get(entry["pr"]) or {}).get("title", ""),
            "url": f"https://{host}/{observation['owner']}/{observation['repo']}/pull/{entry['pr']}",
            "reasons": entry["reasons"],
            "gated_head_sha": entry["head_sha"],
            "gated_base_sha": entry["base_sha"],
            "gated_policy_sha": entry["policy_sha"],
            "live_head_sha": entry["live_head_sha"],
            "live_base_sha": entry["live_base_sha"],
            "current_policy_sha": entry["live_policy_sha"],
        }
        for entry in gate_state["stale"]
    ]
    parked = [
        {
            "item_key": row.get("item_key"),
            "needs": row.get("needs"),
            "reason": row.get("reason"),
            "tried": row.get("tried"),
            "recommendation": row.get("recommendation"),
        }
        for row in _parked_rows(ledger)
    ]
    in_flight = [
        {
            "job_id": job.get("job_id"),
            "item_key": job.get("item_key"),
            "motion": job.get("motion"),
            "stage": job.get("stage"),
        }
        for job in open_jobs(ledger)
    ]
    data = {
        "generated_at": iso_z(utcnow()),
        "policy_sha": policy["policy_sha"],
        "policy_tip": policy["policy_tip"],
        "merge_ready": merge_ready,
        "stale_merge_ready": stale_merge_ready,
        "parked_for_other": parked,
        "in_flight": in_flight,
        "main_health": _main_health_brief(main_health),
    }
    data["text"] = render_digest(data)
    return data, 0


# ---------------------------------------------------------------------------
# Argument parsing and entry point
# ---------------------------------------------------------------------------


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)

    def print_help(self, file=None):
        _emit({"ok": True, "help": self.format_help()})


def _add_globals(parser: argparse.ArgumentParser, defaults: bool) -> None:
    if defaults:
        parser.add_argument("--repo", default=os.getcwd(), help="repository path (default: cwd)")
        parser.add_argument("--state-dir", default=None, help="state directory override")
        parser.add_argument("--policy-ref", default=None, help="git ref to read the policy from")
    else:
        parser.add_argument("--repo", default=argparse.SUPPRESS)
        parser.add_argument("--state-dir", default=argparse.SUPPRESS)
        parser.add_argument("--policy-ref", default=argparse.SUPPRESS)


def build_parser() -> argparse.ArgumentParser:
    global_parent = _JsonArgumentParser(add_help=False)
    _add_globals(global_parent, defaults=False)

    parser = _JsonArgumentParser(
        prog="auto_mode.py", description="PACT auto-mode deterministic gate CLI"
    )
    _add_globals(parser, defaults=True)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("policy", parents=[global_parent])
    p.set_defaults(handler=cmd_policy)

    p = sub.add_parser("begin", parents=[global_parent])
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(handler=cmd_begin)

    p = sub.add_parser("end", parents=[global_parent])
    p.add_argument("--token", required=True)
    p.add_argument("--why", default=None)
    p.set_defaults(handler=cmd_end)

    p = sub.add_parser("heartbeat", parents=[global_parent])
    p.add_argument("--token", required=True)
    p.set_defaults(handler=cmd_heartbeat)

    p = sub.add_parser("select", parents=[global_parent])
    p.add_argument("--proposal", default=None)
    p.set_defaults(handler=cmd_select)

    p = sub.add_parser("job", parents=[global_parent])
    p.add_argument("--token", required=True)
    p.add_argument("--item", required=True)
    p.add_argument("--motion", default=None)
    p.add_argument("--title", default=None)
    p.add_argument("--opens-pr", action=argparse.BooleanOptionalAction, default=None)
    p.add_argument("--stage", choices=STAGES, default=None)
    p.add_argument("--branch", default=None)
    p.add_argument("--worktree", default=None)
    p.add_argument("--plan-path", default=None)
    p.add_argument("--pr", type=int, default=None)
    p.add_argument("--head", default=None)
    p.add_argument("--base", default=None)
    p.add_argument("--review-doc", default=None)
    p.set_defaults(handler=cmd_job)

    p = sub.add_parser("job-end", parents=[global_parent])
    p.add_argument("--token", required=True)
    p.add_argument("--job", required=True)
    p.add_argument("--outcome", choices=JOB_OUTCOMES, required=True)
    p.add_argument("--why", default=None)
    p.set_defaults(handler=cmd_job_end)

    p = sub.add_parser("check", parents=[global_parent])
    p.add_argument("--token", default=None)
    p.add_argument("--pr", type=int, default=None)
    p.add_argument("--head", default=None)
    p.add_argument("--base", default=None)
    p.add_argument("--main", action="store_true")
    p.set_defaults(handler=cmd_check)

    p = sub.add_parser("review", parents=[global_parent])
    p.add_argument("--token", required=True)
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--verdict", choices=REVIEW_VERDICTS, required=True)
    p.add_argument("--review-doc", required=True)
    p.add_argument("--head", required=True, help="the 40-hex commit SHA that was reviewed")
    p.add_argument(
        "--base",
        required=True,
        help="the 40-hex base tip the review was performed against",
    )
    p.set_defaults(handler=cmd_review)

    p = sub.add_parser("gate", parents=[global_parent])
    p.add_argument("--token", required=True)
    p.add_argument("--pr", type=int, required=True)
    p.set_defaults(handler=cmd_gate)

    p = sub.add_parser("park", parents=[global_parent])
    p.add_argument("--token", required=True)
    p.add_argument("--item", required=True)
    p.add_argument("--needs", choices=PARK_NEEDS, required=True)
    p.add_argument("--tried", required=True)
    p.add_argument("--recommendation", required=True)
    p.add_argument("--reason", default=None)
    p.add_argument("--motion", default=None)
    p.set_defaults(handler=cmd_park)

    p = sub.add_parser("answer", parents=[global_parent])
    p.add_argument("--item", required=True)
    p.add_argument("--text", required=True)
    p.set_defaults(handler=cmd_answer)

    p = sub.add_parser("status", parents=[global_parent])
    p.set_defaults(handler=cmd_status)

    p = sub.add_parser("dry-run", parents=[global_parent])
    p.add_argument("--proposal", default=None)
    p.set_defaults(handler=cmd_dry_run)

    p = sub.add_parser("digest", parents=[global_parent])
    p.set_defaults(handler=cmd_digest)

    return parser


def _emit(payload) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def main(argv=None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except UsageError as exc:
        _emit({"error": "usage", "detail": str(exc)})
        return 2
    try:
        state_dir_arg = getattr(args, "state_dir", None)
        if state_dir_arg is not None and (
            not isinstance(state_dir_arg, str) or not state_dir_arg.strip()
        ):
            raise UsageError("--state-dir must be non-empty")
        policy_ref_arg = getattr(args, "policy_ref", None)
        if policy_ref_arg is not None and (
            not isinstance(policy_ref_arg, str) or not policy_ref_arg.strip()
        ):
            raise UsageError("--policy-ref must be non-empty")
        if getattr(args, "policy_ref", None) and os.environ.get(
            "PACT_AUTO_MODE_ALLOW_POLICY_REF"
        ) != "1":
            raise UsageError(
                "--policy-ref is a tests/offline seam; set "
                "PACT_AUTO_MODE_ALLOW_POLICY_REF=1 to allow it"
            )
        ctx = Context(
            getattr(args, "repo", os.getcwd()),
            getattr(args, "state_dir", None),
            getattr(args, "policy_ref", None),
        )
        if ctx.policy_ref:
            production_root = get_auto_mode_dir().resolve()
            override = ctx.state_dir_override
            if override is None or override.resolve().is_relative_to(
                production_root
            ):
                raise UsageError(
                    "--policy-ref requires a non-default state root; "
                    "pass --state-dir outside the production state root"
                )
        payload, code = args.handler(ctx, args)
    except UsageError as exc:
        _emit({"error": "usage", "detail": str(exc)})
        return 2
    except PolicyMalformedError as exc:
        _emit({"reasons": ["policy_malformed"], "detail": str(exc)})
        return 1
    except FactError as exc:
        _emit({"error": exc.code, "detail": exc.detail})
        return 3
    except DenyError as exc:
        payload = {"reasons": exc.reasons}
        payload.update(exc.payload)
        _emit(payload)
        return 1
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed on any unexpected error
        _emit({"error": "unexpected_error", "detail": f"{type(exc).__name__}: {exc}"})
        return 3
    _emit(payload)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
