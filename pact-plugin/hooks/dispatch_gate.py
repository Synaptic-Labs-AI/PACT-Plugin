#!/usr/bin/env python3
"""
Location: pact-plugin/hooks/dispatch_gate.py
Summary: PreToolUse hook (matcher='Agent') validating PACT specialist
         spawns: required name, name regex/length/reserved tokens,
         registered specialist type, SSOT session-team resolution, member
         uniqueness, task assignment, and prompt heuristics. (#979: the
         caller team_name arg is platform-ignored — the session team is
         resolved solely from get_team_name(), never from the spawn arg.)
Used by: hooks.json PreToolUse matcher='Agent'.

Closes #662 silent-failure surface: spawning pact-* specialists without a
name, with malformed names, against unregistered subagent_types, before
TaskCreate, with long inline missions.

Safety: fail-closed on module-load failure AND on runtime gate-logic
exception (mirrors PR #660 ``_emit_load_failure_deny`` and the
bootstrap_gate analogue). hookEventName always emitted (#658 invariant).
DENY → exit 2 + permissionDecision; ALLOW → suppressOutput + exit 0;
WARN → additionalContext + exit 0 (advisory; runbook validates injection
empirically per architect §7(a) / tests/runbooks/662-dispatch-gate.md).

Cheapest-rule-first ordering with short-circuit on first non-ALLOW:
  ① SOLO_EXEMPT carve-out          ⑥ SSOT session-team resolve (#979)
  ② non-pact-* carve-out            ⑦ member-name uniqueness in team
  ③ name presence                   ⑧ task-assigned check
  ④ name length/NFKC/regex/reserved ⑨ prompt heuristic (WARN)
  ⑤ plugin agents/ + specialist registry
⑥'s refusal for a non-lead frame with no session team runs between ② and ③.

Every gate decision (ALLOW/DENY/WARN) is journaled. Prompt text is
redacted at the journal-write boundary (sk-/xoxb-/ghp_/AKIA/JWT
patterns) so credentials accidentally pasted into a prompt never persist
to disk; the in-memory ``permissionDecisionReason`` keeps the verbatim
prompt-fragment for the user-facing error.

Cloud roster (no team config.json): after the decision is journaled, an
admitted (non-DENY) named spawn on the lead's frame also appends an
``intent`` record (tool_use_id, name, type) to shared/cloud_roster.py's
roster, and a nested spawn (a non-lead frame with an agent_id) appends a
``foreign`` record. It is a best-effort sink that cannot change the decision
or output.

Configuration:
  ``PACT_DISPATCH_INLINE_MISSION_MODE`` env-var (default ``"warn"``)
  controls the inline-mission heuristic disposition (the heuristic that
  flags dispatchers inlining mission text into ``prompt=`` instead of
  using the canonical "check TaskList" form). Allowed values:
    ``"warn"``   advisory ``additionalContext`` (default)
    ``"deny"``   blocking deny — flip after the matcher-fidelity
                 counter-test in ``tests/runbooks/662-dispatch-gate.md``
                 confirms ``additionalContext`` is silently dropped under
                 PreToolUse
    ``"shadow"`` journal-only; the trigger is observable in the session
                 journal but does not WARN or DENY (calibration mode).
  Unknown values fall back to ``"warn"``. The other rules are unaffected.

Input: JSON from stdin (tool_name, tool_input, agent_id, etc.)
Output: stdout JSON per harness contract.
"""

from __future__ import annotations

# ─── stdlib first (used by _emit_load_failure_deny BEFORE wrapped imports) ─
import json
import sys
from typing import NoReturn


_SUPPRESS_OUTPUT = json.dumps({"suppressOutput": True})


def _emit_load_failure_deny(stage: str, error: BaseException) -> NoReturn:
    """Stdlib-only fail-closed deny for module-load or runtime gate-logic
    failure. Mirrors PR #660 ``merge_guard_pre._emit_load_failure_deny``
    and bootstrap_gate.py analogue. hookEventName MUST be present.
    """
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                f"PACT dispatch_gate {stage} failure — blocking for safety. "
                f"{type(error).__name__}: {error}. Check hook installation "
                "and shared module availability."
            ),
        }
    }))
    print(
        f"Hook load error (dispatch_gate / {stage}): {error}",
        file=sys.stderr,
    )
    sys.exit(2)


# ─── fail-closed wrapper on cross-package imports ──────────────────────────
try:
    import re
    import unicodedata
    from pathlib import Path

    import shared.pact_context as pact_context
    import shared.pact_config as pact_config
    from shared.dispatch_helpers import (
        SOLO_EXEMPT,
        is_registered_pact_specialist,
        has_task_assigned,
    )
    from shared.session_journal import append_event_checked, make_event
    from shared.task_utils import resolve_task_dir
    from shared.paths import get_claude_config_dir
    from shared.stale_session import detect_stale_session_block
    from shared import cloud_roster, subagent_meta
except BaseException as _module_load_error:  # noqa: BLE001 — fail-closed catch-all
    _emit_load_failure_deny("module imports", _module_load_error)


# ─── constants ─────────────────────────────────────────────────────────────

# Name validation. Order: length cap → NFKC normalize → regex → reserved.
# NFKC defends against fullwidth/lookalike chars that pass naive regex.
# The regex requires at least one alphanumeric and forbids leading or
# trailing hyphens, so degenerate names like "-", "--", "-foo", "foo-"
# are rejected. Internal hyphens are permitted; the single-character
# form must itself be alphanumeric.
NAME_REGEX = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
NAME_MAX_LENGTH = 64

