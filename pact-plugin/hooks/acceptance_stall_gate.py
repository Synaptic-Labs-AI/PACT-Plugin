#!/usr/bin/env python3
"""Contain lead turns that make no progress on valid pending teachbacks.

Location: pact-plugin/hooks/acceptance_stall_gate.py
Used by: acceptance_stall_launcher.py, the PreToolUse entry in hooks.json
whose matcher names the counted and wrapper tools, which imports this module and calls main(); the state shares
wait_filler_gate.py's locked per-session file. Acceptance and rejection remain
lead actions; this hook only counts non-resolution calls and stops the turn.

Only the tools on one list are counted (_COUNTED_TOOLS): each changes
something or messages someone. Every other tool is never counted and never
denied, also one this hook has never heard of, so an unlisted tool that writes
is not counted. Of the listed tools, a foreground shell command every segment
of which is on a short read-only list is not counted either (read_only_command;
a command it does not recognise is counted). A lead that only reads is
therefore not stopped by this hook.

Of the calls that write or message, these are free while a teachback is
pending, each bounded by keys in one ledger kept for the pending set:
- TaskUpdate on a teammate's task: a decision (complete it, reject its current
  revision while the store holds no current rejection, delete a pending
  teachback) is free three times per state of the task's file, so a decision
  that never lands does not stay free; one further metadata change per task
  is free once, unless it would change a pending teachback's submission,
  revision, owner, subject or status. That write is counted: as one of the
  first two counted calls it runs, and at the next counted call the count
  goes on from there, once, if the pending set is then exactly the one this
  hook worked out the write leaves (an owner change leaves it as it was; a
  removed owner, a subject, status, submission or revision change makes it
  another one). A decision drawn in between, or any other change of the
  pending set, starts the count again, and so does a write whose result
  this hook cannot work out (a field it does not model, metadata that is no
  object). From the third counted call the write is denied, so it cannot
  clear a stop that is in force. A pending set that changes with no such
  write before it starts the count again. Of a task whose file cannot be
  read, one write and one delete of a pending teachback are free. A full
  ledger never counts a decision.
- HALT and blocker bookkeeping: a TaskCreate of a signal task (metadata.type
  "algedonic" or "blocker"), eight per pending set; a TaskUpdate that
  completes a signal task, once per task; and a TaskUpdate that only adds
  blockedBy or blocks edges to or from a signal task, once per task and edge
  list. A full ledger still takes these, up to 24 of them in all.
- SendMessage: the wake for decided tasks of its recipient that it names, at
  most three sends per decision and within an hour of it; a HALT, once per
  teammate, and once per other recipient for at most eight of them (a HALT
  addressed to the lead is counted).
- TaskStop or a shutdown request aimed at a teammate: once per teammate.
Every other call of a listed tool is counted. The third and fourth counted
calls are denied and the turn goes on, so a lead that already holds the
payload can decide in the same turn; the fifth and every later one are denied
and end the turn, once a denial was returned in an earlier assistant message.
Calls of the message that made the first denial (several calls sent together)
are denied and leave the turn running. A call is placed in its message by its
tool_use_id in the transcript; a call made inside a wrapper (the transcript
names no inner call until after it has run), or one not found there, cannot
be placed, and it, or any call after such a call's denial, ends
the turn from the fifth counted call as before. The first counted call after
a new prompt the user typed starts the count again; a prompt is a user line
of the transcript whose origin is human, and when none can be found the
count is kept. Nothing in this hook starts
the next turn: a turn that ended with no teammate message queued waits for the
user.

Each task file is read once per call, into one snapshot every rule uses, so a
file cannot be unreadable for one check and readable for the next. A pending
task file that cannot be read is not a change of the pending set.

The hook runs on every counted or wrapper call of every session, so a frame
of another event, a tool that is not counted, a read-only shell command, a frame whose
agent_type is not a lead spelling, or a frame with no agent_type in a session
that can resolve no team exits before the shared package is imported. A frame
the hook cannot use (no JSON object, no usable session id, no tool_input
object) is allowed without a word, because the hook cannot tell whose call it
is. Run as a script, the hook loads the
shared modules without running the shared package's own imports, which no
module on its path needs.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import time
from collections import namedtuple

_ALLOW_OUTPUT = json.dumps({"suppressOutput": True})
_MAX_NON_RESOLUTION = 3
# Counted calls from the third are denied; from this one the turn is ended too.
_END_TURN_AT = 5
# How often one decision on an unchanged task file, and one decision's wake,
# are free: the call itself and two retries after a failure no hook frame shows.
# A decision another hook or the user refuses uses one up too, and the fourth
# is counted: handoff_ordering_gate refuses an accept that also carries a
# specialist owner and addBlockedBy, and bootstrap_gate refuses every call when
# it fails to load. A refund would keep a decision refused every time free for
# ever.
_MAX_ATTEMPTS = 3
# Free HALTs to recipients that resolve to no teammate, per pending set.
_MAX_OTHER_HALTS = 8
# A wake credit older than this is dropped: its decision is long settled.
_CREDIT_TTL_SECONDS = 3600
_WAKE_FIELD = "acceptance_wakes"
_LEDGER_FIELD = "acceptance_ledger"
_MAX_WAKE_CREDITS = 64
# A full ledger counts the call, unless it is a decision. No key is ever
# dropped to make room: a dropped key would make its once-only call free again.
_MAX_LEDGER_KEYS = 256
_MAX_NAMED_PENDING = 8
_SAFE_SESSION_ID = re.compile(r"[A-Za-z0-9_-]+")
_SHA256 = re.compile(r"[0-9a-f]{64}")
# Mirrors shared.pact_context.LEAD_AGENT_TYPES so a teammate frame exits before
# the shared package is imported; a test pins the two together.
_LEAD_AGENT_TYPES = frozenset({"PACT:pact-orchestrator", "pact-orchestrator"})
# Mirrors shared.agent_handoff_marker.SIGNAL_TASK_TYPES; a test pins the two.
_SIGNAL_TASK_TYPES = ("blocker", "algedonic")
# The only tools this hook counts: each changes something or messages someone.
# Any other tool is allowed with nothing written, also one this hook has never
# heard of; a tool that writes and is not listed here is therefore not counted.
_COUNTED_TOOL_NAMES = (
    "Edit", "MultiEdit", "Write", "NotebookEdit", "Bash", "TaskCreate",
    "TaskUpdate", "TaskStop", "SendMessage", "Agent", "Task", "CronCreate",
    "CronDelete", "Workflow", "RemoteTrigger", "PushNotification",
    "EnterWorktree", "ExitWorktree", "KillShell",
)
_COUNTED_TOOLS = frozenset(_COUNTED_TOOL_NAMES)
# Free signal tasks (HALT, blocker) per pending set.
_MAX_SIGNAL_TASKS = 8
# HALT and blocker bookkeeping keys a full ledger still takes: eight creates,
# eight closes and eight edge lists.
_SIGNAL_KEYS_PAST_FULL = 3 * _MAX_SIGNAL_TASKS
# Assistant messages that made a denial, kept per episode.
_MAX_DENIAL_MESSAGES = 4
# How much of the end of the transcript is searched for a call's message.
_TRANSCRIPT_TAIL_BYTES = 4 * 1024 * 1024
_TOP_LEVEL_TOOL_USE_ID = re.compile(r"toolu_[A-Za-z0-9_]{8,80}")
# Wrappers, never counted and never denied: each tool call made inside one
# fires its own frame and is judged there, the harness adds Poll calls the lead
# did not choose, and a lead that reaches every tool through a wrapper could
# decide nothing if the wrapper were denied. A lead that only polls, or runs
# scripts that call no tool, would then never be told anything, so a wrapper
# call is allowed with a notice of what is pending once the stop is in force,
# or once two wrapper calls have passed with the pending set unchanged.
_WRAPPER_TOOLS = frozenset({"REPL", "Poll"})
_WRAPPER_FIELD = "acceptance_wrappers"
_SILENT_WRAPPER_CALLS = _MAX_NON_RESOLUTION - 1
_DECISIONS = ("accepted", "rejected", "deleted")
_REJECTION_KEYS = ("teachback_rejection", "handoff_rejection")
# What a pending teachback is, as a lead write may not change it for free.
_SUBMISSION_METADATA = ("teachback_submit", "revision_number")
_SUBMISSION_FIELDS = ("owner", "subject", "status")
# Shell commands that only read whatever their arguments are.
_PLAIN_READERS = frozenset({
    "cat", "head", "ls", "wc", "grep", "egrep", "fgrep", "jq", "cut",
    "tr", "stat", "basename", "dirname", "realpath", "readlink", "pwd",
    "echo", "printf", "true", "false", "test", "[", "diff", "cmp", "which",
    "cd",
})
# Readers that read nothing by themselves. A command made only of these is the
# no-op a stalled lead fills a turn with, so it is counted; beside a command
# that reads they are how a read is composed (cd dir && ..., ... || echo no).
_CONNECTIVES = frozenset({"echo", "printf", "true", "false", "cd"})
_OPERATOR_CHARS = frozenset("|&;<>()")
_SEGMENT_OPERATORS = frozenset({"|", "&&", "||", ";"})
# A line break between two commands: it separates them as ";" does.
_LINE_BREAK = (";", True)
# date options that take the next argument as their value, each with the
# length of its shortest prefix GNU date completes.
_DATE_VALUE_OPTIONS = (
    ("--date", 4), ("--reference", 4), ("--file", 3), ("--rfc-3339", 7),
)
# A redirection that writes no file, with whitespace before it.
_NULL_REDIRECT = re.compile(r"(?<=\s)(?:2>&1|[12&]?>\s?/dev/null)(?=\s|[|;&]|\Z)")
_FIND_WRITES = frozenset({
    "-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0",
    "-fprintf", "-fls",
})
_SED_PRINT = re.compile(r"(?:\d+|\$)(?:,(?:\d+|\$))?p")
_GIT_READS = frozenset({
    "status", "log", "diff", "show", "rev-parse", "ls-files", "ls-tree",
    "blame", "describe", "merge-base", "rev-list", "cat-file", "grep",
    "show-ref", "for-each-ref", "shortlog", "name-rev", "check-ignore",
    "count-objects", "cherry", "range-diff", "version",
})
# Each long option and subcommand that `git <command>
# --git-completion-helper-all` prints (git 2.56.1), as it prints them ("="
# marks an option that takes a value): (reads, counted). The census test
# checks every printed option against this split.
_GIT_OPTIONS = {
    command: (frozenset(reads.split()), frozenset(counted.split()))
    for command, (reads, counted) in {
        "ls-remote": (
            "--quiet --tags --branches --heads --refs --get-url --sort= "
            "--exit-code --symref --server-option= --no-quiet --no-upload-pack "
            "--no-exec --no-tags --no-branches --no-heads --no-refs --no-get-url "
            "--no-sort --no-exit-code --no-symref --no-server-option",
            "--upload-pack= --exec=",
        ),
        "notes": (
            "--ref= list show get-ref --no-ref",
            "add copy append edit merge remove prune",
        ),
        "reflog": (
            "show list exists",
            "write delete drop expire",
        ),
        "symbolic-ref": (
            "--quiet --short --recurse --no-quiet --no-delete --no-short "
            "--no-recurse",
            "--delete",
        ),
        "fsck": (
            "--verbose --unreachable --dangling --tags --root --cache --reflogs "
            "--full --connectivity-only --strict --progress --name-objects "
            "--references --no-verbose --no-unreachable --no-dangling --no-tags "
            "--no-root --no-cache --no-reflogs --no-full --no-connectivity-only "
            "--no-strict --no-lost-found --no-progress --no-name-objects "
            "--no-references",
            "--lost-found",
        ),
        "grep": (
            "--cached --no-index --untracked --exclude-standard "
            "--recurse-submodules --invert-match --ignore-case --word-regexp "
            "--text --recursive --max-depth= --extended-regexp --basic-regexp "
            "--fixed-strings --perl-regexp --line-number --column --full-name "
            "--files-with-matches --name-only --files-without-match --null "
            "--only-matching --count --color --break --heading --context= "
            "--before-context= --after-context= --threads= --show-function "
            "--function-context --and --or --not --quiet --all-match --ext-grep "
            "--max-count= --index --no-cached --no-untracked --no-exclude-standard "
            "--no-recurse-submodules --no-invert-match --no-ignore-case "
            "--no-word-regexp --no-text --no-textconv --no-recursive "
            "--no-extended-regexp --no-basic-regexp --no-fixed-strings "
            "--no-perl-regexp --no-line-number --no-column --no-full-name "
            "--no-files-with-matches --no-name-only --no-files-without-match "
            "--no-null --no-only-matching --no-count --no-color --no-break "
            "--no-heading --no-context --no-threads --no-show-function "
            "--no-function-context --no-quiet --no-all-match "
            "--no-open-files-in-pager --no-ext-grep --no-max-count",
            "--textconv --open-files-in-pager",
        ),
        "show-ref": (
            "--tags --branches --heads --exists --verify --head --dereference "
            "--hash --abbrev --quiet --exclude-existing --no-tags --no-branches "
            "--no-heads --no-exists --no-verify --no-head --no-dereference "
            "--no-hash --no-abbrev --no-quiet",
            "",
        ),
        "for-each-ref": (
            "--shell --perl --python --tcl --omit-empty --count= --format= "
            "--start-after= --color --exclude= --sort= --points-at= --merged "
            "--no-merged --contains --no-contains --ignore-case --stdin "
            "--include-root-refs --no-shell --no-perl --no-python --no-tcl "
            "--no-omit-empty --no-count --no-format --no-start-after --no-color "
            "--no-exclude --no-sort --no-points-at --no-ignore-case --no-stdin "
            "--no-include-root-refs",
            "",
        ),
        "shortlog": (
            "--committer --numbered --summary --email --group= --no-committer "
            "--no-numbered --no-summary --no-email --no-group",
            "",
        ),
        "name-rev": (
            "--name-only --tags --refs= --exclude= --all --stdin --annotate-stdin "
            "--undefined --always --peel-tag --no-name-only --no-tags --no-refs "
            "--no-exclude --no-all --no-stdin --no-annotate-stdin --no-undefined "
            "--no-always --no-peel-tag",
            "",
        ),
        "check-ignore": (
            "--quiet --verbose --stdin --non-matching --no-index --index "
            "--no-quiet --no-verbose --no-stdin --no-non-matching",
            "",
        ),
        "count-objects": (
            "--verbose --human-readable --no-verbose --no-human-readable",
            "",
        ),
        "cherry": (
            "--abbrev --verbose --no-abbrev --no-verbose",
            "",
        ),
        "range-diff": (
            "--creation-factor= --no-dual-color --notes --diff-merges= "
            "--max-memory= --remerge-diff --left-only --right-only --patch "
            "--no-patch --unified --function-context --raw --patch-with-raw "
            "--patch-with-stat --numstat --shortstat --dirstat --cumulative "
            "--dirstat-by-file --check --summary --name-only --name-status --stat "
            "--stat-width= --stat-name-width= --stat-graph-width= --stat-count= "
            "--compact-summary --binary --full-index --color --ws-error-highlight= "
            "--abbrev --src-prefix= --dst-prefix= --line-prefix= --no-prefix "
            "--default-prefix --inter-hunk-context= --output-indicator-new= "
            "--output-indicator-old= --output-indicator-context= --break-rewrites "
            "--find-renames --irreversible-delete --find-copies "
            "--find-copies-harder --no-renames --rename-empty --follow --minimal "
            "--ignore-all-space --ignore-space-change --ignore-space-at-eol "
            "--ignore-cr-at-eol --ignore-blank-lines --ignore-matching-lines= "
            "--indent-heuristic --patience --histogram --diff-algorithm= "
            "--anchored= --word-diff --word-diff-regex= --color-words "
            "--color-moved --color-moved-ws= --relative --text --exit-code --quiet "
            "--ignore-submodules --submodule --ita-invisible-in-index "
            "--ita-visible-in-index --pickaxe-all --pickaxe-regex --rotate-to= "
            "--skip-to= --find-object= --diff-filter= --max-depth= --dual-color "
            "--patch --no-creation-factor --no-notes --no-diff-merges "
            "--no-max-memory --no-remerge-diff --no-left-only --no-right-only "
            "--no-function-context --no-compact-summary --no-full-index --no-color "
            "--no-abbrev --no-find-copies-harder --no-rename-empty --no-follow "
            "--no-ignore-matching-lines --no-indent-heuristic --no-color-moved "
            "--no-color-moved-ws --no-relative --no-text --no-exit-code --no-quiet "
            "--no-ext-diff --no-textconv",
            "--ext-diff --textconv --output=",
        ),
        "worktree list": (
            "--porcelain --verbose --expire= --no-porcelain --no-verbose "
            "--no-expire",
            "",
        ),
        "stash show": (
            "--include-untracked --only-untracked --no-include-untracked",
            "",
        ),
        "config": (
            "list get",
            "set unset rename-section remove-section edit",
        ),
        "config get": (
            "--global --system --local --worktree --file= --blob= --all --regexp "
            "--value= --fixed-value --url= --null --name-only --show-origin "
            "--show-scope --show-names --type= --bool --int --bool-or-int "
            "--bool-or-str --path --expiry-date --includes --default= --no-global "
            "--no-system --no-local --no-worktree --no-file --no-blob --no-all "
            "--no-regexp --no-value --no-fixed-value --no-url --no-null "
            "--no-name-only --no-show-origin --no-show-scope --no-show-names "
            "--no-type --no-includes --no-default",
            "",
        ),
        "config list": (
            "--global --system --local --worktree --file= --blob= --null "
            "--name-only --show-origin --show-scope --show-names --type= --bool "
            "--int --bool-or-int --bool-or-str --path --expiry-date --includes "
            "--no-global --no-system --no-local --no-worktree --no-file --no-blob "
            "--no-null --no-name-only --no-show-origin --no-show-scope "
            "--no-show-names --no-type --no-includes",
            "",
        ),
        "branch": (
            "--verbose --quiet --track --color --remotes --contains --no-contains "
            "--with --without --abbrev --all --omit-empty --list --show-current "
            "--create-reflog --dry-run --force --merged --no-merged --forked= "
            "--column --sort= --points-at= --ignore-case --recurse-submodules "
            "--format= --no-verbose --no-quiet --no-track --no-set-upstream "
            "--no-set-upstream-to --no-unset-upstream --no-color --no-abbrev "
            "--no-delete --no-move --no-omit-empty --no-copy --no-show-current "
            "--no-create-reflog --no-edit-description --no-dry-run --no-force "
            "--no-column --no-sort --no-ignore-case --no-recurse-submodules "
            "--no-format",
            "--set-upstream --set-upstream-to= --unset-upstream --delete --move "
            "--copy --edit-description --delete-merged= --no-list --no-points-at",
        ),
        "tag": (
            "--list --annotate --message= --file= --trailer= --edit --sign "
            "--cleanup= --local-user= --force --create-reflog --column --contains "
            "--no-contains --with --without --merged --no-merged --omit-empty "
            "--sort= --points-at --format= --color --ignore-case --no-annotate "
            "--no-file --no-trailer --no-edit --no-sign --no-cleanup "
            "--no-local-user --no-force --no-create-reflog --no-column "
            "--no-omit-empty --no-sort --no-format --no-color --no-ignore-case",
            "--delete --verify --no-points-at",
        ),
        "remote": (
            "--verbose get-url --no-verbose",
            "add rename rm remove set-head set-branches set-url show prune update",
        ),
        "remote get-url": (
            "--push --all --no-push --no-all",
            "",
        ),
    }.items()
}
# The short options allowed on the commands that read only the options
# _GIT_OPTIONS lists; a long option it does not list is counted there too.
_GIT_SHORTS = {"symbolic-ref": "q", "notes": "", "worktree list": "vz", "remote": "v", "remote get-url": ""}
# A sort key by signature: git checks the signature, which runs gpg.
_SIGNATURE_SORT = re.compile(r"-?(?:v(?:ersion)?:)?signature(?::.*)?")
_GIT_LIST_FLAGS = {
    "branch": frozenset({
        "-a", "-r", "-v", "-vv", "-l", "--list", "--all", "--remotes",
        "--show-current",
    }),
    "tag": frozenset({"-l", "--list"}),
}
# A filter makes git branch and tag list, so a word beside it is a pattern.
_GIT_FILTERS = frozenset({
    "--contains", "--no-contains", "--with", "--without", "--merged",
    "--no-merged", "--points-at", "--forked",
})
_GIT_CONFIG_MODES = frozenset({"--get", "--get-all", "--get-regexp", "--list", "-l"})
_GIT_CONFIG_FLAGS = frozenset({
    "--global", "--system", "--local", "--worktree", "--show-origin",
    "--show-scope", "--name-only", "-z", "--null", "--includes",
    "--no-includes", "--all", "--regexp", "--fixed-value", "--bool", "--int",
    "--bool-or-int", "--bool-or-str", "--path", "--expiry-date", "--show-names",
})
_GIT_CONFIG_VALUES = frozenset({
    "--file", "-f", "--blob", "--type", "--default", "--value", "--url",
})
# sed options that change only how it reads and prints.
_SED_READ_OPTIONS = frozenset({
    "--quiet", "--silent", "--regexp-extended", "--separate", "--null-data",
    "--unbuffered", "--posix", "--debug",
})
# gh api options that take a value; any other short option but -i is not
# known to read.
_GH_API_SHORT_VALUES = frozenset("fFXHqtp")
_GH_API_LONG_VALUES = frozenset({
    "--method", "--field", "--raw-field", "--input", "--header", "--jq",
    "--template", "--preview", "--hostname", "--cache",
})
_GH_READS = {
    "pr": frozenset({"view", "list", "checks", "diff", "status"}),
    "issue": frozenset({"view", "list", "status"}),
    "run": frozenset({"view", "list"}),
    "release": frozenset({"view", "list"}),
    "repo": frozenset({"view", "list"}),
    "auth": frozenset({"status"}),
    "workflow": frozenset({"view", "list"}),
    "label": frozenset({"list"}),
    "search": frozenset({"issues", "prs", "repos", "code", "commits"}),
    "gist": frozenset({"view", "list"}),
    "cache": frozenset({"list"}),
    "variable": frozenset({"get", "list"}),
    "secret": frozenset({"list"}),
    "ruleset": frozenset({"view", "list"}),
    "org": frozenset({"list"}),
    "project": frozenset({"view", "list"}),
    "codespace": frozenset({"view", "list"}),
    "extension": frozenset({"list"}),
}
_GH_GROUP_ALIASES = {"rs": "ruleset", "cs": "codespace", "ext": "extension", "extensions": "extension"}
# The plugin's own helper commands that only read and that the lead's
# instructions give as a shell command: (script under the plugin root,
# arguments). python3 is otherwise no reader.
_PLUGIN_READS = frozenset({
    ("skills/pact-memory/scripts/cli.py", ("project-file",)),
})
# The documented HALT text: an optional "[sender]" tag and warning sign, then
# HALT followed by a colon or the end of the text.
_HALT_TEXT = re.compile(r"\s*(?:\[[^\]\n]*\]\s*)?(?:⚠️?\s*)?HALT(?::|\s*\Z)")
_ORDERING = (
    "Confirms, nudges, dispatch and watcher arming wait until nothing is "
    "pending."
)


# namedtuple, not typing.NamedTuple: collections is loaded already by json,
# and typing would add its import to every call this hook sees.
class PendingTeachback(namedtuple("PendingTeachback", "task_id revision content_sha256 owner")):
    __slots__ = ()


class Snapshot(namedtuple("Snapshot", "raw tasks by_id")):
    """Every task file of the team, as one pass over the directory read it.
    raw: file stem -> the file's bytes, or None when it could not be read;
    tasks: file stem -> the task object, for each file that parses;
    by_id: task id -> file stem, for each file that parses."""
    __slots__ = ()

    def unreadable(self, stem: object) -> bool:
        """True for a file that is there and is not a task right now: a write
        caught part-way, or a damaged file. A file that is gone is not here."""
        return stem in self.raw and stem not in self.tasks


class TaskRecord(namedtuple("TaskRecord", "owner revision status metadata")):
    """A task a teammate owns, as the snapshot shows it."""
    __slots__ = ()


class AuthorityWrite(namedtuple(
    "AuthorityWrite", "task_id owner revision decision credited key limit"
)):
    """A lead write to a teammate's task. owner is "" when the task's file
    could not be read. decision is "" for a write that decides nothing (an
    audit note). credited: it leaves a wake credit. key and limit: the ledger
    key the write draws while something is pending, and how many times."""
    __slots__ = ()


def _sha256(data: bytes) -> str:
    # Imported here: a call that exits early hashes nothing.
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _config_root() -> str:
    """Mirrors shared.paths.get_claude_config_dir so the early exit does not
    import the shared package; a test pins the two together."""
    raw = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    home = os.path.expanduser("~")
    if not raw:
        return os.path.join(home, ".claude")
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return os.path.join(home, raw[2:])
    return raw


_REGISTRY_READ_MAX_BYTES = 1 << 20


def may_resolve_a_team(frame: dict) -> bool:
    """Standard-library superset of the routes by which the lead's own frame
    resolves a team (shared.background_work.frame_team_and_name): a session
    context file, the frame's own team_name, or a teammate-registry row.
    False means no store can resolve, so nothing could be counted. Any doubt
    answers True and the full check runs. The name@team agent_id route is
    left out because no hook may read agent_id to decide a role: a frame whose
    only team route is its agent_id exits uncounted, and an untyped frame that
    resolves by one of the three routes is counted as the lead whether or not
    it carries an agent_id."""
    if isinstance(frame.get("team_name"), str):
        return True
    session_id = frame.get("session_id")
    if not session_id:
        return False
    if not isinstance(session_id, str) or not _SAFE_SESSION_ID.fullmatch(session_id):
        return True
    try:
        sessions = os.path.join(_config_root(), "pact-sessions")
        try:
            registry_path = os.path.join(sessions, ".teammate-registry.jsonl")
            with open(registry_path, "rb") as registry:
                rows = registry.read(_REGISTRY_READ_MAX_BYTES + 1)
            # A registry over the bound is read as a missing one.
            if len(rows) <= _REGISTRY_READ_MAX_BYTES and session_id.encode() in rows:
                return True
        except FileNotFoundError:
            pass
        with os.scandir(sessions) as slugs:
            return any(
                os.path.exists(os.path.join(
                    slug.path, session_id, "pact-session-context.json"
                ))
                for slug in slugs
            )
    except FileNotFoundError:
        return False
    except Exception:  # noqa: BLE001 — doubt runs the full check
        return True


def _shell_words(command: str) -> list | None:
    """The command as (text, is an operator) pairs, or None for a command
    this hook does not read: a command or backtick substitution, ANSI-C or
    locale quoting ($' and $"), a backslash outside quotes that is not a line
    continuation, a line break inside double quotes, a carriage return, an
    unclosed quote. A line break between commands reads as ";", one at the
    end is dropped, and a comment is skipped. Quoted text is never an
    operator."""
    tokens: list = []
    word = None
    quote = ""
    index = 0
    while index < len(command):
        char = command[index]
        if quote == "'":
            if char == "'":
                quote = ""
            else:
                word += char
        elif (
            char in "`\r"
            or command.startswith("$(", index)
            or (char == "\n" and quote)
        ):
            return None
        elif quote == '"':
            if char == '"':
                quote = ""
            elif char == "\\" and index + 1 < len(command):
                index += 1
                # A backslash before a line break joins the lines.
                if command[index] != "\n":
                    word += command[index]
            else:
                word += char
        elif command.startswith(("$'", '$"'), index):
            return None
        elif command.startswith("\\\n", index):
            index += 1
        elif char == "\\":
            return None
        elif char in "'\"":
            quote = char
            word = word or ""
        elif char in " \t\n" or char in _OPERATOR_CHARS:
            if word is not None:
                tokens.append((word, False))
                word = None
            if char == "\n":
                # After an operator the line break only continues the list.
                if tokens and not tokens[-1][1]:
                    tokens.append(_LINE_BREAK)
            elif char in _OPERATOR_CHARS:
                # Two operator characters side by side are one operator.
                if tokens and command[index - 1] in _OPERATOR_CHARS:
                    tokens[-1] = (tokens[-1][0] + char, True)
                else:
                    tokens.append((char, True))
        elif word is None and char == "#":
            # A comment runs to the end of its line.
            end = command.find("\n", index)
            index = len(command) if end < 0 else end
            continue
        else:
            word = (word or "") + char
        index += 1
    if quote:
        return None
    if word is not None:
        tokens.append((word, False))
    if tokens and tokens[-1] is _LINE_BREAK:
        tokens.pop()
    return tokens


def _git_reads(args: list) -> bool:
    args = list(args)
    while args and args[0] in ("-C", "--no-pager"):
        del args[: 2 if args[0] == "-C" else 1]
    # --output writes a file. The read verbs that take it complete no prefix
    # of a long option, and --ours and --output-indicator-* are reads.
    if not args or any(arg.split("=", 1)[0] == "--output" for arg in args):
        return False
    verb, rest = args[0], args[1:]
    if verb == "stash" and rest[:1] == ["show"]:
        verb, rest = "stash show", rest[1:]
    if verb in _GIT_READS or verb == "stash show" or (verb == "stash" and rest[:1] == ["list"]):
        return not any(_git_runs_a_program(verb, arg) for arg in rest) and (
            _git_grep_reads(rest)
            if verb == "grep"
            else verb not in _GIT_OPTIONS or _git_words(verb, rest) is not None
        )
    if verb == "worktree":
        return rest[:1] == ["list"] and _git_words("worktree list", rest[1:]) == []
    if verb == "reflog":
        # Any first word but a writing subcommand is a read one or a ref.
        return (not rest or rest[0] not in _GIT_OPTIONS["reflog"][1]) and not any(
            _git_runs_a_program(verb, arg) for arg in rest
        )
    if verb == "notes":
        words = _git_words(verb, rest, subcommand=True)
        return words is not None and (not words or words[0] in _GIT_OPTIONS["notes"][0])
    if verb == "ls-remote":
        # Older git also took -u for --upload-pack.
        return _git_words(verb, rest) is not None and not any(
            not arg.startswith("--") and arg.startswith("-") and "u" in arg for arg in rest
        )
    if verb == "symbolic-ref":
        words = _git_words(verb, rest)
        return words is not None and len(words) == 1
    if verb == "fsck":
        return _git_words(verb, rest) is not None
    if verb == "var":
        return rest == ["-l"] or (len(rest) == 1 and not rest[0].startswith("-"))
    if verb == "config":
        return _git_config_reads(rest)
    if verb in ("branch", "tag"):
        return _git_list_reads(verb, rest)
    if verb == "remote":
        words = _git_words(verb, rest, subcommand=True)
        if not words:
            return words is not None
        names = _git_words("remote get-url", words[1:]) if words[0] in _GIT_OPTIONS[verb][0] else None
        return names is not None and len(names) == 1
    return False


def _git_option(command: str, arg: str) -> tuple[bool | None, str | None, bool]:
    """Read a long option of git <command> as git parses it: its whole name,
    or a prefix of the options _GIT_OPTIONS lists. Returns whether it reads
    (None for an option not listed; False when the option, or any option the
    prefix could name, is counted), the option's name when only one matches,
    and whether every match takes a value."""
    reads, counted = _GIT_OPTIONS[command]
    name = arg.partition("=")[0]
    options = [option for option in reads | counted if option.startswith("--")]
    found = [option for option in options if option.rstrip("=") == name] or [
        option for option in options if len(name) > 2 and option.startswith(name)
    ]
    if not found:
        return None, None, False
    return (
        not any(option in counted for option in found),
        found[0].rstrip("=") if len(found) == 1 else None,
        all(option.endswith("=") for option in found),
    )


def _git_long(command: str, arg: str, stream) -> tuple[bool | None, str | None]:
    """_git_option's verdict and name for one long option, taking its value
    from stream when it takes one and has none attached. A %(signature)
    format and a sort by signature are counted: git checks the signature."""
    reads, name, takes_value = _git_option(command, arg)
    value = arg.partition("=")[2] if "=" in arg else (next(stream, "") if takes_value else "")
    if (name == "--format" and "%(signature" in value) or (
        name == "--sort" and _SIGNATURE_SORT.fullmatch(value)
    ):
        return False, name
    return reads, name


def _git_words(command: str, args: list, subcommand: bool = False) -> list | None:
    """The words of git <command> that are no option, or None when an option
    is counted. On a command _GIT_SHORTS names, a long option _GIT_OPTIONS
    does not list, and a short option outside the allowed letters, is counted
    too. Each word after -- is a word. With subcommand, the first word and
    every word after it are returned unread, and a word after -- is counted:
    git then takes no subcommand."""
    shorts = _GIT_SHORTS.get(command)
    words: list = []
    stream = iter(args)
    for arg in stream:
        if arg == "--":
            rest = list(stream)
            return None if subcommand and rest else words + rest
        if arg.startswith("--"):
            reads, _ = _git_long(command, arg, stream)
            if reads is False or (reads is None and shorts is not None):
                return None
        elif arg.startswith("-") and len(arg) > 1:
            if shorts is not None and not set(arg[1:]) <= set(shorts):
                return None
        elif subcommand:
            return [arg, *stream]
        else:
            words.append(arg)
    return words


def _git_grep_reads(args: list) -> bool:
    """False for git grep given -O, or a long option that is counted or that
    could name a counted one (from --op, --open-files-in-pager, which runs a
    pager on the matching files). A value option takes the rest of its
    cluster or the next word, so a pattern such as -e -O is not read as an
    option."""
    stream = iter(args)
    for arg in stream:
        if arg == "--":
            return True
        if arg.startswith("--"):
            if _git_long("grep", arg, stream)[0] is False:
                return False
        elif arg.startswith("-") and len(arg) > 1:
            for index, letter in enumerate(arg[1:], 1):
                if letter == "O":
                    return False
                if letter in "CBAfem":
                    if index == len(arg) - 1:
                        next(stream, None)
                    break
    return True


def _git_config_reads(args: list) -> bool:
    """True for git config that prints values: a get or list mode, or the
    subcommands get and list, with read options only, or one key alone. A
    value, a write option, a second mode or a word with no "." (git config
    edit) is counted. The subcommands take the long options _GIT_OPTIONS
    lists for them."""
    sub = args[0] if args[:1] in (["get"], ["list"]) else None
    mode = sub
    keys: list[str] = []
    stream = iter(args[1:] if mode else args)
    for arg in stream:
        name, attached, _ = arg.partition("=")
        if sub and arg.startswith("--"):
            reads, _, takes_value = _git_option("config " + sub, arg)
            if not reads or (takes_value and not attached and next(stream, None) is None):
                return False
        elif name in _GIT_CONFIG_VALUES:
            if not attached and next(stream, None) is None:
                return False
        elif arg in _GIT_CONFIG_MODES and mode is None:
            mode = arg
        elif arg.startswith("-"):
            if arg not in _GIT_CONFIG_FLAGS:
                return False
        else:
            keys.append(arg)
    if mode in ("list", "--list", "-l"):
        return not keys
    if mode in ("--get", "--get-all", "--get-regexp"):
        return 1 <= len(keys) <= 2
    return len(keys) == 1 and "." in keys[0]


def _git_list_reads(verb: str, args: list) -> bool:
    """True for git branch or tag that lists: no option that writes, cancels
    listing or checks a signature, and a name only beside -l/--list, a filter
    or tag -n, where it is a pattern. A name with no such option creates a
    branch or tag. A value option written without "=" takes the next word,
    as git does."""
    listing, named = False, False
    stream = iter(args)
    for arg in stream:
        if arg.startswith("--") and len(arg) > 2:
            reads, name = _git_long(verb, arg, stream)
            if not reads:
                return False
            listing = listing or name in _GIT_FILTERS or name == "--list"
        elif verb == "tag" and re.fullmatch(r"-n\d*", arg):
            listing = True
        elif arg in _GIT_LIST_FLAGS[verb]:
            listing = listing or arg == "-l"
        elif arg.startswith("-"):
            return False
        else:
            named = True
    return listing or not named


def _sed_reads(args: list) -> bool:
    """True for sed -n whose script, the first word that is no option, is a
    line-range print, with read options only. -i, -e, -f and any other
    option are counted."""
    words = [arg for arg in args if not arg.startswith("-")]
    quiet = False
    for arg in args:
        if arg in _SED_READ_OPTIONS or re.fullmatch(r"-[nErsuz]+", arg):
            quiet = quiet or arg in ("--quiet", "--silent") or (arg[1] != "-" and "n" in arg)
        elif arg.startswith("-"):
            return False
    return quiet and bool(words) and _SED_PRINT.fullmatch(words[0]) is not None


def _git_runs_a_program(verb: str, arg: str) -> bool:
    """True for an option that itself asks a read to run a program: an
    external diff driver, a textconv filter, a command to execute, or a
    signature check. A program only the repository's configuration sets up
    (a textconv driver, diff.external, core.fsmonitor, gpg.program,
    log.showSignature, a clean filter) is not counted, by ruling: an honest
    lead does not plant one, and a plain read is the same call with or
    without it."""
    name = arg.split("=", 1)[0]
    if name in ("--ext-diff", "--textconv", "--show-signature") or name.startswith("--exec"):
        return True
    # %G asks git to check a commit's signature, which runs gpg, and so does
    # for-each-ref's %(signature), whose format may be a separate word.
    if name in ("--format", "--pretty") and "%G" in arg:
        return True
    if verb == "for-each-ref" and "%(signature" in arg:
        return True
    # cat-file completes any prefix of --textconv, --text included; the other
    # read verbs complete no counted option.
    return verb == "cat-file" and (
        name == "--filters" or (len(name) >= 3 and "--textconv".startswith(name))
    )


def _gh_reads(args: list) -> bool:
    # --web opens a browser, as -w does alone or among other short flags,
    # except on gh run list, where -w is --workflow.
    web = r"-[A-Za-z]*w[A-Za-z]*" if args[:2] not in (["run", "list"], ["run", "ls"]) else "--web"
    if any(arg.split("=", 1)[0] == "--web" or re.fullmatch(web, arg) for arg in args):
        return False
    if args[:1] == ["api"]:
        return _gh_api_reads(args[1:])
    if args[:1] == ["status"]:
        return True
    # gh's own aliases: a short group name, and ls for list.
    return len(args) > 1 and ("list" if args[1] == "ls" else args[1]) in _GH_READS.get(
        _GH_GROUP_ALIASES.get(args[0], args[0]), ()
    )


def _gh_api_reads(args: list) -> bool:
    """True for a gh api request that changes nothing: a GET or HEAD, in any
    case (gh sends the method upper-cased), with or without query fields or a
    body, or a graphql query, whatever the method. A field or --input without
    a read method makes gh send a POST. gh completes no option prefix, so each
    option is matched by its whole name."""
    endpoints: list[str] = []
    method = None
    fields: list[str] = []
    body = False
    stream = iter(args)
    for arg in stream:
        if arg.startswith("--"):
            name, attached, value = arg.partition("=")
            if name in _GH_API_LONG_VALUES and not attached:
                value = next(stream, None)
        elif arg.startswith("-") and len(arg) > 1:
            name, value = arg[:2], arg[2:]
            if name[1] in _GH_API_SHORT_VALUES:
                value = value or next(stream, None)
            elif arg != "-i":
                return False
        else:
            endpoints.append(arg)
            continue
        if value is None:
            return False
        body = body or name == "--input"
        if name in ("-X", "--method"):
            method = value.upper()
        elif name in ("-f", "-F", "--field", "--raw-field"):
            fields.append(value)
    if len(endpoints) != 1:
        return False
    if endpoints[0] == "graphql":
        queries = [field[len("query="):] for field in fields if field.startswith("query=")]
        return not body and len(queries) == 1 and _graphql_reads(queries[0])
    return method in ("GET", "HEAD") or (method is None and not fields and not body)


def _graphql_reads(document: str) -> bool:
    """True for a GraphQL document that is a query: after any comment lines it
    opens with "{" or "query", and it names no mutation or subscription
    anywhere, comments included. A value gh reads from a file ("@path") cannot
    be told, so it is counted."""
    return (
        re.match(r"(?:\s|#[^\n]*\n)*(?:\{|query\b)", document) is not None
        and re.search(r"\b(?:mutation|subscription)\b", document) is None
    )


def _plugin_helper_reads(args: list, cwd: str | None) -> bool:
    """True for python3 run on one of this plugin's listed helpers with
    exactly its listed arguments. The script is this installation's own file,
    whatever spelling of its path the command uses. A relative path is read
    from cwd, the directory the command runs in; with none known (the frame
    names none, or a cd came before) it is not recognised."""
    if not args:
        return False
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = args[0]
    if not os.path.isabs(script):
        if cwd is None:
            return False
        script = os.path.join(cwd, script)
    script = os.path.realpath(script)
    return any(
        script == os.path.realpath(os.path.join(root, *helper.split("/")))
        and tuple(args[1:]) == arguments
        for helper, arguments in _PLUGIN_READS
    )


def _date_reads(args: list) -> bool:
    """False for a date that sets the clock: -s (also behind the flags that
    take no value, "-us"; after one that takes a value the letters are that
    value, "-Iseconds"), --set, or an argument that is neither an option, an
    option's value nor a +FORMAT."""
    value = False
    for arg in args:
        if value:
            value = False
        elif arg.startswith("--"):
            if arg.startswith("--s"):
                return False
            # With "=" the value is attached, and no option name starts so.
            value = any(
                len(arg) >= shortest and option.startswith(arg)
                for option, shortest in _DATE_VALUE_OPTIONS
            )
        elif arg.startswith("-"):
            if re.match(r"-[uR]*s", arg):
                return False
            value = re.fullmatch(r"-[A-Za-z]*[drf]", arg) is not None
        elif not arg.startswith("+"):
            return False
    return True


def _segment_reads(words: list, cwd: str | None = None, piped: bool = False) -> bool:
    """True for one simple command known to change nothing. A long option is
    refused by its shortest prefix, because GNU tools complete a prefix. cwd
    is the directory the command runs in when that is known; piped says the
    command reads the output of the one before it."""
    name, args = words[0], words[1:]
    # A read that follows or watches never returns: it holds the turn open.
    if any(arg.startswith("--watch") for arg in args):
        return False
    if name in _PLAIN_READERS:
        return True
    if name == "tail":
        return not any(
            arg.startswith("--f") or re.match(r"-[^-]*[fF]", arg) for arg in args
        )
    if name == "rg":
        # Each runs a program: a preprocessor, a hostname command, and the
        # decompressors -z/--search-zip starts. rg completes no prefix.
        return not any(
            arg.split("=", 1)[0] in ("--pre", "--hostname-bin", "--search-zip")
            or re.match(r"-[A-Za-z]*z", arg)
            for arg in args
        )
    if name == "sort":
        return not any(
            # --output writes a file and --compress-program runs one; sort
            # completes a prefix, and "--co" is the shortest of the second.
            arg.startswith(("--o", "--co")) or re.match(r"-[A-Za-z]*o", arg)
            for arg in args
        )
    if name == "date":
        return _date_reads(args)
    if name == "find":
        return not any(arg in _FIND_WRITES for arg in args)
    if name == "sed":
        return _sed_reads(args)
    if name == "git":
        return _git_reads(args)
    if name == "gh":
        return _gh_reads(args)
    if name == "python3":
        # The JSON pretty-printer writes a file when given two paths, so only
        # the form that reads a pipe and prints.
        return (piped and args == ["-m", "json.tool"]) or _plugin_helper_reads(
            args, cwd
        )
    return False


def read_only_command(command: object, cwd: object = None) -> bool:
    """True for a shell command that only reads: simple commands joined by |,
    &&, ||, ; or a line break, each on the short list above and at least one
    of them reading something, with no redirection other than to /dev/null,
    2>&1, or jq reading a file through "<". cwd is the directory the command
    runs in, as the frame names it. Anything else, and anything this cannot
    parse, is not recognised, and the caller counts it."""
    if not isinstance(command, str):
        return False
    tokens = _shell_words(_NULL_REDIRECT.sub(" ", command))
    # A ";" that ends the command ends the list and runs nothing after it.
    if tokens and tokens[-1] == (";", True):
        tokens.pop()
    if not tokens:
        return False
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        cwd = None
    segment: list = []
    reads = False
    piped = False
    stream = iter(tokens + [(";", True)])
    for text, operator in stream:
        if not operator:
            segment.append(text)
        elif text == "<" and segment[:1] == ["jq"]:
            # The file jq reads: one word. The closing ";" is always there.
            if next(stream)[1]:
                return False
        elif (
            text not in _SEGMENT_OPERATORS
            or not segment
            or not _segment_reads(segment, cwd, piped)
        ):
            return False
        else:
            reads = reads or segment[0] not in _CONNECTIVES
            # After a cd the directory is no longer the frame's.
            if segment[0] == "cd":
                cwd = None
            piped = text == "|"
            segment = []
    return reads


def _content_hash(submission: dict) -> str:
    canonical = json.dumps(submission, sort_keys=True, separators=(",", ":"))
    return _sha256(canonical.encode("utf-8"))


def take_snapshot(team: str, *, tasks_base_dir: str | None = None) -> Snapshot:
    """Read every task file of the team once. Every rule of one hook call
    works from this, so no file is read twice in a call."""
    from shared import task_utils

    raw: dict = {}
    tasks: dict = {}
    by_id: dict = {}
    for stem, data in task_utils.iter_team_task_files(
        team, tasks_base_dir=tasks_base_dir
    ):
        raw[stem] = data
        task = task_utils.parse_task_bytes(data)
        if task is None:
            continue
        tasks[stem] = task
        task_id = task_utils.normalize_task_id(task.get("id"))
        if task_id:
            by_id.setdefault(task_id, stem)
    return Snapshot(raw, tasks, by_id)


def pending_teachbacks(
    store_team: str,
    member_team: str,
    *,
    tasks_base_dir: str | None = None,
) -> list[PendingTeachback]:
    """Return valid submissions awaiting lead acceptance.

    A submission the lead already rejected is selected by the same predicate
    the watcher and the teammate use, so the two sides agree on that state.
    """
    snapshot = take_snapshot(store_team, tasks_base_dir=tasks_base_dir)
    return _pending_among(snapshot.tasks.values(), member_team)


def _is_lead_address(name: str) -> bool:
    """True for the lead's address (team-lead or main), bare or as name@team."""
    from shared import pact_context

    return name.strip().partition("@")[0] in pact_context.LEAD_ADDRESSES


def _pending_among(tasks, member_team: str) -> list[PendingTeachback]:
    """The teammates' valid teachback submissions awaiting the lead. A task
    the lead owns (team-lead or main, also as name@team) is left out: the
    lead's decisions on it are no teammate decisions, so it never starts a
    stall."""
    from shared import intentional_wait, task_utils, wait_target
    from shared.teachback_schema import validate_teachback_submit

    pending = []
    for task in tasks:
        owner = task.get("owner")
        if (
            task.get("status") != "in_progress"
            or not task_utils.is_teachback_subject(task.get("subject"))
            or not isinstance(owner, str)
            or not owner.strip()
            or _is_lead_address(owner)
            or intentional_wait.is_teachback_exempt(owner, member_team)
            or not wait_target.teachback_submit_present(task)
        ):
            continue
        metadata = task["metadata"]
        submission = metadata.get("teachback_submit")
        if validate_teachback_submit(submission) is not None:
            continue
        task_id = task_utils.normalize_task_id(task.get("id"))
        if not task_id:
            continue
        revision = wait_target.revision_number(metadata.get("revision_number"))
        pending.append(PendingTeachback(
            task_id, revision, _content_hash(submission), owner
        ))
    return sorted(pending)


def _entries(pending: list[PendingTeachback]) -> list[list[object]]:
    return [
        [entry.task_id, entry.revision, entry.content_sha256]
        for entry in pending
    ]


def _signature(pending: list[PendingTeachback]) -> str:
    return json.dumps(_entries(pending), separators=(",", ":"))


def _rejection_current(rejection: object, revision: int) -> bool:
    """True for a rejection record the watcher honours for this revision."""
    from shared import wait_target

    return isinstance(rejection, dict) and (
        wait_target.revision_number(rejection.get("revision_number")) >= revision
    )


def _teammate_record(task: dict) -> TaskRecord | None:
    """The task as a teammate's task, or None when the lead or nobody owns it."""
    from shared import wait_target

    owner = task.get("owner")
    if (
        not isinstance(owner, str)
        or not owner.strip()
        or _is_lead_address(owner)
    ):
        return None
    metadata = task.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    return TaskRecord(
        owner,
        wait_target.revision_number(metadata.get("revision_number")),
        task.get("status"),
        metadata,
    )


def authority_write(
    tool_name: object,
    tool_input: dict,
    snapshot: Snapshot,
    pending: list[PendingTeachback],
) -> AuthorityWrite | None:
    """The lead's completion-authority write this TaskUpdate makes to a
    teammate's task, or None. The call is judged whole: a decision is a
    decision whatever else the input carries, and a metadata change is the one
    further write whatever fields ride with it. A call that would change no
    metadata and decides nothing is an ordinary call, and so is one that
    would change what makes a pending teachback the submission it is."""
    if tool_name != "TaskUpdate":
        return None
    from shared import task_utils

    task_id = task_utils.normalize_task_id(tool_input.get("taskId"))
    status = tool_input.get("status")
    metadata = tool_input.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    gate = next((entry for entry in pending if entry.task_id == task_id), None)
    credited = metadata.get("terminated") is not True
    further = ["write", task_id]
    stem = snapshot.by_id.get(task_id)
    if stem is None:
        if not snapshot.unreadable(task_id):
            return None
        # The file is there and cannot be read: nothing shows what the write
        # would change or who owns the task, so whatever it is, it is the one
        # further write.
        owner = gate.owner if gate is not None else ""
        if status == "deleted" and gate is not None:
            # Its own key: deleting a damaged gate is the way out when no
            # other write to it can land, so an earlier write does not use
            # it up.
            return AuthorityWrite(
                task_id, owner, gate.revision, "deleted", True, ["delete", task_id], 1
            )
        decision = (
            "accepted" if status == "completed"
            else "rejected" if any(
                isinstance(metadata.get(key), dict) for key in _REJECTION_KEYS
            )
            else ""
        )
        return AuthorityWrite(
            task_id, owner, gate.revision if gate is not None else 1, decision,
            bool(decision) and credited, further, 1,
        )
    task = snapshot.tasks[stem]
    record = _teammate_record(task)
    if record is None:
        return None

    def decided(decision: str, credit: bool) -> AuthorityWrite:
        # Keyed on the file's bytes: a decision that landed changed them, so
        # only one that did not land draws the same key again.
        state = _sha256(snapshot.raw[stem])
        return AuthorityWrite(
            task_id, record.owner, record.revision, decision, credit,
            ["decide", task_id, decision, state], _MAX_ATTEMPTS,
        )

    if status == "completed" and record.status != "completed":
        return decided("accepted", credited)
    if status == "deleted" and gate is not None:
        return decided("deleted", True)
    if any(
        _rejection_current(metadata.get(key), record.revision)
        and not _rejection_current(record.metadata.get(key), record.revision)
        for key in _REJECTION_KEYS
    ):
        return decided("rejected", True)
    if gate is not None and (
        any(
            key in metadata and metadata[key] != record.metadata.get(key)
            for key in _SUBMISSION_METADATA
        )
        or any(
            key in tool_input and tool_input[key] != task.get(key)
            for key in _SUBMISSION_FIELDS
        )
    ):
        return None
    if any(value != record.metadata.get(key) for key, value in metadata.items()):
        return AuthorityWrite(task_id, record.owner, record.revision, "", False, further, 1)
    return None


def stop_target(tool_name: object, tool_input: dict) -> str:
    """Whom a TaskStop or a shutdown request is aimed at, or "" for any other
    call."""
    if tool_name == "TaskStop":
        target = tool_input.get("task_id") or tool_input.get("shell_id")
    elif tool_name == "SendMessage":
        message = tool_input.get("message")
        if not isinstance(message, dict) or message.get("type") != "shutdown_request":
            return ""
        target = tool_input.get("to")
    else:
        return ""
    return target.strip() if isinstance(target, str) else ""


def stopped_teammate(
    target: str, snapshot: Snapshot, pending: list[PendingTeachback], team: str
) -> str:
    """The name of the teammate target names, under a spelling this hook can
    attribute: the bare name, the in-process agent id built from the name, or
    the agent id the team config records. A teammate owns a task here or is a
    member the team config lists, and is not the lead. "" for any other id (a
    background-task id, for one), which cannot be tied to a teammate."""
    from shared import pact_context

    members = [
        member
        for member in pact_context.iter_team_members(team)
        if isinstance(member.get("name"), str)
        and not _is_lead_address(member["name"])
    ]
    names = {member["name"].strip() for member in members}
    names.update(entry.owner.strip() for entry in pending)
    for task in snapshot.tasks.values():
        record = _teammate_record(task)
        if record is not None:
            names.add(record.owner.strip())
    if target in names:
        return target
    for name in sorted(names):
        if re.fullmatch(re.escape(f"a{name}-") + "[0-9a-f]{16}", target):
            return name
    return next(
        (member["name"].strip() for member in members if member.get("agentId") == target),
        "",
    )


def is_halt(tool_input: dict) -> bool:
    """True for a HALT in a documented form: a text message whose summary
    starts with "HALT:", or whose text starts with HALT after an optional
    sender tag and warning sign."""
    message = tool_input.get("message")
    if not isinstance(message, str):
        return False
    summary = tool_input.get("summary")
    return (
        isinstance(summary, str) and summary.startswith("HALT:")
    ) or _HALT_TEXT.match(message) is not None


def _valid_stall(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    count = value.get("count")
    stopped = value.get("stopped")
    return (
        value.get("version") == 1
        and isinstance(value.get("team"), str)
        and bool(value["team"])
        and isinstance(value.get("signature"), str)
        and bool(value["signature"])
        and isinstance(count, int)
        and not isinstance(count, bool)
        and 0 <= count <= _END_TURN_AT
        and isinstance(stopped, bool)
        and (not stopped or count >= _MAX_NON_RESOLUTION)
    )


def _new_stall(team: str, signature: str, owners: dict | None) -> dict:
    return {
        "version": 1,
        "team": team,
        "signature": signature,
        "count": 0,
        "stopped": False,
        # Who owns each pending task, for a file that turns unreadable.
        "owners": owners or {},
    }


def _current_stall(value: object, team: str, signature: str) -> bool:
    return (
        _valid_stall(value)
        and value["team"] == team
        and value["signature"] == signature
    )


def _stall_for(current: object, team: str, signature: str, owners: dict | None) -> dict:
    """The record of this pending set. A missing or invalid record, another
    team's, or another pending set's starts a new episode. After the lead's own
    edit of a pending teachback the new episode keeps the count, once, but only
    for the pending set that edit was seen to leave, so that the edit does not
    buy further counted calls and a change anyone else makes still starts the
    count again."""
    if _current_stall(current, team, signature):
        return current
    new = _new_stall(team, signature, owners)
    if (
        _valid_stall(current)
        and current["team"] == team
        and current.get("edited") == signature
    ):
        new["count"] = current["count"]
        # The count goes on under the same prompt: a later prompt starts it again.
        if "prompt" in current:
            new["prompt"] = current["prompt"]
    return new


def prompt_resets(stall: dict, prompt: str | None) -> bool:
    """True when prompt is a new prompt for this record: the next counted
    call starts the count again, and a stop the record holds is not in force.
    A prompt that cannot be told, or a record that never saw one, keeps it."""
    return bool(prompt) and stall.get("prompt") is not None and stall["prompt"] != prompt


def advance_stall(
    current: object,
    *,
    team: str,
    signature: str,
    owners: dict | None = None,
    edit: str | None = None,
    prompt: str | None = None,
) -> tuple[dict, bool]:
    """Advance one counted call, returning the new state and whether the call
    is denied. A record at the last count stays there. edit is the signature
    of the pending set the lead's own edit of a pending teachback leaves, and
    marks it for the next call; a call that is denied did not run and leaves
    no mark, so a stop is still cleared by any change of the pending set.
    prompt is the newest prompt the user typed ("" for none in the part of
    the transcript read), or None when the transcript cannot be read: the
    first counted call after a new one starts the count again, and a prompt
    that cannot be told keeps it.
    """
    current = _stall_for(current, team, signature, owners)
    if prompt_resets(current, prompt):
        current = _new_stall(team, signature, current.get("owners"))
    new = dict(current)
    if prompt is not None:
        new["prompt"] = prompt
    new["count"] = min(_END_TURN_AT, current["count"] + 1)
    new["stopped"] = new["count"] >= _MAX_NON_RESOLUTION
    new.pop("edited", None)
    if edit is not None and not new["stopped"]:
        new["edited"] = edit
    return new, new["stopped"]


def ends_turn(stall: dict, message: str | None) -> bool:
    """True when this counted call, at the last count, also ends the turn:
    when a denial was already returned in an earlier assistant message, so
    the lead has read one. Calls of the message that made the first denial
    are denied and leave the turn running. A call whose message cannot be
    told (message None), or after a denial whose message could not be told,
    ends the turn as soon as the count reaches the last one."""
    if stall["count"] < _END_TURN_AT:
        return False
    denied_in = stall.get("denied_in")
    if message is None or not isinstance(denied_in, list):
        return True
    return any(earlier != message for earlier in denied_in)


def note_denial(stall: dict, message: str | None) -> dict:
    """The record with this denied call's assistant message noted, keeping
    the last few distinct ones; None stands for a message that could not be
    told. With no list, every denial so far is of such a message: a record
    never told a message stays as it is."""
    denied_in = stall.get("denied_in")
    if isinstance(denied_in, list):
        held = [earlier for earlier in denied_in if earlier != message]
    elif message is None:
        return stall
    else:
        held = [] if stall["count"] == _MAX_NON_RESOLUTION else [None]
    return dict(stall, denied_in=(held + [message])[-_MAX_DENIAL_MESSAGES:])


def _fail_open(stage: str, error: object) -> None:
    """Allow the call and say so where the user can see it."""
    detail = " ".join(str(error).split())[:300]
    text = f"acceptance_stall_gate: {stage}: {detail}"
    print(text, file=sys.stderr)
    print(json.dumps({
        "suppressOutput": True,
        "systemMessage": (
            f"PACT {text} (this call ran without the acceptance-stall check)"
        ),
    }))


def _agent_key(frame: dict) -> str:
    agent_type = frame.get("agent_type")
    return agent_type if isinstance(agent_type, str) else ""


def _update_state(frame: dict, apply):
    from shared import state_file
    from shared.paths import get_claude_config_dir

    agent_key = _agent_key(frame)
    root = get_claude_config_dir()
    path = root / "pact-filler-state" / f"{frame['session_id']}.json"

    def locked_apply(text: str):
        # A file or section that is not an object holds nothing to keep: it
        # reads as empty and the next write replaces it. Text nested too deep
        # to parse is the same case as text that is not JSON.
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        section = data.get(agent_key)
        if not isinstance(section, dict):
            section = {}
        return apply(data, section, agent_key)

    return state_file.locked_update(path, locked_apply, root, timeout=2.0)


def _with_section_key(data: dict, section: dict, agent_key: str, key: str, value):
    new_data = dict(data)
    new_section = dict(section)
    new_section[key] = value
    new_data[agent_key] = new_section
    return json.dumps(new_data)


def _draw(
    frame: dict,
    team: str,
    pending: list[PendingTeachback],
    key: list,
    limit: int = 1,
    group_limit: int = 0,
    capped: bool = True,
    decision: bool = False,
) -> bool:
    """Take a key from the ledger of this pending set, at most limit times.
    False when the key is used up, the ledger is full (for a capped key), or
    group_limit keys with the same first item were already taken: the call is
    then counted like any other. A full ledger still takes HALT and blocker
    bookkeeping keys, up to their own bound. Another pending set starts an
    empty ledger. The pending set is recorded with the first key, so a pending
    file that turns unreadable afterwards is still the same set and keeps this
    ledger. A decision drops the mark of the lead's own edit: the count is
    not kept across a decision."""
    signature = _signature(pending)

    def apply(data: dict, section: dict, agent_key: str):
        ledger = section.get(_LEDGER_FIELD)
        keys = ledger.get("keys") if isinstance(ledger, dict) else None
        if not isinstance(keys, list) or ledger.get("signature") != signature:
            keys = []
        slot = next(
            (key + [turn] for turn in range(limit) if key + [turn] not in keys),
            None,
        )
        group = sum(1 for held in keys if isinstance(held, list) and held[:1] == key[:1])
        signals = sum(
            1 for held in keys
            if isinstance(held, list) and str(held[:1] and held[0]).startswith("signal-")
        )
        full = capped and len(keys) >= _MAX_LEDGER_KEYS and not (
            str(key[0]).startswith("signal-") and signals < _SIGNAL_KEYS_PAST_FULL
        )
        if slot is None or full or (group_limit and group >= group_limit):
            return json.dumps(data), False, False
        new_section = dict(section)
        new_section[_LEDGER_FIELD] = {"signature": signature, "keys": keys + [slot]}
        current = section.get("acceptance_stall")
        if decision and isinstance(current, dict) and "edited" in current:
            current = {name: value for name, value in current.items() if name != "edited"}
        new_section["acceptance_stall"] = _stall_for(
            current,
            team,
            signature,
            {entry.task_id: entry.owner for entry in pending},
        )
        return json.dumps(dict(data, **{agent_key: new_section})), True, True

    return _update_state(frame, apply)


def _credits(section: dict) -> dict:
    """The usable wake credits. One that is malformed or has expired is left
    out, and so is dropped by the next write."""
    value = section.get(_WAKE_FIELD)
    if not isinstance(value, dict):
        return {}
    return {
        task_id: credit for task_id, credit in value.items() if _credit_shape(credit)
    }


def _record_decision(frame: dict, team: str, entry: AuthorityWrite) -> None:
    # One credit per decided task, granted when the decision's frame is seen,
    # so the paired wake is not counted whether or not the task store shows
    # the decision yet. A wake whose frame arrives before its decision's
    # frame has no credit and is counted. The same decision made again keeps
    # the credit it has, with the sends already drawn from it: a decision
    # that does not land buys no further wakes.
    credit = {
        "team": team,
        "owner": entry.owner,
        "revision": entry.revision,
        "decision": entry.decision,
        "at": int(time.time()),
    }

    def apply(data: dict, section: dict, agent_key: str):
        credits = _credits(section)
        held = credits.get(entry.task_id)
        if held is not None and all(
            held[field] == credit[field]
            for field in ("team", "owner", "revision", "decision")
        ):
            return json.dumps(data), False, None
        credits.pop(entry.task_id, None)
        credits[entry.task_id] = credit
        while len(credits) > _MAX_WAKE_CREDITS:
            del credits[next(iter(credits))]
        return (
            _with_section_key(data, section, agent_key, _WAKE_FIELD, credits),
            True,
            None,
        )

    _update_state(frame, apply)


def _sends(credit: dict) -> int:
    return credit.get("sends", 0)


def _credit_shape(credit: object) -> bool:
    """A usable credit. Its owner is "" when the decided task's file could
    not be read at the decision. at is when the decision was seen; a credit
    older than the limit is not usable."""
    if not isinstance(credit, dict) or credit.get("decision") not in _DECISIONS:
        return False
    if not isinstance(credit.get("team"), str) or not credit["team"]:
        return False
    if not isinstance(credit.get("owner"), str):
        return False
    for field, low, high in (
        ("revision", 1, None),
        ("sends", 0, _MAX_ATTEMPTS),
        ("at", 0, None),
    ):
        value = credit.get(field, 0 if field == "sends" else None)
        if isinstance(value, bool) or not isinstance(value, int) or value < low:
            return False
        if high is not None and value > high:
            return False
    if not 0 <= time.time() - credit["at"] <= _CREDIT_TTL_SECONDS:
        return False
    message_hash = credit.get("message_sha256")
    return message_hash is None or (
        isinstance(message_hash, str) and bool(_SHA256.fullmatch(message_hash))
    )


def _decision_uncontradicted(snapshot: Snapshot, task_id: str, credit: dict) -> bool:
    """False when the store shows the credited decision cannot stand: the task
    has another owner, or an accepted or rejected task has no file. A task
    still in its undecided state passes, because the wake's frame may be seen
    before the decision is written, and so does one whose file cannot be read
    right now: a read that fails shows nothing."""
    if credit["decision"] == "deleted":
        return True
    stem = snapshot.by_id.get(task_id)
    if stem is None:
        return snapshot.unreadable(task_id)
    return not credit["owner"] or snapshot.tasks[stem].get("owner") == credit["owner"]


def _member_name(name: str, teams: tuple[str, ...]) -> str:
    """name as a bare member name: "name@team" for one of this lead's own
    team names is the same member."""
    name = name.strip()
    for team in teams:
        if team and name.endswith("@" + team):
            return name[: -len(team) - 1]
    return name


def _sent_to(
    credit: object, team: str, recipient: str, teams: tuple[str, ...] = ()
) -> bool:
    """True for a credit of this recipient whose wake was already sent."""
    return (
        _credit_shape(credit)
        and credit["team"] == team
        and _member_name(credit["owner"], teams) == recipient
        and credit.get("message_sha256") is not None
    )


def _wake_owner(
    task_id: str,
    credit: object,
    team: str,
    recipient: str,
    message: str,
    digest: str,
    snapshot: Snapshot,
    teams: tuple[str, ...] = (),
) -> str | None:
    """Whom this message wakes for this credited task, or None when it is not
    its wake. It is when it goes to the task's owner, names the task
    ("Task #<id>"; the hash or the space may be left out, not both), the
    credit's wake is unsent or was this text, and sends are left. A task
    decided while its file could not be read has no recorded owner: its owner
    is whoever the store names now, and while nobody can be named no message
    is its wake. The owner and the recipient are compared as bare member
    names (_member_name); the owner is returned as the store names it.
    credit is a usable one, as _credits returns them."""
    if (
        credit["team"] != team
        or credit.get("message_sha256") not in (None, digest)
        or _sends(credit) >= _MAX_ATTEMPTS
    ):
        return None
    owner = credit["owner"].strip()
    if not owner:
        # Decided while its file could not be read: the owner is whoever the
        # store names now.
        stem = snapshot.by_id.get(task_id)
        record = _teammate_record(snapshot.tasks[stem]) if stem is not None else None
        owner = record.owner.strip() if record is not None else ""
    if not owner or _member_name(owner, teams) != recipient:
        return None
    # A separator is required: "task101" or "task101.json" is not a wake.
    reference = rf"\btask(?:\s*#|\s+){re.escape(task_id)}\b"
    if re.search(reference, message, re.IGNORECASE) is None:
        return None
    return owner if _decision_uncontradicted(snapshot, task_id, credit) else None


def _settle_wakes(
    team: str, tool_input: dict, credits: dict, snapshot: Snapshot,
    teams: tuple[str, ...] = (),
) -> dict | None:
    """The credits after this message, when it is a wake, else None. One
    message settles every credited task of its recipient that it names: each
    draws one send and records the message, so only the same message again is
    credited, and a retry after a send failure stays free while sends are
    left. It is a different message from any wake that recipient was sent
    before, so those credits are retired."""
    recipient = tool_input.get("to")
    message = tool_input.get("message")
    if not isinstance(recipient, str) or not isinstance(message, str):
        return None
    recipient = recipient.strip()
    digest = _sha256(message.encode("utf-8"))
    woken = {}
    for task_id, credit in credits.items():
        owner = _wake_owner(
            task_id, credit, team, recipient, message, digest, snapshot, teams
        )
        if owner is not None:
            woken[task_id] = owner
    if not woken:
        return None
    settled = {}
    for task_id, credit in credits.items():
        if task_id in woken:
            settled[task_id] = dict(
                credit,
                sends=_sends(credit) + 1,
                owner=woken[task_id],
                message_sha256=digest,
            )
        elif not _sent_to(credit, team, recipient, teams):
            settled[task_id] = credit
    return settled


def _without_answered_credits(
    credits: dict, team: str, tool_input: dict, teams: tuple[str, ...] = ()
) -> dict:
    """The credits left after a message that is not a credited wake: those of
    its recipient whose wake was already sent are retired, so that wake's text
    stops being free once the lead has moved on to another message. A credit
    whose wake was never sent is kept."""
    recipient = tool_input.get("to")
    if not isinstance(recipient, str):
        return credits
    return {
        task_id: credit
        for task_id, credit in credits.items()
        if not _sent_to(credit, team, recipient.strip(), teams)
    }


def _recipient_name(tool_input: dict, teams: tuple[str, ...]) -> dict:
    """The message with its recipient as a bare member name: "name@team" for
    one of this lead's own team names is the same member."""
    recipient = tool_input.get("to")
    if not isinstance(recipient, str):
        return tool_input
    name = _member_name(recipient, teams)
    return dict(tool_input, to=name) if name != recipient.strip() else tool_input


def _unsent_wakes(
    credits: dict, team: str, tool_input: dict, snapshot: Snapshot,
    teams: tuple[str, ...] = (),
) -> list[str]:
    """The decided tasks of this message's recipient whose wake is unsent and
    whose owner has not yet drawn the near-miss notice: one notice per
    decision, so it does not follow every later message to that owner."""
    recipient = tool_input.get("to")
    if not isinstance(recipient, str):
        return []
    return [
        task_id
        for task_id, credit in credits.items()
        if _credit_shape(credit)
        and credit["team"] == team
        and _member_name(credit["owner"], teams) == recipient.strip()
        and credit.get("message_sha256") is None
        and not credit.get("noticed")
        and _decision_uncontradicted(snapshot, task_id, credit)
    ]


def near_miss_notice(recipient: object, task_ids: list[str]) -> str:
    """What to tell the lead about a counted message to an owner whose wake is
    still unsent: the form a wake has to take."""
    owner = " ".join(str(recipient).split())[:60]
    named = ", ".join(f"Task #{task_id[:40]}" for task_id in task_ids[:3])
    return (
        f"PACT acceptance-stall: this message to {owner} is not the paired "
        f"wake for {named} and was counted as a non-resolution call. A wake "
        "is a SendMessage whose recipient is the task owner's name and whose "
        'message is plain text naming the task as "Task #<id>"; in that form '
        "it is not counted."
    )


# The kept-gate read is outside the state lock, so it is bounded on its own.
_STATE_READ_MAX_BYTES = 1 << 20


def _with_kept(
    frame: dict, team: str, pending: list[PendingTeachback], snapshot: Snapshot
) -> list[PendingTeachback]:
    """The pending set, with each gate the stall record names whose file
    cannot be read now kept as recorded. Only a change of target, revision or
    content starts a new episode; a read that fails is none of those. A state
    file past the bound, behind a symlink or outside the config root keeps
    nothing."""
    from shared import state_file
    from shared.paths import get_claude_config_dir

    try:
        root = get_claude_config_dir()
        path = root / "pact-filler-state" / f"{frame['session_id']}.json"
        text = state_file.read_text(path, root, max_bytes=_STATE_READ_MAX_BYTES)
        stall = json.loads(text)[_agent_key(frame)][
            "acceptance_stall"
        ]
        if not _valid_stall(stall) or stall["team"] != team:
            return pending
        recorded = json.loads(stall["signature"])
        owners = stall.get("owners")
        owners = owners if isinstance(owners, dict) else {}
        known = {entry.task_id for entry in pending}
        kept = [
            PendingTeachback(task_id, revision, content, str(owners.get(task_id, "")))
            for task_id, revision, content in recorded
            if task_id not in known and snapshot.unreadable(task_id)
        ]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return pending
    return sorted(pending + kept)


# What a TaskUpdate sets on a task, as the store applies it. Edges change no
# pending set.
_EDIT_FIELDS = ("owner", "subject", "status", "description", "activeForm")
_EDIT_IGNORED = frozenset({"taskId", "addBlocks", "addBlockedBy"})


def edited_signature(
    tool_input: dict,
    snapshot: Snapshot,
    pending: list[PendingTeachback],
    member_team: str,
) -> str | None:
    """The signature of the pending set the lead's TaskUpdate of a pending
    teachback leaves once it lands, or None when it cannot be told: a field
    this hook does not model, metadata that is not an object, or a task file
    that cannot be read. None keeps no count."""
    from shared import task_utils

    task_id = task_utils.normalize_task_id(tool_input.get("taskId"))
    stem = snapshot.by_id.get(task_id)
    metadata = tool_input.get("metadata", {})
    if (
        stem is None
        or not set(tool_input) <= _EDIT_IGNORED.union(_EDIT_FIELDS, {"metadata"})
        or not isinstance(metadata, dict)
    ):
        return None
    try:
        task = json.loads(json.dumps(snapshot.tasks[stem]))
    except (ValueError, RecursionError):
        return None
    for field in _EDIT_FIELDS:
        if field in tool_input:
            task[field] = tool_input[field]
    held = task.get("metadata")
    held = dict(held) if isinstance(held, dict) else {}
    for key, value in metadata.items():
        if value is None:
            held.pop(key, None)
        else:
            held[key] = value
    task["metadata"] = held
    after = [] if task.get("status") == "deleted" else _pending_among([task], member_team)
    return _signature(sorted(
        [entry for entry in pending if entry.task_id != task_id] + after
    ))


def _transcript_tail(frame: dict) -> bytes | None:
    """The last _TRANSCRIPT_TAIL_BYTES of the transcript, or None when the
    frame names no absolute transcript path or the file cannot be read as a
    regular file."""
    path = frame.get("transcript_path")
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
            transcript.seek(max(0, transcript.tell() - _TRANSCRIPT_TAIL_BYTES))
            return transcript.read(_TRANSCRIPT_TAIL_BYTES)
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


_OTHER_SESSION_PREFIX = "Another Claude session sent a message"


def user_prompt(frame: dict) -> str | None:
    """The uuid of the newest prompt the user typed, read from the end of the
    transcript; "" when the end that was read holds none, and None when the
    transcript cannot be read. Only a user line whose origin is human counts,
    or a prompt queued while the turn ran (an attachment line whose
    queued_command, in prompt mode, has a human origin): teammate messages,
    task notifications, hook context, tool results and compaction summaries
    carry no such origin, and a line that cannot be read is skipped. When no
    line of the end read carries an origin at all, a user line of plain text
    counts (see _origin_less_prompt). The end
    read only moves forward, so a prompt first seen after a read that held
    none was typed after that read."""
    return _prompt_in(_transcript_tail(frame))


def _prompt_in(tail: bytes | None) -> str | None:
    """user_prompt, read from a transcript tail already read."""
    if tail is None:
        return None
    for entry in _entries_carrying(tail, b'"human"'):
        origin = entry.get("origin")
        queued = entry.get("attachment")
        if entry.get("type") == "attachment" and isinstance(queued, dict):
            # A prompt typed while the turn runs: queued, with its origin
            # inside the attachment.
            origin = queued.get("origin") if (
                queued.get("type") == "queued_command" and queued.get("commandMode") == "prompt"
            ) else None
        elif entry.get("type") != "user":
            continue
        if (
            isinstance(origin, dict)
            and origin.get("kind") == "human"
            and not entry.get("isMeta")
            and not entry.get("isSidechain")
            and isinstance(entry.get("uuid"), str)
            and entry["uuid"]
        ):
            return entry["uuid"]
    if b'"origin"' not in tail:
        # A transcript that records no origin on any line: a user line with
        # text of its own counts, unless its shape is that of injected text.
        for entry in _entries_carrying(tail, b'"user"'):
            if _origin_less_prompt(entry):
                return entry["uuid"]
    return ""


def _origin_less_prompt(entry: dict) -> bool:
    """A user line that carries no origin and reads as text the user typed:
    not hook context, a sidechain, a compaction summary or a tool result, and
    not text that opens with a tag or names another session."""
    body = entry.get("message")
    content = body.get("content") if isinstance(body, dict) else None
    return (
        entry.get("type") == "user"
        and not entry.get("isMeta")
        and not entry.get("isSidechain")
        and not entry.get("isCompactSummary")
        and "toolUseResult" not in entry
        and isinstance(content, str)
        and not content.lstrip().startswith(("<", _OTHER_SESSION_PREFIX))
        and isinstance(entry.get("uuid"), str)
        and bool(entry["uuid"])
    )


def assistant_message(frame: dict) -> str | None:
    """The id of the assistant message that made this call, read from the
    end of the transcript, or None when it cannot be told: a call made inside
    a wrapper (its id is not the model's), no readable transcript, or a call
    not found near its end."""
    return _message_in(frame, _transcript_tail(frame))


def _message_in(frame: dict, tail: bytes | None) -> str | None:
    """assistant_message, read from a transcript tail already read."""
    tool_use_id = frame.get("tool_use_id")
    if not isinstance(tool_use_id, str) or not _TOP_LEVEL_TOOL_USE_ID.fullmatch(tool_use_id):
        return None
    if tail is None:
        return None
    for entry in _entries_carrying(tail, f'"{tool_use_id}"'.encode()):
        body = entry.get("message")
        if (
            entry.get("type") == "assistant"
            and isinstance(body, dict)
            and isinstance(body.get("id"), str)
            and body["id"]
            and isinstance(body.get("content"), list)
            and any(
                isinstance(block, dict)
                and block.get("type") == "tool_use"
                and block.get("id") == tool_use_id
                for block in body["content"]
            )
        ):
            return body["id"]


def _advance_persisted(
    frame: dict,
    team: str,
    pending: list[PendingTeachback],
    snapshot: Snapshot,
    wake_input: dict | None = None,
    edit: str | None = None,
    message: str | None = None,
    prompt: str | None = None,
    teams: tuple[str, ...] = (),
) -> tuple[str, list[str]]:
    """Count this call unless it is a credited wake. Returns "" for a call
    that runs, "deny" for one that is denied and "end" for one that also ends
    the turn, and for a counted message the recipient's decided tasks whose
    wake is still unsent. message is the id of the assistant message that
    made this call, or None, and prompt the newest prompt the user typed
    (user_prompt). Both are read from the transcript by the caller before the
    state lock is taken: the lock is shared with wait_filler_gate, which
    gives up after 2 seconds. teams are this lead's team names, which a
    member name may carry as "@team"; the store team is always one."""
    signature = _signature(pending)
    teams = (team, *teams)

    def apply(data: dict, section: dict, agent_key: str):
        unsent: list[str] = []
        if wake_input is not None:
            credits = _credits(section)
            settled = _settle_wakes(team, wake_input, credits, snapshot, teams)
            if settled is not None:
                return (
                    _with_section_key(
                        data, section, agent_key, _WAKE_FIELD, settled
                    ),
                    True,
                    ("", unsent),
                )
            kept = _without_answered_credits(credits, team, wake_input, teams)
            if not pending:
                if kept == credits:
                    return json.dumps(data), False, ("", unsent)
                return (
                    _with_section_key(data, section, agent_key, _WAKE_FIELD, kept),
                    True,
                    ("", unsent),
                )
            unsent = _unsent_wakes(credits, team, wake_input, snapshot, teams)

        current = section.get("acceptance_stall")
        new, denied = advance_stall(
            current,
            team=team,
            signature=signature,
            owners={entry.task_id: entry.owner for entry in pending},
            edit=edit,
            prompt=prompt,
        )
        terminal = ""
        if denied:
            made_in = message
            terminal = "end" if ends_turn(new, made_in) else "deny"
            new = note_denial(new, made_in)
        new_section = dict(section, acceptance_stall=new)
        if wake_input is not None:
            # A denied message was never sent, so it retires nothing.
            left = credits if terminal else kept
            left = {
                task_id: dict(credit, noticed=True) if task_id in unsent else credit
                for task_id, credit in left.items()
            }
            if left != section.get(_WAKE_FIELD, {}):
                new_section[_WAKE_FIELD] = left
        if new_section == section:
            return json.dumps(data), False, (terminal, unsent)
        return (
            json.dumps(dict(data, **{agent_key: new_section})),
            True,
            (terminal, unsent),
        )

    return _update_state(frame, apply)


def _wrapper_call(
    frame: dict, team: str, pending: list[PendingTeachback], prompt: str | None = None
) -> tuple[str, bool]:
    """What a wrapper call is told, and whether it was told so before: "stopped"
    while the stop is in force, "undecided" from the third wrapper call under
    one pending set, else "". The full notice of each kind is given once per
    pending set; the tally records which kind was given. It feeds only this
    notice, never the stop. prompt is the newest prompt the user typed, read
    before the state lock is taken, as for a counted call; it matters only for
    a stop that records a prompt, and after a new one the stop is not in
    force, as the next counted call starts the count again."""
    signature = _signature(pending)

    def apply(data: dict, section: dict, agent_key: str):
        seen = section.get(_WRAPPER_FIELD)
        if not isinstance(seen, dict) or seen.get("signature") != signature:
            seen = {}
        count = seen.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            count = 0
        stall = section.get("acceptance_stall")
        if (
            _current_stall(stall, team, signature)
            and stall["stopped"]
            and not (stall.get("prompt") is not None and prompt_resets(stall, prompt))
        ):
            kind = "stopped"
        elif count >= _SILENT_WRAPPER_CALLS:
            kind = "undecided"
        else:
            kind = ""
        if kind and seen.get("told") == kind:
            return json.dumps(data), False, (kind, True)
        new = {"signature": signature, "count": count if kind else count + 1}
        if kind:
            new["told"] = kind
        return (
            _with_section_key(data, section, agent_key, _WRAPPER_FIELD, new),
            True,
            (kind, False),
        )

    return _update_state(frame, apply)


def _pending_account(pending: list[PendingTeachback]) -> str:
    """The pending gates and the calls that decide them, as every notice of
    this hook names them."""
    named = ", ".join(
        f"Task #{entry.task_id[:40]} ({' '.join(entry.owner.split())[:60] or 'owner not recorded'})"
        for entry in pending[:_MAX_NAMED_PENDING]
    )
    more = len(pending) - _MAX_NAMED_PENDING
    if more > 0:
        named += f", and {more} more"
    return (
        f"Pending: {named}. "
        "Accept or reject each pending teachback and send its paired wake, "
        "or delete the task."
    )


def _stop_account(pending: list[PendingTeachback]) -> str:
    """What happened and what clears the stop, as each stop notice says it."""
    return (
        f"{_MAX_NON_RESOLUTION - 1} non-resolution calls were "
        "already allowed while these valid teachbacks await acceptance, and "
        "every further one is denied until the pending set changes or the "
        "user types a new prompt. "
        + _pending_account(pending)
        + " Only calls to these tools are counted: "
        + ", ".join(_COUNTED_TOOL_NAMES[:-1])
        + f" and {_COUNTED_TOOL_NAMES[-1]}. A call to any other tool is never "
        "counted or denied, and neither is a foreground shell command made "
        "only of read-only commands. One metadata write per teammate task "
        "that leaves a pending teachback's submission, revision, owner, "
        "subject and status as they are, one shutdown request or TaskStop "
        "per teammate, and one HALT message per teammate are allowed and do "
        "not clear this stop; so are a HALT or blocker signal task, the "
        "blocking edges to it and closing it. "
        + _ORDERING
    )


def terminal_reason(pending: list[PendingTeachback], ended: bool = True, tool_name: str = "") -> str:
    """The stop text, naming the denied call's tool and the gates the lead has
    to decide. A denial that leaves the turn running says so first."""
    call = f"this {' '.join(str(tool_name).split())[:60]} call" if tool_name else "this call"
    if ended:
        head = f"{call} was denied and did not run, and this turn is ended. "
    else:
        head = (
            f"{call} was denied and did not run. The turn goes on so that "
            f"you can decide now; counted call {_END_TURN_AT} and every one "
            "after it also end the turn when made after a message that was "
            "denied. "
        )
    return "PACT acceptance-stall: " + head + _stop_account(pending)


def wrapper_notice(pending: list[PendingTeachback], stopped: bool) -> str:
    """What a wrapper call is told: the stop's own account while the stop is
    in force, else that nothing was decided over the last wrapper calls."""
    head = "PACT acceptance-stall: this wrapper call is allowed and not counted"
    if stopped:
        return f"{head}, and the stop is in force. " + _stop_account(pending)
    return (
        f"{head}. Valid teachbacks await acceptance and the pending set did "
        f"not change over the last {_SILENT_WRAPPER_CALLS} wrapper calls. "
        + _pending_account(pending)
        + " "
        + _ORDERING
    )


def wrapper_reminder(pending: list[PendingTeachback], stopped: bool) -> str:
    """What a wrapper call is told after the full notice of the same kind was
    given under the same pending set: one line naming the pending tasks."""
    named = ", ".join(f"Task #{entry.task_id[:40]}" for entry in pending[:_MAX_NAMED_PENDING])
    more = len(pending) - _MAX_NAMED_PENDING
    if more > 0:
        named += f", and {more} more"
    return (
        "PACT acceptance-stall: this wrapper call is allowed and not counted"
        + (", and the stop is in force" if stopped else "")
        + f". Still pending: {named}. The full notice was given on an earlier "
        "wrapper call"
        + (
            "; the stop holds until the pending set changes or the user types "
            "a new prompt."
            if stopped
            else " and shows again when the pending set changes or the stop "
            "takes effect."
        )
    )


def _allow_with_context(text: str) -> None:
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": text,
        },
    }))


