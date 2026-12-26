#!/usr/bin/env python3
"""
Location: pact-plugin/hooks/wait_filler_gate.py
Summary: PreToolUse hook (matcher: Bash) that denies filler commands — bare
    `true`/`sleep <N>` and the INERT CLASS of commands that provably do
    nothing (literal echo/printf, a python3 heredoc that only prints
    constants) — the turn-manufacturing no-ops a waiting agent emits under
    the filler-call compulsion, with a count-and-escalate gradient (issue
    #1657) whose computed tier 3 carries a PACT-WAIT-OUTLET: a ready-to-run
    arm command for the structural wait watcher (hooks/pact_wait.py). For a
    lead frame the denial also ends the turn (TURN END below): when a
    watcher this session launched is running, or at the second filler
    denial in one turn.
Used by: pact-plugin/hooks/hooks.json PreToolUse "Bash" matcher entry.

A command is denied iff it IS nothing but a filler no-op: a bare true/sleep
after the normalization below, or, in a PACT session, a member of the INERT
CLASS (section below). Normalization, in order:
  1. Strip leading AND trailing whitespace (including ALL trailing
     newlines). A newline remaining after that strip is interior — the
     command is composed — allow.
  2. Strip leading env assignments (`FOO=1 BAR=2 sleep 5` is still filler).
  3. Strip one optional `command `/`builtin ` prefix.
  4. Strip one optional trailing comment (` # ...`).
Then deny on \\A(true|sleep[ \\t]+(([0-9]+(\\.[0-9]*)?|\\.[0-9]+)[smhd]?|infinity))\\Z —
anchored \\A...\\Z, never $ (which matches before a single trailing
newline and would re-make the newline forms order-dependent). The
separator is `[ \\t]+`: space and tab are the only bash word separators
that can reach the matcher (an interior newline allows at step 1; other
whitespace is not a bash word separator). Any shell metacharacter or
composition fails the anchored pattern and is allowed: this is an
honest-mistake guard, not an adversarial boundary.

Under-block shape consistent with the grammar, by design: quoted env
values containing spaces (`FOO="a b" sleep 5` mangles through the
env-assignment strip). It stays allowed — the persona layer is the
standard; this hook is the floor.

ESCALATION GRADIENT (issue #1657): a byte-identical denial gives the
model nothing to key on, and each denial manufactures the next turn, so
the identical call re-fires dozens of times. The deny branch now counts
filler attempts per (session_id, agent_type) in a small state file and
escalates: tier 1 is FROZEN byte-identical to the historical advisory,
tier 2 appends the rendered count, tier 3 is an imperative FILLER-LOCK.
A session-total saturation boost (`total > 6`) escalates command-walking
(`sleep 30/31/32...` each start fresh but enter at tier 2). Counters key
on the POST-NORMALIZATION command only — `description` is never read (a
description-keyed counter resets when the model varies the description).

OUTLET: at computed tier 3 the denial's reason ends the wait structurally,
ROLE-BRANCHED. A lead or a separate-process teammate — whose background
completion starts their next turn — gets a ready-to-run arm command for
the structural wait watcher (hooks/pact_wait.py, built by
shared/wait_target.arm_command with the resolved team substituted) and
launches it as one background task the harness tracks (one `Bash` call with `run_in_background: true`) before ending the turn. An in-process teammate, whose background
completion wakes no one, gets no arm command: it SETs
metadata.intentional_wait naming the lead and ends the turn. An Agent-tool
subagent gets no arm command: it ends the turn and reports. A frame with
no PACT team gets the no-command text.

TURN END (lead frames only). Every filler verdict is a denial. For a LEAD
frame (no agent_type, or a lead spelling) the denial also ends the turn —
exit 0 with top-level continue:false and stopReason, the shape
acceptance_stall_gate.py uses — in two cases:
  END-W  a pact_wait watcher launched by THIS session holds its lock
         (shared/turn_scope.live_session_watcher reads the holder record's
         session, a watch deadline still ahead, and probes the flock).
         Checked first, whatever the filler state says.
  END-R  filler was already denied in the same turn, whatever the command
         and at any tier, and a team resolves: the turn is the uuid of the
         transcript line that opened it (shared/turn_scope.turn_opener), and
         the state section keeps "turn" and "turn_denials" for it. The team
         is resolved only when the first two hold, so a session with no PACT
         team never has its turn ended by this row. It ends the turn even
         mid-task; when no teammate message is coming, the lead waits for
         the user's next prompt.
END-W likewise ends the turn at the first filler denial, even mid-task.
Any other lead state, every teammate or subagent frame, and any error while
deciding either case give today's deny at exit 2. An error never reaches the
fail-open allow. Teammate frames never read the transcript or lock files.
shared/turn_scope.py is loaded by file path on the deny branch only.

INERT CLASS. Besides bare true/sleep, a command that provably does nothing is
filler for every role of a PACT session: true, :, echo or printf with literal words joined only
by ;, && or || (no $, backtick, <, >, *, ?, [, {, ~, (, ), # or ! anywhere,
and for printf no % and no argument starting with -), or a python3 stdin
heredoc whose program is only pass, constant expressions and print() of
constants. Anything the classifier cannot prove inert — a parse error, a
limit, an unknown shape — is allowed. A prefix test runs first, so a command
that does not start with true, :, echo, printf or python3 costs one
str.startswith call; ast and shlex load lazily. The team is resolved only
after a command classifies inert; with no PACT team, or an error resolving
one, an inert command is allowed (bare true/sleep are denied in every
session). The gradient keys inert filler on its words with whitespace
collapsed.

STATE: one JSON file per session_id at
<config root>/pact-filler-state/<session_id>.json (the root
shared/paths.get_claude_config_dir resolves, as pact_wait does), agent_type
sections inside (in-process teammates share the lead's session_id in
PreToolUse frames, so the section keeps their counters distinct; a
plain consumer frame keys on ""). Written through
shared/state_file.py's locked_update, loaded BY FILE PATH (importing the
`shared` package costs ~134 ms against this hook's ~40 ms budget); all
state I/O sits on the deny branch only — the allow fast-path is
byte-identical to the pre-gradient hook. Unbounded-growth caps: 64 pair
keys per section, 32 sections per file. Past the pair cap a new command
gets the tier-1 text and no pair counter, but the total and the turn's
denials are still written; past the section cap the call degrades to the
stateless tier-1 deny without persisting.

Fail direction: OPEN at the matcher level, TIER-1-DENY at the state
level. Any internal error before the filler verdict — malformed stdin, a
matcher exception — allows the command (exit 0 + stderr note): a load
failure that denied on matcher=Bash would block every Bash call in every
consumer session, and the gated commands are inert no-ops. Any state
failure after the verdict — unreadable file, corrupt JSON, lock
timeout — degrades to the frozen tier-1 advisory deny: bad state must
never flip the verdict to allow and must never manufacture a harder
denial. Stale state
files are TTL-reaped (30d) by cleanup_old_filler_state in
hooks/session_end.py.

Input: JSON on stdin, {"tool_name": "Bash", "tool_input": {"command": "<cmd>"}}
Output: deny = {"hookSpecificOutput": {...}} + exit 2 (the reason is also
        mirrored to stderr for harnesses reported to ignore stdout JSON
        at exit 2; the channel probe of 2026-10-24 confirmed stdout JSON
        reaches the model in this harness; the tier-3 reason carries the
        PACT-WAIT-OUTLET arm command);
        plain allow = {"suppressOutput": true} + exit 0. Errors to stderr.
"""