# Reserved tokens (per Task #25 description / security HANDOFF). Names
# that would collide with PACT routing literals or schema actor types.
# Recall pinned memory: ``"team-lead"`` is the canonical lead name AND
# routing literal — a teammate named ``team-lead`` would shadow message
# routing. ``lead`` / ``peer`` / ``user`` / ``external`` are
# ``KNOWN_RESOLVERS`` schema values. ``unknown`` / ``solo`` are
# semantic-reserved.
RESERVED_NAMES = frozenset({
    "team-lead",
    "lead",
    "user",
    "external",
    "peer",
    "unknown",
    "solo",
})
# Audit: `secretary` / `pact-secretary` are NOT reserved here. The session
# secretary is canonically spawned with `name="secretary"` (see
# bootstrap_marker_writer._SECRETARY_NAME and commands/bootstrap.md
# Step 2), and the dispatch sites that re-assign housekeeping work to
# the secretary use `TaskUpdate(owner="secretary")` literally. Reserving
# the name would block the legitimate ritual.
#
# The previous reservation existed as a defense-in-depth name perimeter
# against a confused-deputy attack on the self-completion carve-out
# (when the carve-out was keyed on owner name). Post-#682 the
# task_lifecycle_gate carve-out keys on team-config `agentType`
# (member.agentType ∈ shared.intentional_wait.SELF_COMPLETE_EXEMPT_AGENT_TYPES,
# looked up via the harness-managed team config) — NOT on owner name.
# Owner-name spoofing alone therefore cannot bypass the
# lead-only-completion advisory; the agentType-keyed predicate is the
# load-bearing defense, and that defense is independent of which names
# RESERVED_NAMES holds. See:
#   - shared/intentional_wait.SELF_COMPLETE_EXEMPT_AGENT_TYPES
#   - shared/intentional_wait._is_exempt_agent_type
#   - shared/intentional_wait.is_self_complete_exempt (TRUST BOUNDARY block)

# Inline-mission heuristic. Long inline mission OR no TaskList reference
# suggests the dispatcher embedded the mission in the prompt instead of
# the task description (defeats the harvest pipeline).
#
# Audit: the 800-char threshold is duplicated as prose in
# `agents/pact-orchestrator.md` §Agent Teams Dispatch.
# The duplication is intentional — the agent-reader-primary axiom prefers
# inline values over cross-refs because LLM readers under token pressure
# don't follow cross-refs reliably. There is currently no source-side
# enforcement that the prose stays in sync; update both surfaces if
# changing this threshold.
PROMPT_MAX_LENGTH = 800
# Audit: this tuple is duplicated as prose in `agents/pact-orchestrator.md`
# §Agent Teams Dispatch (the spawn-prompt example commentary lists these
# accepted phrases). The duplication is intentional per the
# agent-reader-primary axiom (see PROMPT_MAX_LENGTH audit anchor above);
# update both surfaces together if changing the accepted phrases. Order
# does not matter — the heuristic uses `any(... in prompt ...)`.
TASK_REFERENCE_PHRASES = (
    "TaskList",
    "task list",
    "tasks assigned",
    "check your tasks",
)

# Inline-mission mode. Read at module-load from
# ``PACT_DISPATCH_INLINE_MISSION_MODE`` env-var. The internal Python
# identifier is named after the behavior the heuristic checks (whether the
# dispatcher inlined mission text into ``prompt=`` rather than using the
# canonical "check TaskList" form).
# Allowed values:
#   ``"warn"``   — emit additionalContext (advisory, default; behavior
#                  unchanged from initial Commit 2 implementation).
#   ``"deny"``   — promote to a blocking deny. Flip to this if the
#                  post-merge matcher-fidelity counter-test confirms
#                  additionalContext is silently dropped under PreToolUse
#                  (architect §7(a), runbook 662-dispatch-gate.md
#                  inline-mission section).
#   ``"shadow"`` — emit a journal event but neither WARN nor DENY
#                  (first-session safety net for calibration; the gate
#                  observes without intervening). DENY decisions from the
#                  other rules still fire normally; only the inline-mission
#                  heuristic is muted.
# Unknown values fall back to ``"warn"`` so a typo never disables the
# gate's other rules. Default ``"warn"`` preserves Commit 2 behavior.
# Resolution is delegated to the shared PACT_* resolver
# (``shared.pact_config.get_enum``), which applies the same ``.strip().lower()``
# normalization BEFORE the membership check (``"DENY"`` / ``" deny "`` → deny;
# ``""`` / bogus → warn) and owns the allowed-value set in its registry (SSOT).
# This replaces the read that was copy-pasted identically in
# handoff_ordering_gate.py's PACT_DISPATCH_VARIETY_MODE knob. get_enum is total
# (never raises) and is imported inside the fail-closed module-import block
# above, so a resolver-load failure routes through _emit_load_failure_deny.
INLINE_MISSION_MODE = pact_config.get_enum("PACT_DISPATCH_INLINE_MISSION_MODE")

# Credential redaction patterns. Applied to the journal-written prompt
# only; the in-memory ``permissionDecisionReason`` keeps the verbatim
# prompt for the dispatcher's debugging.
REDACTION_PATTERNS = (
    # Anthropic API keys, including the sk-ant-api03-... family. Matched
    # before the generic sk- prefix so the longer, more specific shape
    # is captured cleanly.
    re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    # OpenAI-style sk- keys.
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"xoxb-[A-Za-z0-9-]{20,}"),
    # GitHub tokens: personal-access (ghp_), OAuth (gho_), user-server
    # (ghu_), server-to-server (ghs_), refresh (ghr_).
    re.compile(r"gh[oprsu]_[A-Za-z0-9]{20,}"),
    # AWS access key id.
    re.compile(r"AKIA[A-Z0-9]{16}"),
    # Google API keys (39-char total: AIza prefix + 35 chars).
    re.compile(r"AIza[A-Za-z0-9_-]{35}"),
    # JWT shape: three base64url segments joined with dots.
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
    # PEM private-key blocks (any flavor: RSA, EC, OPENSSH, plain
    # PRIVATE KEY, ENCRYPTED PRIVATE KEY). DOTALL so the body across
    # newlines is consumed by the redactor; non-greedy to stop at the
    # first END line.
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
        re.DOTALL,
    ),
)


# ─── helpers ───────────────────────────────────────────────────────────────

def _redact(prompt: str) -> str:
    """Scrub credential patterns BEFORE journal write.

    Applied at the journal-write boundary, not at gate-decision boundary
    — the user-facing ``permissionDecisionReason`` keeps the verbatim
    prompt fragment so the dispatcher can self-diagnose. Only the
    on-disk journal entry is redacted.
    """
    if not isinstance(prompt, str):
        return ""
    redacted = prompt
    for pat in REDACTION_PATTERNS:
        redacted = pat.sub("[REDACTED]", redacted)
    return redacted