def _deny(pending: list[PendingTeachback], ended: bool, notice: str = "", tool_name: str = "") -> None:
    reason = terminal_reason(pending, ended, tool_name) + (f" {notice}" if notice else "")
    output: dict = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        },
    }
    if ended:
        output = {"continue": False, "stopReason": reason, **output}
    print(json.dumps(output))


_DECISION_VERBS = {"accepted": "accept", "rejected": "reject", "deleted": "delete"}


def spent_notice(write: AuthorityWrite) -> str:
    """What to tell the lead about a decision that is counted because its free
    attempts are used up: that it is not landing, and what is still free."""
    task = f"Task #{write.task_id[:40]}"
    head = (
        f"PACT acceptance-stall: this {_DECISION_VERBS[write.decision]} of "
        f"{task} was counted as a non-resolution call. "
    )
    if write.key[0] == "decide":
        others = " or a ".join(
            other for decision, other in _DECISION_VERBS.items()
            if decision != write.decision
        )
        return (
            f"{head}It was already sent {write.limit} times and the task's "
            "file has not changed since, so it is not landing; sending it "
            f"again changes nothing. Still free for {task}: a {others} (a "
            "delete only of a pending teachback), and one metadata write that "
            "leaves its submission, revision, owner, subject and status as "
            "they are."
        )
    head += (
        f"The file of {task} cannot be read, so nothing shows what a write to "
        "it would change. "
    )
    if write.key[0] == "delete":
        return head + "Its one free delete was already used, and no further write to it is free."
    return (
        head + "One write to it was free and was already used; a delete of a "
        "pending teachback is still free once."
    )