from __future__ import annotations

import json
import os
import re
import sys

_ALLOW_OUTPUT = json.dumps({"suppressOutput": True})

_DENY_REASON = (
    "Passive waiting is the protocol — end the turn with no tool call; "
    "teammate messages arrive as their own turns. A bare true/sleep filler "
    "call manufactures the next turn without producing new information; "
    "compose it with real work or end the turn."
)

# The tier-1 text for an inert command: it names what was denied, where
# _DENY_REASON (frozen) names a bare true/sleep.
_INERT_DENY_REASON = (
    "Passive waiting is the protocol — end the turn with no tool call; "
    "teammate messages arrive as their own turns. A no-op command (echo or "
    "printf of fixed text, :, true, or a python3 heredoc that only prints "
    "constants) manufactures the next turn without producing new "
    "information; compose it with real work or end the turn."
)

_FILLER_PATTERN = re.compile(
    r"\A(true|sleep[ \t]+(([0-9]+(\.[0-9]*)?|\.[0-9]+)[smhd]?|infinity))\Z"
)
_ENV_ASSIGNMENT = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*=\S*\s+")
_WRAPPER_PREFIX = re.compile(r"\A(?:command|builtin)\s+")
_TRAILING_COMMENT = re.compile(r"\s+#.*\Z")

# --- Escalation gradient (issue #1657) --------------------------------------
#
# Tier selection: tier = min(3, per_command_count + saturation_boost)
# where the count and total INCLUDE the current attempt, and
# saturation_boost = 1 when the session total exceeds _SATURATION_TOTAL.
# Fresh command, quiet session: count 1 -> tier 1 (the frozen advisory).
# Same command re-fired: 2 -> tier 2, 3+ -> tier 3. Fresh command in a
# saturated session (total past the threshold): 1 + 1 -> tier 2, and it
# reaches tier 3 on its own first re-fire — the command-walk backstop.
_MAX_TIER = 3
_SATURATION_TOTAL = 6
_MAX_TRACKED_PAIRS = 64
_MAX_AGENT_SECTIONS = 32
_FILLER_STATE_DIRNAME = "pact-filler-state"
# Identical to pact_wait._HOLDER_SESSION (pinned equal by a test): a session
# id pact_wait would not record can never match a watcher's record.
_SAFE_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

# The tier-3 arm command's deadline default (seconds); the agent edits it
# when the expected wait differs.
_TIER3_DEADLINE = 900

# A state-section key this version only writes (as 0) for the previous
# release's reader; see _escalate.
_LEGACY_BUDGET_FIELD = "valve_budget"