def _team_member_names(team_name: str) -> set[str]:
    """Member-roster reader. Read ``~/.claude/teams/{team_name}/config.json``
    and return the set of currently-live member names. Tolerant: any error
    returns ``set()`` (no collision detected).

    Private to dispatch_gate (only the uniqueness rule uses it). The
    architect §5 contract intentionally did NOT include this in
    dispatch_helpers.py because task_lifecycle_gate has no need for the
    member roster.

    ACCEPTED CONFIG-LESS GAP: under the config-less Desktop/SDK
    substrate there is no ``config.json``, so this returns ``set()`` and the
    name-uniqueness rule degrades to "no collision detected". This is an
    ACCEPTED degradation, not a deadlock: the rule fails OPEN (permits), so
    dispatch is not blocked; only the (advisory) duplicate-name check is
    silently inactive in that substrate.
    """
    cfg_path = get_claude_config_dir() / "teams" / team_name / "config.json"
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return set()
    members = data.get("members") if isinstance(data, dict) else None
    if not isinstance(members, list):
        return set()
    names: set[str] = set()
    for entry in members:
        if isinstance(entry, dict):
            n = entry.get("name")
            if isinstance(n, str) and n:
                names.add(n)
    return names


def _fallback_store(session_team: str) -> str:
    """The task folder rule ⑧ also reads, or "" when there is none to trust."""
    store_dir = resolve_task_dir()
    if store_dir is None:
        return ""
    config = get_claude_config_dir() / "teams" / session_team / "config.json"
    if config.exists() and store_dir.name != pact_context.get_session_id():
        return ""
    return store_dir.name


# ─── pure rule-eval composition (testable without stdin/stdout) ────────────

# Rule ⑥'s refusal in a registered teammate's own process. That process never has
# session context, so the context-failure suffix and the stale-session hint
# are withheld: both would send its reader to repair the lead's state.
_TEAMMATE_SPAWN_REFUSAL = (
    "PACT dispatch_gate: PACT specialists are spawned by the team-lead. "
    "This session is not the team-lead's, so this spawn is refused; ask "
    "the team-lead to spawn it."
)

# Rule ⑥'s refusal for any other non-lead frame. The context-failure suffix and
# the stale-session hint are withheld for the same reason: both repair a lead's
# state.
_NON_LEAD_SPAWN_REFUSAL = (
    "PACT dispatch_gate: PACT specialists are spawned only by a PACT "
    "team-lead, and this session is not one. If this session is a PACT "
    "teammate, ask the team-lead to spawn it. To drive PACT, start a "
    "session with `--agent PACT:pact-orchestrator`."
)


def _resolves_a_registered_team(input_data: dict) -> bool:
    """True iff the frame's own session resolves a team membership.

    A teammate in its own process is registered in its team; a solo specialist
    session is not. The import lives here so a failure to import or resolve
    counts as not registered, and rule ⑥ gives the non-lead refusal.
    """
    try:
        from shared.background_work import frame_team_and_name

        team, _name = frame_team_and_name(input_data)
        return bool(team)
    except Exception:
        return False