def signal_bookkeeping(tool_name: object, tool_input: dict, snapshot: Snapshot) -> list | None:
    """The ledger key of a HALT or blocker bookkeeping call, or None for any
    other call: a TaskCreate of a signal task, a TaskUpdate that completes
    one, or a TaskUpdate that carries nothing but blockedBy or blocks edges
    to or from one."""
    from shared import task_utils

    def is_signal_task(metadata: object) -> bool:
        return isinstance(metadata, dict) and metadata.get("type") in _SIGNAL_TASK_TYPES

    if tool_name == "TaskCreate":
        if not is_signal_task(tool_input.get("metadata")):
            return None
        canonical = json.dumps(tool_input, sort_keys=True, separators=(",", ":"))
        return ["signal-create", _sha256(canonical.encode("utf-8"))]
    if tool_name != "TaskUpdate":
        return None

    def signal(task_id: object) -> bool:
        stem = snapshot.by_id.get(task_utils.normalize_task_id(task_id))
        return stem is not None and is_signal_task(snapshot.tasks[stem].get("metadata"))

    target = tool_input.get("taskId")
    if tool_input.get("status") == "completed" and signal(target):
        return ["signal-close", task_utils.normalize_task_id(target)]
    keys = [key for key in ("addBlockedBy", "addBlocks") if key in tool_input]
    edges = [tool_input[key] for key in keys]
    if (
        not edges
        or set(tool_input) != {"taskId", *keys}
        or not all(isinstance(ids, list) and ids for ids in edges)
    ):
        return None
    others = [task_id for ids in edges for task_id in ids]
    if not signal(target) and not all(signal(task_id) for task_id in others):
        return None
    return [
        "signal-edge",
        task_utils.normalize_task_id(target),
        *sorted(task_utils.normalize_task_id(task_id) for task_id in others),
    ]