_TIER2_SUFFIX = (
    " This exact call has now been denied {count} time{plural} this "
    "session ({total} filler calls in total)."
)
# --- tier-3 outlet texts: rendered from one closed table --------------------
#
# Each role's text is a preamble plus branches. A branch pairs one wait kind
# (what the waiting agent is waiting on) with one action; only an "arm"
# branch carries a THEN text (the watcher's exits and the wake it gives).
# The texts are rendered from this table, never hand-written, so the rules
# below are properties of the table a test can check:
#   R-ARM  an arming role arms exactly when the wait is another agent's
#          handoff or teachback, and no other branch names that wait;
#   R-THEN a THEN text appears only on an arm branch;
#   R-ROLE a role whose wake a watcher cannot give has no arm branch.
# "other" is the catch-all every role must carry: any wait not named above
# (a user reply, a message) still has an action.
WAIT_KINDS = ("teammate_deliverable", "own_write", "lead_action", "other")
WAIT_CONDITIONS = {
    "teammate_deliverable": "another agent's handoff or teachback submission",
    "own_write": "something only YOU can write (your own notes or a summary)",
    "lead_action": "the lead's review or action",
    "other": "anything else (a user reply, a message)",
}
# The watcher's exit vocabulary, owned here and rendered only inside an arm
# branch.
ARM_THEN = (
    "The watcher exits 0 when the deliverable lands, 3 when the deadline "
    "passes without it, 4 when it cannot watch at all, 5 on DUPLICATE; a "
    "DUPLICATE exit means a live watcher already covers the target, and that "
    "line names its pid when it can be read: if you armed that watcher, do not arm "
    "another, its exit notifies you; if you did not, run the command that "
    "line ends with as one tracked background task and re-arm when it "
    "completes; when the line names no command, follow its own instruction."
)
_TIER3_HEADER = (
    "FILLER-LOCK: this exact call has been denied {count} times this "
    "session ({total} filler calls in total). PACT-WAIT-OUTLET: stop "
    "re-filling — end this wait structurally instead."
)
_ACTIONS = {
    "arm": (
        "normally arm the structural watcher — this is the wait it exists "
        "for, even though you cannot write the deliverable — as one "
        "background task the harness tracks: one `Bash` call with "
        "`run_in_background: true`. Never arm a teammate-deliverable "
        "watcher as an awaited `REPL` shell command or poll for the "
        "deliverable. Substitute the id of the task you are waiting on for "
        "TASK_ID:\n{command}\n(use --predicate teachback_submit when the "
        "awaited deliverable is a teachback submission); for that direct-"
        "`Bash` watcher, end your turn with no further tool calls."
    ),
    "intentional_wait": (
        "do NOT arm: SET metadata.intentional_wait on every task the wait "
        "covers — `reason`, `expected_resolver` and `since` are the "
        "keys validate_wait requires — with `expected_resolver` set to "
        "{resolver}, and end your turn with no further tool calls; a "
        "message or that resolver's own wake resolves it"
    ),
    "write_now": (
        "do NOT arm and do not wait: write it now, in this turn — nothing "
        "wakes you later to write it"
    ),
    "end_turn": (
        "end your turn with no further tool calls — a reply or message "
        "arrives as its own turn"
    ),
    "report": (
        "do NOT arm the structural watcher: end the turn with no further "
        "tool calls and put what the lead needs in your final report"
    ),
}
OUTLET = {
    "lead": {
        "preamble": "",
        "resolver": "`lead`",
        "branches": [
            ("teammate_deliverable", "arm", (
                "For that direct-`Bash` watcher, its completion notification "
                "re-invokes you only once that turn has ended; do not call `Poll` "
                "while the background watcher is pending. On a lead "
                "`REPL`-plus-`Poll`-only surface, do not launch `pact_wait`: read "
                "the raw task first and process an already-present predicate "
                "without creating a job; otherwise use the supplied command's "
                "finite timeout (seconds, the `--deadline` unit) as the logical "
                "deadline. Success is the teammate's original `SendMessage` plus "
                "the named predicate present in the raw task JSON. Before any "
                "counted `CronCreate` or `CronDelete`, accept or reject every "
                "valid pending teachback. Arm exactly one finite expiry: use "
                "nested `tools.CronList` to find a live job by checking each "
                "job's `prompt` string for the key `PACT-WAIT-EXPIRY team=<team> "
                "task=<id> predicate=<predicate>` (jobs carry `id` and `prompt`, "
                "not a key field). In that key, replace `<team>`, `<id>` and "
                "`<predicate>` with the command's `--team` value, `--task` value "
                "(the same task id as TASK_ID) and `--predicate` value. The "
                "required fire time is the first pinned five-field local-time "
                "minute no earlier than the logical deadline; a "
                "`tools.CronCreate` job uses `recurring: false` and `durable: "
                "false` at that minute with a prompt carrying that key, ISO "
                "deadline, raw task location and expiry procedure. Reuse the "
                "matching live job ONLY when its `nextFireAt` is no later than "
                "the required fire time (an earlier fire is safe because it "
                "reschedules; a later fire misses the logical deadline). If no "
                "matching job exists or its `nextFireAt` is later, record the old "
                "matching job's `id` (if any), create the replacement with nested "
                "`tools.CronCreate`, verify the returned new job `id` and actual "
                "`nextFireAt` no later than the required fire time, and only then "
                "call nested `tools.CronDelete` on the recorded old job `id` and "
                "never on the new job `id`, leaving exactly one live expiry for "
                "that key. Scheduling failure (no returned new job `id` or "
                "unverified `nextFireAt`) is a blocker, never a reason for "
                "`Monitor`, `ToolSearch`, awaited `REPL`, `Promise.all`, "
                "`RemoteTrigger` or `Poll`. End the turn immediately. On the "
                "original message, re-read the raw task: if the deliverable "
                "predicate is absent, leave its expiry job armed, never delete "
                "it, and end the turn with no further tool calls; if present, "
                "process it and only then call nested `tools.CronDelete` for the "
                "recorded job id once completion decisions permit (safe if the "
                "one-shot job already auto-deleted), leaving every other job "
                "armed. At `schedule_wakeup`, re-read the raw task: before the "
                "ISO deadline, reschedule the remaining interval without "
                "reporting EXPIRED; at or after it, predicate present is late "
                "success and absent is EXPIRED. A message, cron fire or "
                "successful `CronDelete` alone is never delivery evidence. For a "
                "direct-`Bash` wait when the user may be away, also schedule a "
                "recurring `CronCreate` check keyed on the deliverable, not on "
                "whether a message arrived, and delete it when the wait resolves"
            )),
            ("own_write", "write_now", None),
            ("other", "end_turn", None),
        ],
    },
    "separate_process": {
        "preamble": (
            "As a separate-process teammate, a watcher's completion notice "
            "WILL start your next turn."
        ),
        "resolver": "`lead`",
        "branches": [
            ("teammate_deliverable", "arm", (
                "For that direct-`Bash` watcher, its completion notice starts "
                "your next turn. If direct `Bash` with `run_in_background: true` "
                "is unavailable on your surface, SET `metadata.intentional_wait` "
                "ONLY on your own `in_progress` task(s) blocked on the "
                "unlaunchable watcher — never on a `pending` task or on another "
                "teammate's deliverable task — with `reason` "
                "`awaiting_lead_takeover`, `expected_resolver` `lead` and "
                "tz-aware `since` (with `covers_since` equal to `since`) — this "
                "transferred watch uses the Layer-3 transferred-watch reason, not "
                "the untransferred deliverable reason. Then `SendMessage` the "
                "team-lead naming the awaited task id, the predicate and that a "
                "tracked launch is unavailable, and end your turn with no further "
                "tool calls. On the lead's wake, CLEAR `intentional_wait` on "
                "those tasks, re-check the raw task predicate, and re-arm via the "
                "lead or continue per the watcher contract; no-handle waiting is "
                "lead-only"
            )),
            ("own_write", "write_now", None),
            ("lead_action", "intentional_wait", None),
            ("other", "end_turn", None),
        ],
    },
    "in_process": {
        "preamble": (
            "As an in-process teammate, a background watcher's completion "
            "will NOT wake you — the lead's message will."
        ),
        "resolver": "`lead`",
        "branches": [
            ("own_write", "write_now", None),
            ("teammate_deliverable", "intentional_wait", None),
            ("lead_action", "intentional_wait", None),
            ("other", "intentional_wait", None),
        ],
    },
    "subagent": {
        "preamble": (
            "As an Agent-tool subagent, nothing wakes you when your turn "
            "ends: your final report is your completion, and the lead reads "
            "it when it returns."
        ),
        "resolver": "`lead`",
        "branches": [(kind, "report", None) for kind in WAIT_KINDS],
    },
    "no_team": {
        "preamble": (
            "No task store resolves for this frame (there is no PACT team, "
            "or its task store is ambiguous), so there is nothing to watch "
            "and no arm command to run."
        ),
        "resolver": "`lead`",
        "branches": [(kind, "end_turn", None) for kind in WAIT_KINDS],
    },
}


def _join_conditions(kinds) -> str:
    conditions = [WAIT_CONDITIONS[kind] for kind in kinds]
    if len(conditions) == 1:
        return conditions[0]
    return ", ".join(conditions[:-1]) + " or " + conditions[-1]