def evaluate_dispatch(
    tool_input: dict, input_data: dict | None = None,
) -> tuple[str, str | None, str | None]:
    """Single composition function. Returns ``(decision, reason, rule)``.

    ``input_data`` is the full hook frame when the caller has it. Its role and
    registered team membership decide rule ⑥'s refusal for a non-lead frame,
    which is checked before rule ③; without it, rule ⑥ keeps the bootstrap text.

    decision ∈ {``"ALLOW"``, ``"DENY"``, ``"WARN"``}.
    reason: human-readable explanation (None for ALLOW).
    rule: behavioral rule identifier (e.g. ``"name_required"``,
        ``"long_inline_mission"``); None for ALLOW or carve-out. Values
        describe what the rule checks.

    Cheapest-rule-first ordering with short-circuit on first non-ALLOW.
    Pure function — no stdin/stdout, no FS writes, no exceptions raised
    to caller. ALL exceptions escape to ``main()`` which routes them
    through ``_emit_load_failure_deny`` (runtime fail-closed).
    """
    if not isinstance(tool_input, dict):
        tool_input = {}

    subagent_type = tool_input.get("subagent_type", "") or ""
    # The namespaced spelling (`PACT:pact-architect`) is checked as its bare
    # stem by every rule below. The journal keeps the spelling the caller used.
    if isinstance(subagent_type, str):
        subagent_type = pact_context.strip_pact_namespace(subagent_type)
    name = tool_input.get("name", "") or ""
    prompt = tool_input.get("prompt", "") or ""
    # NOTE (#979): the spawn-arg team_name is intentionally NOT bound to a
    # local here. Claude Code v2.1.178+ ignores Agent(team_name=); the session
    # team is resolved SOLELY from the SSOT (get_team_name()) at ⑥/⑦/⑧ below,
    # so the caller arg is never used as a path component in this gate. It is
    # still recorded verbatim in the decision journal (read directly from
    # tool_input in _journal_decision) for diagnostics.

    # ① Carve-outs — sub-microsecond. SOLO_EXEMPT covers research agents
    # (general-purpose / Explore / Plan) that legitimately spawn without
    # name/team_name per pinned feedback_direct_agent_calls.md.
    if subagent_type in SOLO_EXEMPT:
        return ("ALLOW", None, None)
    # ② Non-pact-* spawns are not this gate's business — fall through.
    if not isinstance(subagent_type, str) or not subagent_type.startswith("pact-"):
        return ("ALLOW", None, None)

    # Rule ⑥'s refusals for a non-lead frame with no session team, checked
    # before ③-⑤: a frame told to fix its name, its subagent_type or the plugin
    # install would only reach this refusal. The role is tested first, so a
    # lead's path is unchanged.
    if isinstance(input_data, dict):
        role = pact_context.classify_session_role(input_data)
        if role != "lead" and not pact_context.get_team_name():
            if role == "teammate" and _resolves_a_registered_team(input_data):
                return ("DENY", _TEAMMATE_SPAWN_REFUSAL, "team_name_unavailable")
            return ("DENY", _NON_LEAD_SPAWN_REFUSAL, "team_name_unavailable")

    # ③ Required string presence on name. (AC-2 / #979: the team_name-presence
    # check was dropped — Claude Code v2.1.178+ ignores Agent(team_name=), so
    # requiring or validating the caller-supplied team_name enforces a contract
    # the platform no longer honors. name-presence + ALL of rule ④ are KEPT:
    # name validation is a real injection/reserved-token defense, and the
    # session team is resolved from the SSOT at ⑥/⑦/⑧, never from the arg, so
    # the caller team_name needs no presence/normalization handling here.)
    if not isinstance(name, str) or not name:
        return ("DENY",
                "PACT dispatch_gate: name= parameter is required for "
                "pact-* specialist spawns. See orchestrator persona §11.",
                "name_required")

    # ④ Name validation. Length cap FIRST (cheap), then NFKC normalization
    # (defends against fullwidth/lookalike unicode that would otherwise
    # pass the regex), then regex on the NORMALIZED form, then
    # reserved-token check on the normalized form.
    if len(name) > NAME_MAX_LENGTH:
        return ("DENY",
                f"PACT dispatch_gate: name length {len(name)} exceeds "
                f"limit {NAME_MAX_LENGTH}.",
                "name_too_long")
    normalized_name = unicodedata.normalize("NFKC", name)
    if not NAME_REGEX.match(normalized_name):
        return ("DENY",
                f"PACT dispatch_gate: name {name!r} must match "
                r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$ "
                "(lowercase alphanumerics, with hyphens permitted only "
                "between alphanumerics, checked after NFKC normalization).",
                "name_invalid_regex")
    if normalized_name in RESERVED_NAMES:
        return ("DENY",
                f"PACT dispatch_gate: name {name!r} is in the "
                "reserved-token set (would collide with a PACT routing "
                "literal or schema resolver type). Choose a unique "
                "role-descriptive name.",
                "name_reserved_token")

    # ⑤a Context/plugin_root resolution. With the env fallback in
    # get_plugin_root() and the UserPromptSubmit self-heal, an empty
    # plugin_root requires context-file-missing AND env-missing — when it
    # does happen, name the REAL cause (the derived context path and the
    # session_init root cause) instead of misdirecting recovery at the
    # plugin install. Caught BEFORE the agents/ stat so the two causes
    # (context unresolvable vs plugin install broken) stay separable.
    plugin_root = pact_context.get_plugin_root()
    if not plugin_root:
        return ("DENY",
                "PACT dispatch_gate: plugin_root is unavailable. "
                + (pact_context.describe_context_failure()
                   or "pact-session-context.json has an empty plugin_root "
                      "and CLAUDE_PLUGIN_ROOT is not exported."),
                "plugin_root_unavailable")
    # ⑤b Plugin agents/ presence (cheap stat). Caught BEFORE the registry
    # check so a missing plugin install gets the more actionable
    # "plugin broken" message rather than "specialist not registered".
    if not (Path(plugin_root) / "agents").is_dir():
        return ("DENY",
                "PACT dispatch_gate: plugin agents/ directory is "
                "unavailable. Plugin install may be broken; check "
                "pact-session-context.json plugin_root field.",
                "plugin_agents_missing")
    # subagent_type registered in the agent registry. Empty registry
    # (which would also trigger the plugin_agents_missing rule above) is
    # fail-closed by is_registered_pact_specialist.
    if not is_registered_pact_specialist(subagent_type):
        return ("DENY",
                f"PACT dispatch_gate: subagent_type {subagent_type!r} "
                "is not a registered PACT specialist (no matching "
                "agents/pact-*.md).",
                "specialist_not_registered")

    # ⑥ Session-team resolution from the SSOT, with empty-source fail-closed.
    # AC-1 / #979: the prior team_name-arg equality check was DROPPED. Claude
    # Code v2.1.178+ ignores Agent(team_name=), so the session team is resolved
    # SOLELY from get_team_name() (the persisted SSOT that generate_team_name
    # mints as "session-<id8>"). An equality gate against the platform-ignored
    # arg would DENY a legitimately-dispatched teammate. ⑦/⑧ below resolve
    # their reads against session_team (⑧ also against the live task store,
    # which the resolver finds), NEVER the caller arg, so the
    # spawn-arg team_name is not a path component anywhere in this gate. The
    # empty-session_team fail-closed is RETAINED because ⑦/⑧ structurally
    # depend on session_team being a non-empty path segment. A non-lead frame
    # with no session team was refused above, so this text reaches a lead or a
    # caller that passed no frame.
    session_team = pact_context.get_team_name()
    if not session_team:
        message = ("PACT dispatch_gate: session team_name is unavailable "
                   "(pact-session-context.json missing or unreadable). "
                   "Re-run /PACT:bootstrap to restore session context.")
        # Append the shared context diagnosis (non-empty only when the
        # context file is underivable/absent) so the deny names the real
        # root cause instead of leaving recovery to guesswork.
        diagnosis = pact_context.describe_context_failure()
        if diagnosis:
            message += " " + diagnosis
        return ("DENY", message, "team_name_unavailable")

    # ⑦ Name uniqueness against live team members (resolved via the SSOT
    # session team, not the platform-ignored spawn arg).
    members = _team_member_names(session_team)
    if name in members:
        return ("DENY",
                f"PACT dispatch_gate: name {name!r} is already a live "
                f"member of team {session_team!r}. Use a unique name "
                "(append a numeric suffix or role-descriptor variant); for the "
                "secretary, follow Step 2 of /PACT:bootstrap instead. "
                "If this is a fresh review dispatch, create Task A "
                "(teachback) and Task B (work) under a distinct new name "
                "first, then spawn the reviewer under that name; do not "
                "re-task the existing teammate. A verify-only re-review or "
                "reviewer-to-fixer work reuses the reviewer by SendMessage, "
                "unless you stopped it; then give its open tasks a new owner "
                "name and spawn it under that name.",
                "name_not_unique")

    # ⑧ Task assignment — TaskCreate must precede Agent spawn so the
    # teammate has work on arrival (resolved via the SSOT session team, then
    # the live task store). In a config-less session outside the cloud the
    # store can be named by the session id while the team is still
    # session-<id8>. resolve_task_dir gives another name only when
    # tasks/<session team> does not exist. That other name can be an older team
    # of a resumed session, so for a session team with a config only the folder
    # named by this session's own id counts.
    if not (has_task_assigned(session_team, name)
            or has_task_assigned(_fallback_store(session_team), name)):
        return ("DENY",
                f"PACT dispatch_gate: no Task assigned to owner={name!r} "
                f"in team {session_team!r}. Create Task A (teachback) + "
                "Task B (work) before spawn so the teammate has work on "
                "arrival.",
                "no_task_assigned")

    # ⑨ Inline-mission heuristic. Mode controlled by
    # PACT_DISPATCH_INLINE_MISSION_MODE env-var (warn|deny|shadow; default
    # warn). Shadow is a calibration mode: the rule fires the journal
    # event but returns ALLOW so first-session operators can observe
    # trigger frequency without WARN-noise.
    if (len(prompt) > PROMPT_MAX_LENGTH
            or not any(phrase in prompt for phrase in TASK_REFERENCE_PHRASES)):
        msg = (f"PACT dispatch_gate: prompt is long ({len(prompt)} "
               f"chars, threshold {PROMPT_MAX_LENGTH}) or lacks a "
               "TaskList reference. Mission belongs in the Task "
               "description, not the spawn prompt: put it in "
               "TaskCreate(description=...) and let the teammate read "
               "it via TaskList/TaskGet. See orchestrator persona §11.")
        if INLINE_MISSION_MODE == "deny":
            return ("DENY", msg, "long_inline_mission")
        if INLINE_MISSION_MODE == "shadow":
            # Journal sees the rule fired; caller treats as ALLOW (no advisory).
            return ("ALLOW", msg, "long_inline_mission")
        return ("WARN",
                msg + " Unless the Agent call returns an error, the spawn has "
                "started. Do not repeat it for the secretary; stop any other "
                "teammate by name with TaskStop before you dispatch it again.",
                "long_inline_mission")

    return ("ALLOW", None, None)