def _free(frame: dict, team: str, pending, snapshot, tool_name, tool_input) -> bool:
    """True when one of the per-tool rules makes this call free. A rule draws
    its key only while something is pending: with nothing pending nothing is
    counted, so there is nothing to bound."""

    def once(key: list, limit: int = 1, group_limit: int = 0, capped: bool = True) -> bool:
        return not pending or _draw(
            frame, team, pending, key, limit, group_limit, capped
        )

    write = authority_write(tool_name, tool_input, snapshot, pending)
    # A full ledger never makes a decision a counted call: the decision is
    # what changes the pending set.
    if write is not None and (
        not pending
        or _draw(
            frame, team, pending, write.key, write.limit,
            capped=not write.decision, decision=bool(write.decision),
        )
    ):
        if write.credited:
            _record_decision(frame, team, write)
        return True
    # The key is the teammate, not the spelling: one free stop each.
    target = stop_target(tool_name, tool_input)
    teammate = stopped_teammate(target, snapshot, pending, team) if target else ""
    if teammate and once(["stop", teammate]):
        return True
    if not pending:
        return tool_name != "SendMessage"
    signal = signal_bookkeeping(tool_name, tool_input, snapshot)
    if signal is not None:
        return once(signal, group_limit=_MAX_SIGNAL_TASKS if signal[0] == "signal-create" else 0)
    recipient = tool_input.get("to")
    if (
        tool_name != "SendMessage"
        or not isinstance(recipient, str)
        or not is_halt(tool_input)
    ):
        return False
    name = recipient.strip()
    teammate = stopped_teammate(name, snapshot, pending, team)
    if teammate:
        return once(["halt", teammate])
    # A HALT must reach whoever it is for, also a recipient this hook cannot
    # name as a teammate (a broadcast, a member not yet listed): free once
    # each, up to a fixed number per pending set. The lead is no recipient.
    return (
        bool(name)
        and not _is_lead_address(name)
        and once(["halt-other", name], group_limit=_MAX_OTHER_HALTS)
    )