def render_outlet(entry: dict) -> str:
    """One role's tier-3 text from its table entry: the header, the
    preamble, then each run of consecutive branches sharing an action and
    THEN text as one "If the event you await is ..., <action>." sentence.
    The result keeps {count}, {total} and (on an arm branch) {command} as
    format slots for the caller."""
    parts = [_TIER3_HEADER]
    if entry["preamble"]:
        parts.append(entry["preamble"])
    groups: list = []
    for kind, action, then in entry["branches"]:
        if groups and groups[-1][1:] == (action, then):
            groups[-1][0].append(kind)
        else:
            groups.append(([kind], action, then))
    for kinds, action, then in groups:
        sentence = (
            f"If the event you await is {_join_conditions(kinds)}, "
            + _ACTIONS[action].replace("{resolver}", entry["resolver"])
        )
        if then is not None:
            sentence += f"\n\n{ARM_THEN}\n\n{then}"
        parts.append(sentence + ".")
    return " ".join(parts)


_TIER3_REASON = render_outlet(OUTLET["lead"])
_TIER3_TEAMMATE_SEPARATE_PROCESS_REASON = render_outlet(OUTLET["separate_process"])
_TIER3_TEAMMATE_REASON = render_outlet(OUTLET["in_process"])
_TIER3_SUBAGENT_REASON = render_outlet(OUTLET["subagent"])
_TIER3_NO_TEAM_REASON = render_outlet(OUTLET["no_team"])


def _pair_key(normalized_command: str) -> str:
    """Content address of a filler attempt: first 16 hex of the SHA-256
    of the post-normalization command. Keyed on the command only; the
    tool-input `description` is never read (varying it must not reset
    the gradient)."""
    # Lazy import keeps the module-level import surface exactly the set
    # the S3 stdlib pin enumerates; the deny branch can afford the ~1 ms.
    import hashlib

    return hashlib.sha256(normalized_command.encode("utf-8")).hexdigest()[:16]


def _load_locked_update():
    """`state_file.locked_update`, loaded by file path, or None.

    Same path-import discipline as `_load_launch_predicate`: importing
    the `shared` package runs its __init__ (~134 ms measured against
    this hook's ~40 ms budget), which a hook that fires before every
    Bash call cannot pay. Any failure returns None and the caller
    degrades to the stateless tier-1 deny.
    """
    try:
        import importlib.util

        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "shared",
            "state_file.py",
        )
        spec = importlib.util.spec_from_file_location("_pact_state_file", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.locked_update
    except Exception:
        return None


def _config_root() -> "str | None":
    """The config root shared/paths.get_claude_config_dir resolves, exactly as
    pact_wait resolves it; None on any failure. An explicit non-home
    CLAUDE_CONFIG_DIR is returned as set (the resolver returns it unchanged),
    which keeps pathlib off the no-team inert path; any other value goes
    through shared/paths.py, loaded by file path."""
    raw = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    if raw and not raw.startswith("~"):
        return raw
    try:
        import importlib.util

        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "shared", "paths.py"
        )
        spec = importlib.util.spec_from_file_location("_pact_paths", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return str(module.get_claude_config_dir())
    except Exception:
        return None


def _filler_state_root() -> "str | None":
    """<config root>/pact-filler-state (so the lock scan reads the root the
    watcher wrote); None on any failure."""
    root = _config_root()
    return None if root is None else os.path.join(root, _FILLER_STATE_DIRNAME)


_CONTEXT_MAX_BYTES = 65536
_REGISTRY_TAIL_BYTES = 65536


def _read_regular(path: str, limit: int, tail: bool = False) -> bytes:
    """At most limit bytes of a regular file (its last bytes when tail is
    set), never following a final symlink; raises OSError otherwise."""
    import stat

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"not a regular file: {path}")
        if tail and info.st_size > limit:
            os.lseek(fd, info.st_size - limit, os.SEEK_SET)
        return os.read(fd, limit)
    finally:
        os.close(fd)


def _may_have_pact_team(input_data) -> bool:
    """Standard-library necessary condition for _tier3_frame_identity to
    resolve a team, so an inert command outside a PACT session is allowed
    without importing the shared package. True when any of wait_identity's
    routes has its input: (a) this session's context file under
    pact-sessions/*/<session_id>/ names a team, or tasks/<session_id> exists;
    (b) the frame carries a team_name; (c) the teammate registry's tail
    names this session. Any error gives False. The name@team agent_id route
    is left out because no hook may read agent_id: a frame whose only team
    route is its agent_id gets the inert command allowed.
    The resume census and the /clear carry-over, which can find a team
    through another session's records, run only inside get_team_name after
    this session's own context names a team, so route (a) covers them."""
    import stat

    try:
        team = input_data.get("team_name")
        if isinstance(team, str) and team:
            return True
        session_id = input_data.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            return False
        # The folder name pact_context.init derives from the frame's id.
        folder_id = re.sub(r"[^A-Za-z0-9_-]+", "_", session_id)
        root = _config_root()
        if root is None:
            return False
        if os.path.isdir(os.path.join(root, "tasks", folder_id.lower())):
            return True
        sessions = os.path.join(root, "pact-sessions")
        with os.scandir(sessions) as entries:
            for entry in entries:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                folder = os.path.join(entry.path, folder_id)
                try:
                    if not stat.S_ISDIR(os.lstat(folder).st_mode):
                        continue
                    data = json.loads(_read_regular(
                        os.path.join(folder, "pact-session-context.json"),
                        _CONTEXT_MAX_BYTES,
                    ))
                except (OSError, ValueError, RecursionError):
                    continue
                team_name = data.get("team_name") if isinstance(data, dict) else None
                if isinstance(team_name, str) and team_name:
                    return True
        registry = _read_regular(
            os.path.join(sessions, ".teammate-registry.jsonl"),
            _REGISTRY_TAIL_BYTES,
            tail=True,
        )
        return session_id.encode() in registry
    except Exception:
        return False