# ─── main ──────────────────────────────────────────────────────────────────

def _journal_decision(decision: str, reason: str | None, rule: str | None,
                       tool_input: dict) -> None:
    """Emit one journal event per gate decision. Best-effort sink —
    errors are swallowed so the gate's primary decision always stands.

    The ``rule`` field carries a behavioral identifier (e.g.
    ``"name_required"``, ``"long_inline_mission"``).

    REGISTERED SCHEMA: ``"dispatch_decision"`` is declared in
    shared/session_journal.py (``decision`` required; the diagnostic surface
    optional) — the former unknown-type opt-in pass-through is retired by
    design. The registration's empty-str contract is honored by OMITTING
    every absent/empty optional field here rather than writing it as None or
    "": a present-but-empty optional would be rejected at validate time and
    turn a sparse decision into a journal_emit_skipped, losing the durable
    trace the capture exists to keep. Credential redaction applied to the
    prompt fragment BEFORE the journal write so credentials never persist.
    """
    try:
        prompt = tool_input.get("prompt", "") if isinstance(tool_input, dict) else ""
        # resolved_team (additive diagnostic): the resolver-resolved live store's
        # name, next to the LITERAL Agent() team_name param kept above. The two
        # diverge exactly when the lead typed a name the platform store does not
        # key (the non-TTY session-<id8>-vs-UUID split), which is what this
        # field exists to make visible post-mortem. "" when the resolver finds
        # no live store (fail-open; never raises).
        resolved_task_dir = resolve_task_dir()
        resolved_team = resolved_task_dir.name if resolved_task_dir else ""
        # Omit-empty: only non-empty str values ride the event (see docstring).
        fields: dict = {"decision": decision}
        for key, value in (
            ("rule", rule),
            ("subagent_type",
             tool_input.get("subagent_type") if isinstance(tool_input, dict) else None),
            ("name",
             tool_input.get("name") if isinstance(tool_input, dict) else None),
            ("team_name",
             tool_input.get("team_name") if isinstance(tool_input, dict) else None),
            ("resolved_team", resolved_team),
            ("reason", reason),
            ("prompt_redacted", _redact(prompt)[:1024]),
        ):
            if isinstance(value, str) and value:
                fields[key] = value
        event = make_event("dispatch_decision", **fields)
        # Captured, not discarded: append_event_checked records a
        # journal_emit_skipped naming this type when the write does not land,
        # so a lost dispatch_decision leaves a durable trace rather than
        # vanishing.
        # ONE READER: commands/bootstrap.md has the lead read which came last: a
        # spawn of the secretary (ALLOW, WARN, or DENY with rule
        # name_not_unique), or a session start, a refresh or a team stop. It
        # greps one line for `v`, `type`, `decision`, `rule` right after it,
        # then `subagent_type` and `name` right after it, so keep that order. No hook or script
        # reads this event.
        append_event_checked(event, "dispatch_decision")
    except Exception:
        # Journal is best-effort; gate decision stands regardless.
        pass


# Deny rules whose root cause can be a stale-team/store mismatch after a
# Claude Code restart/fork (the persisted team_name/session_id diverge from
# the live platform team, so this gate resolves an orphaned task store while
# Task* tools write the live one). Both surface as misleading denials —
# ``team_name_unavailable`` (rule ⑥) and ``no_task_assigned`` (rule ⑧) — that
# never name the real cause. Other deny rules (name validation, plugin-install,
# registry) are NOT restart-symptoms, so they are deliberately excluded: a
# stale-session note on them would misdirect recovery. Rule ⑥'s refusals for a
# non-lead frame are not restart symptoms either, so the composer returns both
# verbatim.
_STALE_DIAGNOSABLE_RULES = frozenset({"team_name_unavailable", "no_task_assigned"})

# Actionable re-align guidance appended after the shared detector's stale-block
# warning. The detector names the live-vs-recorded session_id mismatch; this
# adds the dispatch-specific recovery (the gate read a different task store
# than the live session's).
#
# The remedy is the MEASURED manual repoint, not a bootstrap pointer: the
# bootstrap ritual does NOT rewrite these records, so a pointer there sends
# the operator to a ritual that changes nothing for this denial.
_STALE_REALIGN_HINT = (
    " This dispatch denial is likely a STALE-TEAM/STORE MISMATCH, not a "
    "genuinely missing task: after a Claude Code restart/fork the platform "
    "minted a new team for the live session while PACT's persisted team_name "
    "went stale, so this gate read an orphaned task store. Working recovery "
    "(measured): edit pact-session-context.json in the OLD session's "
    "directory (the one named for the OLD session id) and set team_name to "
    "the LIVE team (the newest teams/session-*/config.json under your "
    "Claude config dir); leave session_id and the session journal dir "
    "untouched (journal continuity), then re-dispatch."
)