def main() -> int:
    try:
        try:
            frame = json.load(sys.stdin)
        except Exception:  # noqa: BLE001 — no frame, so nobody to tell
            print(_ALLOW_OUTPUT)
            return 0
        if not isinstance(frame, dict) or frame.get("hook_event_name") != "PreToolUse":
            print(_ALLOW_OUTPUT)
            return 0
        tool_name = frame.get("tool_name")
        named = isinstance(tool_name, str)
        wrapper = named and tool_name in _WRAPPER_TOOLS
        if not wrapper and not (named and tool_name in _COUNTED_TOOLS):
            print(_ALLOW_OUTPUT)
            return 0
        tool_input = frame.get("tool_input")
        if (
            tool_name == "Bash"
            and isinstance(tool_input, dict)
            and not tool_input.get("run_in_background")
            and read_only_command(tool_input.get("command"), frame.get("cwd"))
        ):
            print(_ALLOW_OUTPUT)
            return 0
        agent_type = frame.get("agent_type")
        lead_typed = isinstance(agent_type, str) and agent_type in _LEAD_AGENT_TYPES
        # Teammate and subagent frames name a non-lead agent_type. Role is
        # decided on agent_type alone: some teammate frames carry no other
        # identity field.
        if agent_type and not lead_typed:
            print(_ALLOW_OUTPUT)
            return 0
        if not agent_type and not may_resolve_a_team(frame):
            print(_ALLOW_OUTPUT)
            return 0
        # The state file is named by the session id, so a frame without a
        # usable one can be neither counted nor credited.
        session_id = frame.get("session_id")
        if not isinstance(session_id, str) or not _SAFE_SESSION_ID.fullmatch(session_id):
            print(_ALLOW_OUTPUT)
            return 0
        if not wrapper and not isinstance(tool_input, dict):
            print(_ALLOW_OUTPUT)
            return 0

        from shared import pact_context, wait_target

        # With no team the snapshot below is empty and every call is allowed
        # without a state write, so no separate exit is needed.
        identity = wait_target.wait_identity(frame)
        if not pact_context.is_lead(frame) and not pact_context.is_lead_session_frame(
            frame, identity.member_team
        ):
            print(_ALLOW_OUTPUT)
            return 0
        team = identity.store_team
        snapshot = take_snapshot(team)
        pending = _with_kept(
            frame,
            team,
            _pending_among(snapshot.tasks.values(), identity.member_team),
            snapshot,
        )
        if wrapper:
            told, repeat = (
                _wrapper_call(frame, team, pending, prompt=user_prompt(frame))
                if pending
                else ("", False)
            )
            if repeat:
                _allow_with_context(wrapper_reminder(pending, told == "stopped"))
            elif told:
                _allow_with_context(wrapper_notice(pending, told == "stopped"))
            else:
                print(_ALLOW_OUTPUT)
            return 0
        if tool_name == "SendMessage":
            tool_input = _recipient_name(tool_input, (team, identity.member_team))
        if _free(frame, team, pending, snapshot, tool_name, tool_input):
            print(_ALLOW_OUTPUT)
            return 0
        wake_input = tool_input if tool_name == "SendMessage" else None
        write = authority_write(tool_name, tool_input, snapshot, pending)
        # The lead's own edit of a pending teachback: a counted TaskUpdate to
        # it that is no completion-authority write. A Bash, Write or Edit call
        # that changes the task's file is counted and not marked, so it can
        # start a new count: writing a task file by hand is no call the lead
        # is told to make, and reading shell text for such writes would stop
        # honest commands. An edit that takes the last pending teachback out
        # of the pending set (owner removed, status set to pending) runs, and
        # with nothing pending nothing is counted: reassigning or withdrawing
        # a task is the lead's to do.
        from shared import task_utils

        edit = None
        if (
            tool_name == "TaskUpdate"
            and write is None
            and task_utils.normalize_task_id(tool_input.get("taskId"))
            in {entry.task_id for entry in pending}
        ):
            edit = edited_signature(tool_input, snapshot, pending, identity.member_team)
        # Read once, before the state lock is taken; with nothing pending only
        # a wake's credits are settled, which reads neither value.
        tail = _transcript_tail(frame) if pending else None
        terminal, unsent = _advance_persisted(
            frame, team, pending, snapshot, wake_input=wake_input, edit=edit,
            teams=(identity.member_team,),
            message=_message_in(frame, tail),
            prompt=_prompt_in(tail),
        )
        notice = near_miss_notice(wake_input.get("to"), unsent) if unsent else ""
        if write is not None and write.decision:
            # A decision reaches here only with its free attempts used up.
            notice = spent_notice(write)
        if terminal:
            _deny(pending, terminal == "end", notice, tool_name)
        elif notice:
            _allow_with_context(notice)
        else:
            print(_ALLOW_OUTPUT)
        return 0
    except Exception as error:  # noqa: BLE001 — a gate on every session must fail open
        _fail_open("containment", error)
        return 0