def _compute_gradient(section, key: str):
    """Pure tier arithmetic for one agent_type section. No I/O, so
    the gradient is unit-testable without a filesystem.

    `section` is the parsed section dict, or None when absent (a fresh
    session). Returns (tier, count, total) with count/total INCLUDING
    the current attempt, or None when the section is not a dict: the
    caller treats that as UNKNOWN = DENY at tier 1, never harder on bad
    state.

    Soft fields — `pairs` (non-dict) and `total` (non-int/negative) —
    are reset to {}/0 and the reset is PERSISTED (repair-on-write): a
    reset only softens the gradient, so rewriting the record clean is
    safe. Unknown section keys (e.g. fields written by other hook
    versions) are ignored here and preserved by the writer.
    """
    if section is None:
        pairs, total = {}, 0
    elif not isinstance(section, dict):
        return None
    else:
        pairs = section.get("pairs")
        pairs = pairs if isinstance(pairs, dict) else {}
        total = section.get("total")
        total = total if isinstance(total, int) and total >= 0 else 0
    count = pairs.get(key)
    count = count if isinstance(count, int) and count >= 0 else 0
    new_count = count + 1
    new_total = total + 1
    tier = min(
        _MAX_TIER, new_count + (1 if new_total > _SATURATION_TOTAL else 0)
    )
    return tier, new_count, new_total


def _escalate(input_data, normalized):
    """The deny reason alone, for a frame whose turn is not known. See
    _escalate_verdict."""
    return _escalate_verdict(input_data, normalized, None)[0]


def _escalate_verdict(input_data, normalized, turn, base=None):
    """Gradient verdict for a filler-matched command:
    (reason, tier, prior, team_resolved). The tier-3 reason carries the
    PACT-WAIT-OUTLET arm command.

    `normalized` is the gradient key text: the normalized exact filler, or
    the inert command's words with whitespace collapsed. `turn` is the uuid
    of the transcript line that opened the current turn, or None when it is not known; `prior` is
    the number of filler denials this agent section already took in that
    turn (0 when the turn is not known). `base` is the tier-1 text, _DENY_REASON
    unless the caller names another (the inert-command text). `team_resolved` is True only at
    tier 3 when a team resolved and the text is not the no-team text.

    FAIL DIRECTION: any state failure — missing/unsafe session_id,
    unresolvable state module, unreadable file, corrupt JSON, lock
    timeout, growth cap reached — degrades to the frozen tier-1 advisory
    deny. A state error must never flip the verdict to allow (the
    matcher-level fail-open one branch up owns that) and never deny
    harder than tier 1.
    """
    base = _DENY_REASON if base is None else base
    degraded = (base, 1, 0, False)
    session_id = input_data.get("session_id")
    agent_type = input_data.get("agent_type")
    agent_key = agent_type if isinstance(agent_type, str) else ""
    try:
        if not isinstance(normalized, str):
            # Unreachable while _is_filler_command and _normalize_filler
            # share one pure chain; guarded so the pairing cannot rot into
            # a crash if they ever diverge. Degrades, never denies harder.
            return degraded
        if not isinstance(session_id, str) or not _SAFE_SESSION_ID.fullmatch(
            session_id
        ):
            # No session identity, or one that cannot be a filename:
            # never persist, deny at the frozen tier 1 (today's denial).
            return degraded
        locked_update = _load_locked_update()
        if locked_update is None:
            return degraded
        root = _filler_state_root()
        if root is None:
            return degraded
        state_path = os.path.join(root, session_id + ".json")
        key = _pair_key(normalized)

        def _apply(text):
            """(new_text, changed, result) for locked_update. Pure given
            `text`; runs at most twice per call (locked_update contract).
            A result of None is the shared DEGRADE marker — corrupt JSON,
            non-dict state, corrupt section, or a growth cap — and
            leaves the file untouched."""
            try:
                data = json.loads(text) if text else {}
            except (ValueError, RecursionError):
                return text, False, None
            if not isinstance(data, dict):
                return text, False, None
            if (
                agent_key not in data
                and len(data) >= _MAX_AGENT_SECTIONS
            ):
                return text, False, None
            section = data.get(agent_key)
            gradient = _compute_gradient(section, key)
            if gradient is None:
                return text, False, None
            tier, new_count, new_total = gradient
            # Repair-and-persist for the soft `pairs` field: a non-dict
            # pairs value — truthy or falsy —
            # coerces to {} instead of raising, matching the guard
            # _compute_gradient already applies and the documented
            # repair-on-write contract. dict(x or {}) alone raised on
            # truthy non-dicts (dict("xy"), dict([1])) and degraded the
            # whole call without repairing the file.
            raw_pairs = (
                section.get("pairs") if isinstance(section, dict) else None
            )
            pairs = dict(raw_pairs) if isinstance(raw_pairs, dict) else {}
            # Past the pair cap only the pair counter is skipped, at the
            # tier-1 text: the total and the turn's denials still count.
            if key in pairs or len(pairs) < _MAX_TRACKED_PAIRS:
                pairs[key] = new_count
            else:
                tier = 1
            # Preserve unknown keys: copy the section and overwrite the
            # two known fields, so a rewrite by an OLDER hook never
            # strips fields a NEWER version wrote.
            new_section = dict(section) if isinstance(section, dict) else {}
            new_section["pairs"] = pairs
            new_section["total"] = new_total
            # Inert here, and always 0. The previous release reads a section
            # without a non-negative int under this key as corrupt and pins
            # the session at tier 1 after a downgrade; any value above 0
            # would re-open that release's retired allowance.
            new_section[_LEGACY_BUDGET_FIELD] = 0
            prior = 0
            if turn is not None:
                stored_turn = new_section.get("turn")
                stored = new_section.get("turn_denials")
                if (
                    stored_turn == turn
                    and isinstance(stored, int)
                    and not isinstance(stored, bool)
                    and stored >= 0
                ):
                    prior = stored
                new_section["turn"] = turn
                new_section["turn_denials"] = prior + 1
            data[agent_key] = new_section
            return (json.dumps(data), True, (tier, new_count, new_total, prior))

        result = locked_update(state_path, _apply, root, timeout=2.0)
        if result is None:
            return degraded
        tier, new_count, new_total, prior = result
        if tier >= _MAX_TIER:
            # Role-branched text, resolved through ONE identity pass (the
            # sibling launch advisory's resolution): a frame with no PACT
            # team gets the no-command text (nothing to watch); a resolved
            # NON-member non-lead frame — an Agent-tool subagent — gets the
            # dedicated subagent text (its completion IS its report;
            # teammate_launch_name refuses its subagent-shaped id); a
            # separate-process teammate gets the lead-accurate wake
            # statement; an in-process teammate gets the teammate
            # guidance; a lead keeps the lead text. Only the lead and
            # separate-process texts carry an arm command, built by the
            # shared builder with the resolved team substituted.
            team, member, separate = _tier3_frame_identity(input_data)
            command = _tier3_arm_command(team) if team else ""
            if not team or not command:
                template = _TIER3_NO_TEAM_REASON
            elif not is_teammate_frame(input_data):
                template = _TIER3_REASON
            elif not member:
                # agent_type present and non-lead, but member resolution
                # refused: an Agent-tool subagent (its subagent-shaped id
                # is refused by teammate_launch_name). Its completion IS
                # its report — no wake promise of any kind.
                template = _TIER3_SUBAGENT_REASON
            elif separate:
                template = _TIER3_TEAMMATE_SEPARATE_PROCESS_REASON
            else:
                template = _TIER3_TEAMMATE_REASON
            return (
                template.format(command=command, count=new_count, total=new_total),
                tier,
                prior,
                template is not _TIER3_NO_TEAM_REASON,
            )
        if tier == 2:
            return (
                base + _TIER2_SUFFIX.format(
                    count=new_count,
                    plural="" if new_count == 1 else "s",
                    total=new_total,
                ),
                tier,
                prior,
                False,
            )
        return base, tier, prior, False
    except Exception as error:  # noqa: BLE001 — fail-direction catch-all
        print(
            f"wait_filler_gate: filler-state error — denying at tier 1 "
            f"(fail-direction): {error}",
            file=sys.stderr,
        )
        return degraded