def _augment_deny_with_stale_diagnosis(
    rule: str | None, message: str, input_data: dict,
) -> str:
    """Return ``message`` augmented with a stale-team/store self-diagnosis when
    a restart-induced session mismatch is detected, else ``message`` UNCHANGED.

    MESSAGE-ONLY: this never alters the gate DECISION — it is called only after
    ``evaluate_dispatch`` has already returned DENY, and only rewrites the
    user-facing ``permissionDecisionReason`` text. The deny still fires on
    exactly the same inputs.

    NEVER RAISES (the single named place the detection call is wrapped — this
    is NEW code on a path that runs in EVERY consumer session). Any exception
    from the detector (unreadable/absent CLAUDE.md, missing keys, a tmux frame
    with no recorded block, an import-time surprise) falls back to the ORIGINAL
    ``message``. A thrown exception must NEVER break dispatch; a self-diagnosis
    is strictly a nicety on top of the already-correct deny.

    Gating:
      * Only the restart-symptom rules in ``_STALE_DIAGNOSABLE_RULES`` are
        augmented; other deny rules are returned verbatim (a stale-session note
        on a name-validation deny would misdirect recovery).
      * UN-GATED from the bootstrap-marker fast path: detection runs regardless
        of marker presence. On a restart the marker can be present but stamped
        for the STALE team, so a marker-gated check would miss exactly the case
        this diagnoses.
      * When the shared detector returns None (no mismatch — the healthy case,
        or CLAUDE.md absent as in worktrees), THIS FUNCTION returns the
        ORIGINAL message unchanged. The augmentation is purely additive on a
        detected mismatch.

    SCOPE OF THAT LAST CLAIM: it describes THIS FUNCTION's return value, NOT
    the text the gate finally emits. ``_compose_deny_diagnosis`` reads an
    unchanged return as "the incumbent did not fire" and may then append the
    rule-⑧ cause enumeration. So on ``no_task_assigned`` the emitted deny can
    carry appended text even though this function preserved the message
    verbatim. The contract here is unchanged; only its consumer is new.
    """
    try:
        if rule not in _STALE_DIAGNOSABLE_RULES:
            return message
        if not isinstance(input_data, dict):
            return message
        stale_block = detect_stale_session_block(input_data)
        if not stale_block:
            return message
        return message + stale_block + _STALE_REALIGN_HINT
    except Exception:
        # Fail-safe: any error in the diagnosis path → original deny message.
        # The deny itself is unaffected; only the optional self-diagnosis is
        # dropped. NEVER re-raise out of the dispatch path.
        return message


# Appended to the rule-⑧ deny when no stale-team mismatch was detected.
#
# Rule ⑧ fires whenever no task with this owner is OBSERVED, and that is
# already a conflated signal: an unreadable store, a symlink escape, an unsafe
# team name and an I/O error all look identical to an empty store from inside
# this gate. So the text ENUMERATES the known causes and hands the reader a
# check they can run themselves, rather than asserting a cause this gate has no
# way to determine. The framing is deliberately OBSERVATION, not existence.
#
# ACTION-FIRST ordering: the check and the pointer come before the cause list,
# so anything downstream that truncates leaves the actionable part intact.
#
# The branch arms NARROW, they do not CLOSE. "All four present" eliminates
# cause (3) and claims nothing further, because the four causes below are the
# KNOWN ones rather than a proven-exhaustive set. Naming the complement ("you
# are in case (1), (2) or (4)") would send a reader outside that set to chase
# three wrong causes, which is the very defect this text exists to fix.
#
# Cause (1) is worded to COVER the store-clearing case rather than leaving it
# uncovered, and the earlier "creation was genuinely skipped" is exactly what
# it must not say. The task store is periodically cleared, so a task can be
# created and then vanish before the spawn is evaluated — leaving a readable,
# correctly-resolved, genuinely-empty store, which reads as none of (1)-(4).
# The remedy for that reader is already (1)'s remedy, so the fix is to widen
# (1)'s DESCRIPTION, not to add a fifth entry. Wording it as an assertion that
# creation never happened would invite the one reader who KNOWS they created
# the task to dismiss the only cause whose action would have helped them.
#
# Stated as the OBSERVABLE ("created and since cleared") rather than by naming
# the clearing mechanism: that mechanism is undocumented and its trigger is
# unknown, so naming it here would present an internal as a stable interface.
#
# The self-check is POSITIVE-ONLY, and that is load-bearing. A permissions
# error PROVES cause (4); listing the store successfully proves NOTHING —
# ``ls`` follows symlinks and validates no containment, while this gate's
# iterator refuses a symlink escape, so a team dir symlinked outside the tasks
# root makes this gate deny while ``ls`` lists fine. A negative arm would
# therefore report "not case (4)" in precisely the case that IS (4). A cue that
# NARROWS is admissible; an assertion that ELIMINATES is not.
#
# The remedy for cause (3) is a pointer, never an inlined setting.
#
# The remedy for cause (2) is the MEASURED manual repoint, not a bootstrap
# pointer: the bootstrap ritual does NOT rewrite the persisted team records,
# so the earlier pointer ("Completing the bootstrap ritual rewrites those
# records.") sent that operator to a ritual that changed nothing.
#
# That pointer is an ABSOLUTE URL rather than a section name, and ONE ground
# carries the two halves. The README shipped INSIDE the plugin package does
# not contain that section — it lives in the repository README — so a reader
# searching their local copy for a quoted section title finds nothing, which
# is worse than no pointer at all. The shipped README links this exact URL
# once (measured 2026-08-18 as full-URL occurrences in pact-plugin/README.md,
# the file marketplace.json packages), so this follows an established
# convention rather than inventing one.
# Do NOT "simplify" this back to a section name.
#
# THE OPENING QUALIFIER IS LOAD-BEARING, not throat-clearing. The rule-⑧ base
# message ends with an unhedged imperative — create the teachback task and the
# work task — and that instruction is CORRECT only under cause (1). Under (2)
# the tasks land in a store this gate does not read, under (3) they cannot be
# created at all, and under (4) they cannot be read back; in every one of
# those an operator who acts on the first sentence burns a cycle and gets a
# byte-identical denial. The base message CANNOT be edited (the journalled
# reason is pinned byte-identical to base), so the qualification has to live
# here — and it has to REACH BACK and name that instruction explicitly. A
# general hedge about observation-versus-existence does not do that, because
# by the time it registers the reader has already acted on the imperative.
_CAUSE_ENUMERATION = (
    "\n\n"
    "DIAGNOSIS — this gate did not OBSERVE a task assigned to this owner.\n"
    "That is not the same as one not existing.\n"
    "\n"
    "The instruction above resolves cause (1) ONLY. Under (2), (3) and (4)\n"
    "creating the tasks changes nothing and this denial repeats unchanged,\n"
    "so identify the cause before acting on that instruction.\n"
    "\n"
    "TO NARROW IT DOWN, confirm all four task tools are available to you:\n"
    "    ToolSearch \"select:TaskCreate,TaskUpdate,TaskList,TaskGet\"\n"
    "  Any missing      -> case (3) below. For the setting that restores\n"
    "                      them, see\n"
    "                      https://github.com/Synaptic-Labs-AI/PACT-Plugin#if-specialist-agents-will-not-spawn\n"
    "  All four present -> not case (3). That rules out one cause, not the rest.\n"
    "If listing the task store reports a PERMISSIONS ERROR, you are in case (4).\n"
    "\n"
    "KNOWN CAUSES:\n"
    " (1) No task exists for this owner — never created, or created and since\n"
    "     cleared. Create the teachback task + the work task, then re-dispatch.\n"
    " (2) This session's recorded team no longer matches the live one, so this\n"
    "     gate reads a different task store than the one the task tools write.\n"
    "     Recovery: set team_name in the OLD session's pact-session-context.json\n"
    "     to the LIVE team (the newest teams/session-*/config.json), leaving\n"
    "     session_id and the journal dir untouched (journal continuity), then\n"
    "     re-dispatch.\n"
    " (3) The task-management tools are not available in this session at all.\n"
    "     They can be withheld by a server-controlled feature gate keyed on the\n"
    "     session's model — in which case (1) cannot be satisfied, because the\n"
    "     tool needed to create the task is itself absent.\n"
    " (4) The task store could not be READ — a permissions error, a relocated\n"
    "     or unreadable store directory, or an I/O fault. This gate cannot\n"
    "     distinguish an unreadable store from an empty one.\n"
)