# --- Background-launch advisory (a SECOND, INDEPENDENT concern) -------------
# Fired at the moment a background launch is committed, which is where the
# association actually fails: an agent frames the moment as "the tool will
# wake me" and ends the turn without flagging. A later idle-time reminder
# reaches that agent only after they have already stalled.
#
# IT FIRES ON TEAMMATE FRAMES ONLY. The cheap stdin test runs first:
# `agent_type` present, non-empty and not a lead spelling. A lead frame gets
# nothing, because a lead IS re-invoked when its background job finishes and
# holds no task wait to flag. A plain non-PACT frame carries no `agent_type`
# and gets nothing. An Agent-tool subagent also carries a non-lead
# `agent_type`, so for a background launch the gate then resolves the team and
# asks `shared.background_work.teammate_launch_name`, which reads team config
# and the session registry. A subagent gets nothing, and so does a frame whose
# team cannot be resolved. A separate-process (tmux) teammate gets nothing
# either: its own completion starts its next turn, and the harness already
# tells it so, so an advisory saying nothing will wake it would contradict it.
#
# IT IS NOT A TERM IN THE DENY VERDICT AND MUST NEVER BECOME ONE. It rides
# the ALLOW branch only. `_is_filler_command` and its inputs are untouched by
# this feature. A denied command never runs, so there is no background work
# to advise about on that branch — which is why the advisory is attached to
# the allow output rather than the deny one, and not because the verdict
# feeds it.
#
# DELIVERY: an allow-path `additionalContext` reaches the model together
# with the tool result, after the call has run. The advisory is read once the
# launch has happened and before the agent decides how to end the turn, which
# is the decision it addresses. It is advice, not enforcement: nothing
# downstream may assume the agent acted on it.
_BACKGROUND_ADVISORY = (
    "This Bash call runs in the background. As an in-process teammate, "
    "NOTHING WILL WAKE YOU when it "
    "finishes — the result waits for you to collect it. Before you end this "
    "turn, either collect the result or SET metadata.intentional_wait on "
    "every task the wait covers, naming what you are waiting for. "
    "validate_wait accepts a free-form reason, so a reason describing the "
    "background job is valid even though KNOWN_REASONS does not enumerate one."
)