# Fail-closed fallback for a violated precondition. Every DENY path in
# ``evaluate_dispatch`` supplies a real message (11 of 11, verified by
# enumeration), so this is UNREACHABLE today. It exists because the failure
# DIRECTION of the alternative is wrong, not because the case is expected.
#
# Without it, a non-str ``message`` makes the concatenation below raise
# TypeError — and the composer runs OUTSIDE the ``try`` that guards
# ``evaluate_dispatch``, so nothing catches it. The hook would exit 1, and a
# nonzero-non-2 exit is NON-BLOCKING: the tool call proceeds. A gate whose
# entire job is to refuse would silently become a pass-through, which is the
# one direction it must never fail in.
#
# Returning a string instead keeps the deny intact: ``main()`` derives exit 2
# from the DECISION, never from this text. The text is deliberately a real
# sentence rather than an empty string — ``reason or ""`` would trade a crash
# for a blank denial, which fails closed but tells the operator nothing.
_MISSING_DENY_REASON = (
    "PACT dispatch_gate: dispatch DENIED, but the gate produced no reason "
    "text. That is an internal defect in the gate itself, not a problem with "
    "the dispatch. The denial stands."
)


def _compose_deny_diagnosis(
    rule: str | None, message: str | None, input_data: dict,
) -> str:
    """Return the user-facing deny text: either rule-⑥ non-lead refusal
    verbatim, ELSE the incumbent stale-team diagnosis if it fired, ELSE on
    rule ⑧ the team-alignment diagnosis (only when the session team's config
    is absent) followed by the cause enumeration, ELSE ``message`` unchanged.

    A-xor-B BY CONSTRUCTION — the two blocks are mutually exclusive, and the
    precedence lives HERE, in one dispatcher, rather than as a call-order
    agreement between two sites in ``main()``. An ordering convention has no
    mechanism to survive the next edit of ``main()``; this does.

    The incumbent wins because SPECIFIC EVIDENCE BEATS A GENERIC LIST: once the
    detector has actually identified the mismatch, appending a four-cause "it
    could be any of these" block would degrade a precise diagnosis into a vague
    one.

    NEVER RAISES. Its OWN BODY does no I/O and is a pure function of its
    arguments — one string comparison and one concatenation.

    IT IS NOT I/O-FREE OVERALL, and the distinction is load-bearing. It
    delegates to ``_augment_deny_with_stale_diagnosis``, which calls
    ``detect_stale_session_block``, which reads ``CLAUDE_PROJECT_DIR`` and
    performs ``Path.exists()`` + ``Path.read_text()`` against the project
    CLAUDE.md. The return value therefore depends on disk contents, not on the
    arguments alone.

    On rule ⑧ it also calls ``_team_alignment_diagnosis``: one ``exists()``
    on the session team's config and, only when that config is absent,
    ``describe_team_alignment``. That lists ``teams/``, reads one
    ``config.json`` per team dir, and reads this session's journal: once for
    the team-activity witness and again for each candidate whose lead ran in
    this project. Each read is of a file that already exists and nothing
    raises out of it, so it cannot become a fail-open hang; a long journal
    makes the deny slower, not open. Writing "no I/O" here
    would be false, and would invite a future author to relocate this call
    somewhere a read is unsafe.

    It is called strictly AFTER ``_journal_decision`` has recorded the
    canonical reason, so the journal keeps the un-augmented text regardless of
    what this returns.

    GRACEFUL DEGRADATION, and note it is RULE-SCOPED. The incumbent is itself
    never-raises and returns ``message`` unchanged on any internal failure,
    which is indistinguishable here from "no mismatch detected". On
    ``no_task_assigned`` a detector failure therefore falls through to the
    enumeration — A's failure degrades INTO B rather than into silence.

    On ``team_name_unavailable`` — the OTHER member of
    ``_STALE_DIAGNOSABLE_RULES`` — there is no B, so the same failure degrades
    into silence, and that is CORRECT: the un-augmented deny is the right
    output there. Do not read this as a general property of the composer and
    do not extend the enumeration to that rule to make it one.

    Note the ``augmented != message`` test infers "the incumbent fired" from a
    VALUE DIFFERENCE rather than from a flag the incumbent sets. That is sound
    only because the incumbent's fire path is append-only with a non-empty
    suffix, so a fired call is always strictly longer. If that ever stops
    holding, this must become an explicit fired-signal rather than a smarter
    comparison.

    TOTAL over its argument types: a non-str ``message`` returns the fail-closed
    fallback rather than raising. See ``_MISSING_DENY_REASON`` for why the
    annotation alone is not sufficient here — an unenforced precondition on
    this particular function fails OPEN.
    """
    if not isinstance(message, str):
        return _MISSING_DENY_REASON
    if message in (_TEAMMATE_SPAWN_REFUSAL, _NON_LEAD_SPAWN_REFUSAL):
        return message

    augmented = _augment_deny_with_stale_diagnosis(rule, message, input_data)
    if augmented != message:
        return augmented
    if rule == "no_task_assigned":
        return message + _team_alignment_diagnosis() + _CAUSE_ENUMERATION
    return message