def _load_launch_predicate():
    """`background_launch.is_background_launch`, loaded by file path, or None.

    Loaded by PATH, not imported, so a Bash call that is not a teammate's
    background launch never runs the `shared` package's `__init__`, which
    costs tens of milliseconds on a call that happens before every Bash. The
    module is not registered in `sys.modules`.
    Any failure returns None, and the caller then emits no advisory: the
    advisory is optional, and the deny verdict never reaches this call.
    """
    try:
        import importlib.util

        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "shared",
            "background_launch.py",
        )
        spec = importlib.util.spec_from_file_location("_pact_background_launch", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.is_background_launch
    except Exception:
        return None


def is_background_launch(input_data) -> bool:
    """True iff this frame launches background work (the flag, or a command
    ending in a bare `&`). False when the shared predicate cannot be loaded."""
    launched = _load_launch_predicate()
    if launched is None:
        return False
    try:
        return launched(input_data) is True
    except Exception:
        return False


# The lead's `agent_type` spellings. Mirrors `shared.pact_context.LEAD_AGENT_TYPES`,
# which is the source of truth; held locally because this hook runs before every
# Bash call and imports only the standard library until a teammate-shaped frame
# launches background work.
_LEAD_AGENT_TYPES = frozenset({"PACT:pact-orchestrator", "pact-orchestrator"})


def is_teammate_frame(input_data) -> bool:
    """True iff stdin carries a non-empty `agent_type` that is not a lead spelling."""
    if not isinstance(input_data, dict):
        return False
    agent_type = input_data.get("agent_type")
    return (
        isinstance(agent_type, str)
        and bool(agent_type)
        and agent_type not in _LEAD_AGENT_TYPES
    )


def launch_advisory_applies(input_data) -> bool:
    """True iff a teammate that is not a separate-process (tmux) teammate is
    launching background work. False on any error.

    Cheapest first: the stdin `agent_type` test, then the launch predicate. Only
    a teammate-shaped background launch imports `shared` and reads team config
    and the session registry.
    """
    if not is_teammate_frame(input_data) or not is_background_launch(input_data):
        return False
    try:
        from shared.background_work import (
            frame_team_and_name,
            teammate_is_separate_process,
            teammate_launch_name,
        )

        team_name, _name = frame_team_and_name(input_data)
        member = teammate_launch_name(input_data, team_name) if team_name else ""
        return bool(member) and not teammate_is_separate_process(team_name, member)
    except Exception:
        return False


def _tier3_arm_command(team_name):
    """The tier-3 arm command for `team_name`, with the task id left as
    the placeholder the text tells the agent to substitute; "" when the
    shared builder cannot be loaded (the caller then falls back to the
    no-command text). Lazy import, like _tier3_frame_identity: `shared`
    is imported only on the tier-3 deny path."""
    try:
        from shared.wait_target import TASK_ID_PLACEHOLDER, arm_command

        return arm_command(
            team_name, TASK_ID_PLACEHOLDER, "handoff", _TIER3_DEADLINE
        )
    except Exception:
        return ""


def _tier3_frame_identity(input_data):
    """(team, member, separate_process) for the tier-3 text choice, from
    shared/wait_target.wait_identity — the one identity source the
    lifecycle gate's advisory also uses, so both producers name the same
    store:

    - ``team``: the store team an arm command names; "" when no store
      resolves (the no-command text's trigger).
    - ``member``: this frame's teammate name, "" for a lead, a plain frame,
      or an Agent-tool subagent (whose subagent-shaped ``agent_id`` is
      refused, the SAME rule that keeps the launch advisory off subagent
      frames).
    - ``separate_process``: ``teammate_is_separate_process`` under the
      membership team, FALSE on every doubt.

    The same lazy-import posture as launch_advisory_applies: `shared` is
    imported only here, on the tier-3 deny path — never on the allow fast
    path every non-filler Bash call takes."""
    try:
        from shared.background_work import teammate_is_separate_process
        from shared.wait_target import wait_identity

        identity = wait_identity(input_data)
        if not identity.store_team:
            return "", "", False
        if not identity.member:
            return identity.store_team, "", False
        return (
            identity.store_team,
            identity.member,
            teammate_is_separate_process(identity.member_team, identity.member),
        )
    except Exception:
        return "", "", False


def _pact_team_resolves(input_data) -> bool:
    """True iff a PACT team resolves for the frame; False on any error."""
    try:
        return bool(_tier3_frame_identity(input_data)[0])
    except Exception:
        return False


def _normalize_filler(command: str) -> "str | None":
    """The normalization chain from the module docstring, returning the
    reduced command when it matches the anchored filler pattern and None
    otherwise."""
    normalized = command.strip()
    if "\n" in normalized:
        return None  # interior newline = composed command
    while True:
        stripped = _ENV_ASSIGNMENT.sub("", normalized, count=1)
        if stripped == normalized:
            break
        normalized = stripped
    normalized = _WRAPPER_PREFIX.sub("", normalized, count=1)
    normalized = _TRAILING_COMMENT.sub("", normalized, count=1)
    return normalized if _FILLER_PATTERN.match(normalized) else None


def _is_filler_command(command: str) -> bool:
    """True iff the command is nothing but a bare `true`/`sleep <N>`.

    Applies the module-docstring normalization chain in order. The chain
    only ever strips benign decoration; anything it cannot reduce to the
    anchored pattern (metacharacters, composition, quoting, wrappers like
    `sudo`/`time`) is allowed. Kept as its own name: main() reaches the
    verdict through THIS module attribute, and the fail-open test arms
    patch it to raise.
    """
    return _normalize_filler(command) is not None


# --- Inert class: commands that provably do nothing --------------------------
# Every failure, exception or limit below means "not inert", so the command is
# allowed: the class only adds denials of commands that do nothing.
_INERT_MAX_BYTES = 4096
_INERT_MAX_SEGMENTS = 16
_INERT_MAX_STATEMENTS = 64
_INERT_MAX_ARGS = 64
_INERT_PREFIXES = ("true", ":", "echo", "printf", "python3")
_INERT_SHELL_WORDS = frozenset({"true", ":", "echo", "printf"})
_INERT_SHELL_EXCLUDED = frozenset("$`<>*?[{~()#!")
_INERT_OPERATORS = frozenset({";", "&&", "||"})
_INERT_PRINT_KEYWORDS = frozenset({"sep", "end", "flush"})
_INERT_HEREDOC_OPENER = re.compile(
    r"python3(?:[ \t]+-)?[ \t]*<<(-?)[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]{0,31})\2[ \t]*"
)


def _shell_tokens(command: str) -> list:
    """POSIX words of command, with ;, & and | runs as separate tokens.
    Raises ValueError on an unbalanced quote."""
    import shlex

    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
    lexer.whitespace_split = True
    return list(lexer)


def _is_inert_shell(command: str) -> bool:
    """true, :, echo or printf with literal words, joined by ;, && or ||."""
    stripped = command.strip()
    if "\n" in stripped or any(char in _INERT_SHELL_EXCLUDED for char in stripped):
        return False
    segments: list = [[]]
    for token in _shell_tokens(stripped):
        if token and set(token) <= set(";&|"):
            if token not in _INERT_OPERATORS or not segments[-1]:
                return False
            segments.append([])
            if len(segments) > _INERT_MAX_SEGMENTS + 1:
                return False
        else:
            segments[-1].append(token)
    if not segments[-1]:
        # Only one trailing ";" may close the command.
        if len(segments) == 1 or not stripped.endswith(";") or stripped.endswith(";;"):
            return False
        segments.pop()
    if len(segments) > _INERT_MAX_SEGMENTS:
        return False
    # printf turns a % argument into a conversion and an option such as -v
    # into an assignment: either makes it more than printing literal words.
    return all(
        segment[0] in _INERT_SHELL_WORDS
        and len(segment) - 1 <= _INERT_MAX_ARGS
        and not (segment[0] == "printf" and any(
            "%" in arg or arg.startswith("-")
            for arg in segment[1:]
        ))
        for segment in segments
    )


def _is_inert_constant(node) -> bool:
    import ast

    return isinstance(node, ast.Constant) and (
        node.value is None or type(node.value) in (str, int, float, bool)
    )


def _is_inert_python(code: str) -> bool:
    """True iff code is only pass, constant expressions and print() calls
    whose arguments are constants."""
    import ast

    tree = ast.parse(code, mode="exec")
    if not 1 <= len(tree.body) <= _INERT_MAX_STATEMENTS:
        return False
    for statement in tree.body:
        if isinstance(statement, ast.Pass):
            continue
        if not isinstance(statement, ast.Expr):
            return False
        value = statement.value
        if isinstance(value, ast.Constant):
            continue
        if not (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "print"
            and all(_is_inert_constant(arg) for arg in value.args)
            and all(
                keyword.arg in _INERT_PRINT_KEYWORDS
                and isinstance(keyword.value, ast.Constant)
                for keyword in value.keywords
            )
        ):
            return False
    return True


def _inert_python_code(command: str) -> "str | None":
    """The program of a python3 stdin heredoc, or None when the command is not
    that shape or carries anything that could expand."""
    stripped = command.strip()
    if "\n" not in stripped:
        return None
    lines = stripped.split("\n")
    opener = _INERT_HEREDOC_OPENER.fullmatch(lines[0])
    if opener is None:
        return None
    strip_tabs, quote, tag = opener.groups()
    body = lines[1:]
    while body and not body[-1].strip():
        body.pop()

    def terminator(line):
        line = line.rstrip()
        return line.lstrip("\t") if strip_tabs else line

    if not body or terminator(body[-1]) != tag:
        return None
    code_lines = body[:-1]
    if any(terminator(line) == tag for line in code_lines):
        return None
    if strip_tabs:
        code_lines = [line.lstrip("\t") for line in code_lines]
    code = "\n".join(code_lines)
    if not quote and any(char in code for char in "$`\\"):
        return None
    return code


def _is_inert_command(command: str) -> bool:
    """True iff the command provably does nothing: true, :, echo or printf
    with literal words joined by ;, && or ||, or a python3 stdin heredoc
    whose program only prints constants. A cheap prefix test runs
    first, so every other command costs one str.startswith call."""
    if not command.lstrip().startswith(_INERT_PREFIXES):
        return False
    try:
        if len(command.encode("utf-8", "surrogatepass")) > _INERT_MAX_BYTES:
            return False
        if not command.strip().startswith("python3"):
            return _is_inert_shell(command)
        code = _inert_python_code(command)
        return code is not None and _is_inert_python(code)
    except Exception:
        return False


# --- Lead turn end -------------------------------------------------------------
_END_W_REASON = (
    "PACT-WAIT-END: this filler call was denied and your turn is ended. A "
    "watcher in this session is still running; when it finishes, it reports "
    "to whoever launched it, you or a teammate. Do not arm another for the "
    "same task."
)
_END_R_REASON = (
    "PACT-WAIT-END: this filler call was denied and your turn is ended, "
    "because filler was already denied in this turn. Your next turn starts "
    "with the next teammate message, or with the user's next prompt if none "
    "is coming."
)


def _load_turn_scope():
    """`shared/turn_scope.py`, loaded by file path, or None. Same path-import
    discipline as _load_locked_update; loaded on the deny branch only."""
    try:
        import importlib.util

        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "shared",
            "turn_scope.py",
        )
        spec = importlib.util.spec_from_file_location("_pact_turn_scope", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None


def _frame_turn(turn_scope, input_data) -> "str | None":
    """The uuid of the line that opened the frame's turn, or None."""
    if turn_scope is None:
        return None
    try:
        return turn_scope.turn_opener(turn_scope.transcript_tail(input_data))
    except Exception:
        return None


def _lead_end_reason(turn_scope, input_data, prior, team_resolved, turn):
    """END-W, END-R or None (today's deny) for a lead frame's denied filler.
    END-R needs a known turn, an earlier filler denial in it and a resolved
    team, at any tier; the team is resolved only when the first two hold.
    Any error gives None: a deny, never an allow."""
    try:
        if turn_scope is None:
            return None
        session_id = input_data.get("session_id")
        if not isinstance(session_id, str) or not _SAFE_SESSION_ID.fullmatch(
            session_id
        ):
            return None
        root = _filler_state_root()
        if root is None:
            return None
        if turn_scope.live_session_watcher(root, session_id):
            return _END_W_REASON
        if turn is None or prior < 1:
            return None
        if team_resolved or _tier3_frame_identity(input_data)[0]:
            return _END_R_REASON
        return None
    except Exception:
        return None


def main() -> None:
    try:
        try:
            input_data = json.load(sys.stdin)
        except (ValueError, RecursionError) as error:
            print(
                f"wait_filler_gate: malformed stdin JSON — allowing "
                f"(fail-open): {error}",
                file=sys.stderr,
            )
            sys.exit(0)

        if not isinstance(input_data, dict) or input_data.get("tool_name") != "Bash":
            print(_ALLOW_OUTPUT)
            sys.exit(0)

        tool_input = input_data.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        is_filler = isinstance(command, str) and _is_filler_command(command)
        # An inert command is filler only in a PACT session: the team is
        # resolved after it classifies inert, and no team (or an error
        # resolving one) allows it.
        inert_team = (
            not is_filler
            and isinstance(command, str)
            and _is_inert_command(command)
            and _may_have_pact_team(input_data)
            and _pact_team_resolves(input_data)
        )
        if not is_filler and not inert_team:
            # ALLOW. The background advisory rides this branch and only this
            # branch; it did not participate in reaching it. The gradient's
            # state I/O all sits on the deny branch below — this fast path
            # is byte-identical to the pre-gradient hook.
            if launch_advisory_applies(input_data):
                print(json.dumps({
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "additionalContext": _BACKGROUND_ADVISORY,
                    }
                }))
                sys.exit(0)
            print(_ALLOW_OUTPUT)
            sys.exit(0)

        # DENY. The command normalizes to bare filler; the gradient picks
        # the exact tier text — at tier 3 the reason carries the
        # PACT-WAIT-OUTLET arm command. Every state failure inside
        # _escalate degrades to the frozen tier-1 advisory (fail-direction
        # invariant) — only a failure in the reporting below can reach the
        # outer matcher-level fail-open.
        # Inert commands key on their words, so a respelling with other
        # spacing does not start a fresh count.
        key_text = (
            _normalize_filler(command) if is_filler else " ".join(command.split())
        )
        lead = not is_teammate_frame(input_data)
        # Teammate frames never read the transcript or the lock directory.
        turn_scope = _load_turn_scope() if lead else None
        turn = _frame_turn(turn_scope, input_data) if lead else None
        reason, _tier, prior, team_resolved = _escalate_verdict(
            input_data, key_text, turn,
            base=_DENY_REASON if is_filler else _INERT_DENY_REASON,
        )
        if lead:
            ended = _lead_end_reason(
                turn_scope, input_data, prior, team_resolved or inert_team, turn
            )
            if ended is not None:
                # Exit 0 so the harness reads continue:false, the shape
                # acceptance_stall_gate uses to end a turn.
                print(ended, file=sys.stderr)
                print(json.dumps({
                    "continue": False,
                    "stopReason": ended,
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": ended,
                    },
                }))
                sys.exit(0)
        # The reason rides stdout JSON (the surface the 2026-10-24 channel
        # probe confirmed this harness parses at exit 2) and is mirrored to
        # stderr for harnesses reported to ignore stdout at exit 2.
        print(reason, file=sys.stderr)
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }))
        sys.exit(2)

    except Exception as error:  # noqa: BLE001 — fail-open catch-all
        print(
            f"wait_filler_gate: internal error — allowing (fail-open): {error}",
            file=sys.stderr,
        )
        sys.exit(0)


if __name__ == "__main__":
    main()