def _team_alignment_diagnosis() -> str:
    """A paragraph naming why the session's team is in doubt, for the rule ⑧
    deny, or ``""``.

    Empty unless ``teams/<session team>/config.json`` is absent, and empty
    for a cloud session's team in use, which never has one. Otherwise it is
    the shared describer's text (the recorded team, each live candidate with
    its verdict, and what to do), or a bare statement that the config is
    absent when the describer has nothing to explain. Never raises: ``""``
    on any error.
    """
    try:
        team = pact_context.get_team_name()
        if not team:
            return ""
        if (get_claude_config_dir() / "teams" / team / "config.json").exists():
            return ""
        detail = pact_context.describe_team_alignment().text
        if not detail and pact_context.is_used_cloud_team(team):
            return ""
        return "\n\n" + (detail or f"`teams/{team}/config.json` is absent.")
    except Exception:
        return ""


def _record_roster_spawn(decision: str, tool_input: dict, input_data: dict) -> None:
    """Cloud only: append the roster record for this spawn.

    Best-effort sink, like ``_journal_decision``: it runs after the decision
    is made and journaled, writes only to the roster file, and swallows every
    error, so it can change neither the decision nor any emitted byte.

    - The LEAD's frame: an ``intent`` (tool_use_id, name, type), only when the
      decision is not DENY (a refused spawn must leave no intent that the
      owner-to-type exemption lookup could read) and the call carries a usable
      ``name``. The type is stored in the spelling the lead used.
    - A NON-lead frame with an a<16hex> ``agent_id`` (a nested spawn): a
      ``foreign`` record (tool_use_id, the spawner's id, type), whatever the
      decision. It names nobody; it tells roster_writer's type join that the
      next same-type SubagentStart is not a lead spawn.

    Nothing is written when the team has a config.json
    (``cloud_roster.applies``). See shared/cloud_roster.py and
    docs/architecture/cloud-roster.md §3.3.
    """
    try:
        tool_use_id = input_data.get("tool_use_id")
        agent_type = tool_input.get("subagent_type")
        if not (isinstance(tool_use_id, str)
                and cloud_roster.TOOL_USE_ID.fullmatch(tool_use_id)
                and isinstance(agent_type, str)
                and cloud_roster.TYPE_VALUE.fullmatch(agent_type)):
            return
        if pact_context.is_lead(input_data):
            name = subagent_meta.valid_name(tool_input.get("name"))
            if decision == "DENY" or name is None:
                return
            record = {"k": cloud_roster.KIND_INTENT, "tu": tool_use_id,
                      "name": name, "type": agent_type}
        else:
            spawner = subagent_meta.subagent_launcher_id(input_data)
            if not spawner:
                return
            record = {"k": cloud_roster.KIND_FOREIGN, "tu": tool_use_id,
                      "aid": spawner, "type": agent_type}
        team = pact_context.get_team_name()
        if cloud_roster.applies(team):
            cloud_roster.append_record(team, record)
    except Exception:
        # Best-effort; the gate decision and output stand regardless.
        pass


def main() -> None:
    try:
        input_data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError, RecursionError):
        # Malformed stdin → fail-OPEN (input-side failure is the harness's
        # domain; cannot DENY meaningfully without parsed input). Mirrors
        # bootstrap_gate.py and the other PreToolUse gates.
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    if not isinstance(input_data, dict):
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    tool_name = input_data.get("tool_name", "")
    if tool_name != "Agent":
        # Hook is registered under matcher='Agent' but defensive belt: if
        # something else routes here, no-op rather than misclassify.
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)

    pact_context.init(input_data)
    tool_input = input_data.get("tool_input", {}) or {}

    try:
        decision, reason, rule = evaluate_dispatch(tool_input, input_data)
    except Exception as e:
        # Runtime fail-closed: a runtime exception in the rule logic is
        # the same defect class as #658 — must DENY, must include
        # hookEventName.
        _emit_load_failure_deny("runtime", e)

    _journal_decision(decision, reason, rule, tool_input)
    _record_roster_spawn(decision, tool_input, input_data)

    if decision == "ALLOW":
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)
    if decision == "DENY":
        # MESSAGE-ONLY self-diagnosis: either the stale-team/store mismatch
        # explanation (when detected) or, on rule ⑧, the cause enumeration —
        # never both, per the A-xor-B precedence inside the composer.
        # Journaling above recorded the canonical (un-augmented) reason; this
        # augments ONLY the user-facing message and never the decision. The
        # composer is never-raises — on any error the original reason stands.
        deny_message = _compose_deny_diagnosis(rule, reason, input_data)
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": deny_message,
            }
        }))
        sys.exit(2)
    # WARN: emit additionalContext, exit 0 (advisory; per architect §7(a)
    # the empirical injection-vs-silent-drop is validated post-merge).
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": reason,
        }
    }))
    sys.exit(0)


if __name__ == "__main__":
    main()
