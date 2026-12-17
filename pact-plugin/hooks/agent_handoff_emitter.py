#!/usr/bin/env python3
"""
Location: pact-plugin/hooks/agent_handoff_emitter.py
Summary: TaskCompleted hook — pure journal-writer for agent_handoff events.
Used by: hooks.json TaskCompleted registration.

Responsibilities:
- On TaskCompleted, write a single agent_handoff event to the session
  journal, keyed by (team_name, task_id, occupant) for idempotent
  emission, where occupant = hash(agent + subject) (see
  shared/agent_handoff_marker.py — the SSOT shared with the #869 lead-side
  emit in task_lifecycle_gate.py).
- Bypass non-agent completions (no owner + no platform teammate_name) and
  signal-type tasks (metadata.type in ("blocker", "algedonic")).

NOT responsible for:
- HANDOFF metadata validation (no blocking, no stderr prompts).
- Stall / nag detection (not this hook's responsibility).

Emission invariant: write ONE event for each distinct handoff content, iff
((1a) hook_event_name == "TaskCompleted" in stdin
      OR
 (1b) (fallback) disk-read task status == "completed")
AND
(2)  task_metadata.get("handoff") is truthy
AND
(2b) the frame is not an in-process teammate frame (a non-blank, non-lead
     agent_type that passes pact_context.is_canonical_journal_frame) on an
     OWNED task in a resolved task store; those defer to the lead-side emit
     at the real completion,
     because TaskCompleted also fires at an in-process teammate's turn end. A
     frame with no agent_type and an unowned task keep this emit: the
     lead-side emit needs an owner
AND
(3)  the sidecar marker for this (team, task_id, occupant, handoff content)
     does not yet exist. The CONTENT term is what makes a post-completion
     HANDOFF revision emit again rather than be suppressed.

Deferral when the session context is not persisted: if the session context
file is absent or unusable, the hook cannot resolve the task store or the
journal. The check is get_journal_path() == "", which means "no session
context": in production it is "" exactly when pact_context.get_session_dir()
is, and it is the name existing test harnesses patch to model a writable
process. It writes no journal row and claims NO emitted-marker. It prints
one stderr line,
  PACT handoff emit deferred: reason=<session_context_missing|session_context_no_project_dir> frame=<lead|teammate> source=agent_handoff_emitter task_id=<id>
where reason is session_context_missing with no usable context file and
session_context_no_project_dir when the file loaded with a blank project_dir.
It prints nothing in two frames, or for a teachback task:
- an is_lead frame (a lead started with --agent): its completion passes
  through task_lifecycle_gate._emit_lead_side_agent_handoff, which checks
  eligibility, prints the same line and writes the one handoff_emit_deferred
  failure-log entry;
- frame=unknown, which stdin does not identify as a PACT session: a non-PACT
  agent_type (Explore, general-purpose) with no teammate_name, or no
  agent_type, no team whose leadSessionId is this session and no
  teammate_name, such as a lead started without --agent before its team
  config exists;
- a teachback task (its task_subject is a teachback subject), which never
  carries a row.
Every other frame prints: frame=teammate for a non-lead agent_type that
names a PACT specialist (a separate-process teammate or a PACT Agent-tool
subagent) or a frame with a teammate_name (an in-process teammate, whose
agent_type is its member name), and frame=lead for a lead started without
--agent that the team config names. The emitter writes NO failure-log
entry: it cannot read the task, so it cannot tell whether a row would have
been written. The payload has no owner or metadata, so a task with no
HANDOFF prints too.
The platform can fire TaskCompleted more than once for one task: an
in-process teammate's task fires in the teammate's own frame at each of its
turn ends. Each fire writes its own line. Group lines by task_id: repeats
for one task are one event, not several losses. A frame=teammate line alone
does not show a lost row: a separate-process teammate's row is journaled by
the lead-side emit, and a turn end is not a completion. A row is missing
only when the task is completed and has none. For a teammate that completes
its own task with no context, this line is the only report: the lead-side
emit is silent outside an is_lead frame.
It exits 0 with suppressOutput. For a lead frame or a frame with no
agent_type, re-dispatching TaskCompleted after the context is persisted emits
exactly once (the marker is content-keyed and was never claimed). A
re-dispatch from an in-process teammate or Agent-tool subagent frame on an
owned task is skipped and writes no row: the lead-side emit already ran at
the completing TaskUpdate and does not run again, so that teammate recovers
by re-writing metadata.handoff once the context exists. A HANDOFF on an
owned task that is never completed gets no row from an in-process teammate or
Agent-tool subagent frame. An unowned task, a frame with no team config, or a
task read with no resolved task store still gets a row at that frame's
TaskCompleted fire.

The transition signal is `hook_event_name`. The disk-status read is a
fallback only — used when stdin lacks `hook_event_name`. The disk-state
read cannot serve as the primary transition signal because the platform's
persistence of `status="completed"` to disk is asynchronous relative to
the hook fire.

The handoff-presence gate suppresses fires that arrive before
`metadata.handoff` is stored on disk. Metadata-only TaskUpdates
(briefing flags, intentional_wait toggles, claim flags) skip marker
creation; only the fire with `metadata.handoff` populated claims the
marker and writes the journal entry.

Idempotency: sidecar O_EXCL marker at
~/.claude/teams/{team}/.agent_handoff_emitted/{task_id}-{occupant}-{content}.
The platform's Stop flow dispatches TaskCompleted on every matching owner,
and the marker deduplicates these so the journal records one entry for each
distinct (team, task_id, occupant, handoff content). Occupant-identity
keying (vs. the prior bare {task_id}) fixes the #887 stale-marker collision
on team-name reuse. The CONTENT term carries a post-completion HANDOFF
revision that the occupant-only key suppressed. The marker
machinery lives in shared/agent_handoff_marker.py (SSOT shared with
task_lifecycle_gate.py's #869 lead-side emit).

# livelock-safe: journal-writer; its only emission sinks are the stderr
# diagnostic lines pinned by identity in the livelock guard. Writes at most
# one agent_handoff event per (team, task_id, occupant) via an O_EXCL
# sidecar marker gated on (a) hook_event_name OR disk-status, (b)
# handoff-presence in task_metadata, and exits 0 suppressOutput on every
# code path. Does NOT consume intentional_wait, does NOT emit systemMessage,
# and does NOT block completion. stderr: at most one diagnostic line per fire,
# on a terminal path (fallback fields, mixed-store suppression, or a
# no-context deferral); exit 0, not shown to the agent.

Input: JSON from stdin with task_id, task_subject, task_description,
       teammate_name, team_name, agent_type, session_id (TaskCompleted
       schema).
Output: {"suppressOutput": true} on every path; exit 0.
"""

from __future__ import annotations

import json
import os
import sys

import shared.pact_context as pact_context
from shared.agent_handoff_marker import (
    NO_SUBJECT_SENTINEL,
    emit_side_subject,
    handoff_already_emitted,
    handoff_content_key,
    handoff_unclaim,
    is_signal_task,
    journal_task_id,
    occupant_hash,
    report_safe,
    task_id_is_missing,
)
from shared.frame_role import FRAME_UNKNOWN, classify_frame, deferral_line
from shared.session_journal import append_event, get_journal_path, make_event
from shared.task_metadata_snapshot import emit_task_metadata_snapshot
from shared.task_utils import (
    is_teachback_subject,
    read_task_json,
    resolve_task_dir,
    task_dir_for,
)

# Suppress false "hook error" display in Claude Code UI on bare exit paths.
_SUPPRESS_OUTPUT = json.dumps({"suppressOutput": True})


def main() -> None:
    # Outer catch-all preserves the exit-0 suppressOutput contract (see
    # docstring) against any unexpected exception (malformed task.json
    # with non-dict metadata, import-time race, filesystem errors past
    # the inner guards). The bare `except Exception` is deliberate —
    # livelock-safety via the "exits 0 on every code path" invariant
    # outweighs observability for unexpected errors here. Callers of this
    # hook (Claude Code's TaskCompleted dispatch) treat nonzero exit as a
    # hook-error UI surface; nonzero exit would produce the livelock-capable
    # failure class: TeammateIdle/TaskCompleted/Stop hooks emitting
    # systemMessage or error output on every event dispatch until the
    # owner task resolves — which the categorical standard forbids.
    try:
        try:
            input_data = json.load(sys.stdin)
        except (json.JSONDecodeError, RecursionError):
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)

        # Type-guard: a non-dict stdin payload (JSON array, string, number,
        # null) would crash the subsequent `.get(...)` calls and violate
        # the exit-0 invariant. Cross-hook pattern follow-up tracked
        # separately.
        if not isinstance(input_data, dict):
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)

        pact_context.init(input_data)

        # No persisted session context: nothing below can resolve the task
        # store or the journal, so the fire would exit silently at the owner
        # or handoff gate. get_journal_path() == "" MEANS "no session
        # context": it is "" exactly when get_session_dir() is, and it is the
        # name existing harnesses patch to model a writable process. Record why
        # and DEFER. No marker is claimed, so a later fire with context (the
        # lead-side emit, or a host re-dispatch) emits exactly once. Stay
        # silent in an is_lead frame: the lead-side emit reports that same
        # completion after checking eligibility. Print in every other frame,
        # because outside an is_lead frame the lead-side emit is silent, so a
        # teammate self-completion has no other report. A frame classified
        # unknown is not identified by stdin as a PACT session (a non-PACT
        # Agent-tool subagent such as Explore, or a lead started without
        # --agent before its team config exists) and stays silent. No
        # failure-log entry here: the task is unreadable, so eligibility is
        # unknown; the lead-side emit, which checks it first, writes the entry.
        # This is also the #917 marker-claim precondition: it runs before
        # handoff_already_emitted, so a fire with no journal never claims the
        # O_EXCL marker. A journal that resolves but fails to write is handled by
        # the compensating unclaim after append_event. Do not add a second
        # get_journal_path() check before the claim: the context is cached per
        # process, so it would test the same value and could never fire.
        # F3 twin: task_lifecycle_gate._emit_lead_side_agent_handoff.
        if not get_journal_path():
            frame = classify_frame(input_data)
            raw_id = input_data.get("task_id")
            # The payload's only eligibility signal is the subject: no owner,
            # no metadata, and no disk read on this path.
            subject_value = input_data.get("task_subject")
            if (
                frame != FRAME_UNKNOWN
                and not pact_context.is_lead(input_data)
                and not (
                    isinstance(subject_value, str)
                    and is_teachback_subject(subject_value)
                )
            ):
                try:
                    print(
                        deferral_line("agent_handoff_emitter", frame, raw_id),
                        file=sys.stderr,
                    )
                except Exception:
                    pass
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)

        # Fallback substitution attempts preservation of the agent_handoff
        # event when the platform omits required fields: the journal schema
        # rejects empty strings on str-typed required fields, so if task_id
        # or task_subject is missing we substitute sentinels. Note asymmetry:
        # a missing task_subject still emits (status gate reads the real
        # task.json via raw_task_id), but a missing task_id falls through
        # to read_task_json("unknown", team_name) → {} → status gate exits
        # early. "Preservation" is best-effort, not guaranteed.
        # The "MISSING required field(s)" stderr warning fires below, only
        # after all bypass gates clear and a journal write is actually
        # attempted — silencing the noise on signal-task / handoff-absent /
        # no-owner paths that suppress emission anyway.
        raw_task_id = input_data.get("task_id")
        raw_task_subject = input_data.get("task_subject")
        task_id_was_missing = task_id_is_missing(raw_task_id)
        # #917 R2 (validate-before-claim): treat a WHITESPACE-only subject as
        # missing, not just a falsy one. The journal schema rejects empty /
        # whitespace-only str fields (session_journal._validate_event_schema),
        # so a "   " subject would pass this bare-falsy check, claim the O_EXCL
        # marker, then FAIL append_event — the claim-without-write poison the
        # no-context deferral only NARROWED. Substituting the sentinel here makes
        # the subject deterministically schema-valid before the claim.
        # THE SUBSTITUTION IS THE SHARED HELPER, not a local copy. It is
        # STRICT: any value that is not a non-empty stripped STRING becomes
        # the sentinel. That covers the non-str case the old local test let
        # through — a non-str subject passed it, then FAILED the journal
        # schema after the marker was claimed, and the event was LOST. The
        # same helper is called by the lead-side emit and by the harvest's
        # disk identity, so the three cannot drift.
        task_subject_was_missing = not (
            isinstance(raw_task_subject, str) and raw_task_subject.strip()
        )
        task_subject = emit_side_subject(raw_task_subject)

        # task_id (from stdin) is sanitized for the two filesystem sinks it
        # feeds: read_task_json for the status read, and the marker join inside
        # shared.agent_handoff_marker.already_emitted for the O_EXCL dedup
        # marker. team_name is NOT sanitized here: it is the RESOLVER-resolved
        # live store's dir name (resolve_task_dir validates + case-folds every
        # candidate and fails closed on an ambiguous substrate, so the name is
        # path-safe and store-correct by construction — the raw
        # `get_pact_context().get("team_name", "")` read it replaces addressed
        # tasks/session-<id8>/ while the store lived under the full session
        # UUID on config-less substrates, silently losing the HANDOFF emit).
        # All emit paths derive the name the SAME way (the lead-side twin in
        # task_lifecycle_gate resolves through the same seam), so they still
        # converge on one O_EXCL marker key by construction. The deprecated
        # stdin `team_name` read is dropped (a teammate-frame stdin value could
        # diverge from the SSOT and split the marker dir).
        task_id = journal_task_id(raw_task_id)
        # No live store (or an ambiguous both-disagree substrate) -> "" and
        # CONTINUE, exactly as the pre-migration reject-to-empty flow did: the
        # downstream read then misses naturally and the status gate suppresses,
        # while a caller-patched read still reaches the emit-without-marker
        # fail-open (#24 handoff-preservation bias). Exiting HERE would diverge
        # from the lead-side twin (b2), which also continues on an empty name —
        # the two paths must converge on ONE outcome per substrate.
        resolved_task_dir = resolve_task_dir()
        team_name = resolved_task_dir.name if resolved_task_dir else ""

        # A NAMED store reads only its own directory: a file at the bare tasks
        # base is not this store's task and must never be journaled under
        # this store's `team`. With no resolved name, the default read stays.
        task_data = read_task_json(
            task_id, team_name, base_fallback=not team_name
        )

        # Owner field (set at dispatch) is the authoritative "agent completed
        # this task" signal. Platform-provided teammate_name is fallback for
        # tasks without an owner (e.g. direct Agent dispatches).
        # #917 R2 (validate-before-claim): a WHITESPACE-only owner is not a valid
        # agent name — it fails the journal's non-empty-str `agent` schema
        # (session_journal._validate_event_schema) and would claim the O_EXCL
        # marker then fail append_event (the claim-without-write poison the
        # no-context deferral only narrowed). Treat it as ABSENT so the stdin
        # teammate_name fallback can still preserve the handoff; suppress only
        # when NEITHER source yields a non-whitespace name.
        # This owner fallback is RECORDED IN PROSE by the harvest, at Step 3
        # of skills/pact-handoff-harvest/SKILL.md, as the one substitution it
        # CANNOT reproduce (the platform teammate_name is not in the task
        # record), which is why the harvest routes such a task to its
        # identity-mismatch report. Do not change this fallback without the
        # paired SKILL.md edit: removing it would make that report unreachable
        # while the skill continues to tell a reader to expect it.
        owner_value = task_data.get("owner")
        if isinstance(owner_value, str) and not owner_value.strip():
            owner_value = None
        teammate_name = owner_value or input_data.get("teammate_name")
        if not teammate_name or not str(teammate_name).strip():
            # Non-agent completion (feature/infra task) OR no valid (non-
            # whitespace) agent name from either source — no HANDOFF to persist.
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)

        # Transition signal: `hook_event_name == "TaskCompleted"` is the
        # primary signal; the disk-status check is a fallback used only
        # when stdin omits `hook_event_name`.
        #
        # See pact-plugin/hooks/shared/HOOK_INPUT_CONVENTIONS.md for the
        # routing convention (string-literal compare; never used as a path
        # component; fail-closed on non-string values).
        #
        # DO NOT DELETE the fallback branch — forward-compat path for
        # platforms that omit `hook_event_name`. It is pinned by
        # TestStatusFallbackGate (TestProductionShapeMetadataOnly
        # exercises the production-shape path).
        hook_event = input_data.get("hook_event_name", "")
        # Comparison with the string literal fail-closes on non-string
        # values; do not cast or trim. A non-string `hook_event` (None,
        # int, bool) compares unequal to "TaskCompleted" and falls through
        # to the disk-status fallback.
        if hook_event != "TaskCompleted":  # Invariant (1a) primary check
            if task_data.get("status") != "completed":  # Invariant (1b) fallback
                print(_SUPPRESS_OUTPUT)
                sys.exit(0)

        # TEAM-UNCERTAINTY GUARD (b1 only). Suppress ONLY on two independent,
        # provable signals, because no single source is trustworthy for "the
        # session's own team": the persisted context is what goes stale in
        # this failure, and the resolver cannot see the platform's claim.
        #   1. the payload's stdin team_name names an EXISTING task store (the
        #      LIVE-CLAIM GATE), the resolved store name is non-empty, and the
        #      two address DIFFERENT stores — compared by STORE IDENTITY, not
        #      by the raw strings, because task_dir_for strips surrounding
        #      whitespace before joining and two spellings can name one store;
        #   2. the resolved store's record carries a non-empty subject that
        #      DIFFERS from the payload's task_subject.
        # Both together prove the content read (owner, handoff) belongs to a
        # DIFFERENT task: subject from the payload, content from the store.
        #
        # THE LIVE-CLAIM GATE, and why signal 1 needs it: on the non-TTY
        # substrate stdin carries the deprecated inert SHORT_NAME while the
        # resolver correctly lands on the FULL_UUID store. Comparing an inert
        # legacy value against a real store name fires on EVERY emit, and with
        # a differing subject it suppresses a legitimate write. A stdin value
        # is an independent claim only when a store of that name exists.
        #
        # COVERAGE: this suppresses ONLY the both-stores-exist case. When the
        # payload's store does not exist, the event is emitted with `team` =
        # the store actually read; the harvest rejects it as foreign and the
        # live team's task file remains authoritative. Weaker prevention, no
        # false-suppression mode — and that trade is deliberate.
        #
        # The subject comparison is what stops a stale stdin value from
        # suppressing a legitimate event, and the store comparison is what
        # stops a re-scoped subject from doing the same. Signal 2 applies ONLY
        # when the payload actually carried a subject: task_subject is the
        # emitter's own sentinel when it did not, and a sentinel-vs-record
        # comparison would manufacture the disagreement and suppress the very
        # event the sentinel exists to preserve. b2 is deliberately excluded:
        # it has no independent platform claim and its content is internally
        # consistent.
        payload_team = str(input_data.get("team_name") or "")
        resolved_team = resolved_task_dir.name if resolved_task_dir else ""
        # task_dir_for validates and anchors the caller-supplied name; it
        # makes no existence claim, so the live-claim test is the is_dir().
        payload_store = task_dir_for(payload_team) if payload_team else None
        payload_team_is_live = bool(payload_store and payload_store.is_dir())
        # Compare STORE IDENTITY, not the raw names: task_dir_for strips
        # surrounding whitespace before joining, so "team " and "team" address
        # one store and must not count as a difference.
        same_store = False
        if payload_store is not None and resolved_task_dir is not None:
            try:
                same_store = os.path.samefile(payload_store, resolved_task_dir)
            except OSError:
                same_store = False
        record_subject = task_data.get("subject")
        # Signal 2 normalises BOTH sides through the SAME substitution, so a
        # missing subject on EITHER side is the sentinel and cannot manufacture
        # a disagreement. It fires only when both values are genuine (not the
        # sentinel) and differ: a payload with no subject, or a record whose
        # subject is absent, must not suppress the event the sentinel exists
        # to preserve.
        record_subject_norm = emit_side_subject(record_subject)
        payload_subject_norm = emit_side_subject(raw_task_subject)
        subjects_differ = (
            record_subject_norm != NO_SUBJECT_SENTINEL
            and payload_subject_norm != NO_SUBJECT_SENTINEL
            and record_subject_norm != payload_subject_norm
        )
        if (
            payload_team_is_live
            and resolved_team
            and not same_store
            and subjects_differ
        ):
            # A deliberate suppression must be MARKED, not silent: the stderr
            # line below is not shown by the platform, so this journal event
            # is the durable record that the task's handoff was withheld.
            # Best effort — a write failure must not break the suppression
            # path or the exit-0 contract.
            try:
                append_event(
                    make_event(
                        "handoff_emit_suppressed",
                        task_id=task_id,
                        cause="mixed_store",
                    )
                )
            except Exception:
                pass
            print(
                f"agent_handoff_emitter: resolved store "
                f"{report_safe(resolved_team)!r} is not the payload team "
                f"{report_safe(payload_team)!r} and its record subject differs "
                f"from the payload subject; suppressing mixed handoff for task "
                f"{report_safe(task_id)}",
                file=sys.stderr,
            )
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)

        # task_metadata_snapshot seam — teammate-frame twin (hermetic; own
        # gates in the substrate). Positioned AFTER the transition gate and
        # the MIXED-STORE guard, and BEFORE the signal-task bypass. The
        # mixed guard is ABOVE this emit deliberately: a task whose metadata
        # belongs to another store must write NEITHER event, and evaluating
        # that guard after this call left the snapshot in the journal under
        # the payload subject while the handoff was suppressed. The hardened
        # exits below (signal gate, handoff-presence gate, marker gate) would
        # make an after-the-emit call unreachable for exactly the tasks whose
        # seam coverage matters here — self-completed
        # tasks with sibling metadata but no/malformed handoff, and signal
        # tasks (which DO snapshot; the agent_handoff suppression below is
        # untouched). Isolation from the handoff path is carried by the
        # hermetic try/except, the substrate's read-only payload build and
        # never-raise contract, and the SEPARATE marker namespace — not by
        # ordering; this block must not touch any variable the handoff path
        # consumes below (task_metadata, handoff, occupant, marker state).
        # The transition gate above IS the stdin-primary/disk-fallback
        # discipline — the snapshot inherits it by position and adds NO disk
        # status requirement of its own (the disk write can be mid-flight at
        # TaskCompleted fire-time). The metadata read is the already-
        # performed read_task_json result, best-effort: an empty read yields
        # an empty payload and a clean no-emit. An unresolvable teammate
        # frame defers inside the substrate (writability precondition — no
        # claim, no write); the lead-frame seams cover it.
        try:
            emit_task_metadata_snapshot(
                team_name,
                task_id,
                task_subject,
                teammate_name,
                task_data.get("metadata") or {},
            )
        except Exception:
            pass

        # In-process teammate or Agent-tool subagent frame: a non-blank,
        # non-lead agent_type in the lead's session, so it passes
        # is_canonical_journal_frame. TaskCompleted also fires at an in-process
        # teammate's TURN END while it holds an in-progress task, so such a
        # fire may not be a completion. A subagent frame on an owned task is
        # skipped too, harmlessly: the lead-side emit writes its row at the
        # TaskUpdate(status=completed) that completes the task. The lead-side
        # emit (task_lifecycle_gate._emit_lead_side_agent_handoff) writes the
        # row at the real completion and runs only in a canonical journal
        # frame, so step aside only when this frame passes that same test: the
        # two then fail closed together. Keep this emit when the test cannot
        # resolve, when agent_type is absent (a lead launched without --agent),
        # and for an unowned task (this emit's teammate_name fallback), which
        # the lead-side emit never writes. The snapshot above still fires.
        # This skip relies on that lead-side emit: the row is written only if
        # the completing TaskUpdate(status=completed) reaches PostToolUse in a
        # canonical journal frame. Step aside only when a store resolved: the
        # lead-side emit reads the named store and nothing else, so with no
        # store it cannot write the row this emit read from the base dir.
        frame_agent_type = input_data.get("agent_type")
        if (
            team_name
            and isinstance(owner_value, str)
            and isinstance(frame_agent_type, str)
            and frame_agent_type.strip()
            and not pact_context.is_lead(input_data)
            and pact_context.is_canonical_journal_frame(input_data)
        ):
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)

        # `or {}` handles explicit JSON null in addition to missing key —
        # .get("metadata", {}) returns None when the key is present with a
        # null value, which would crash the subsequent .get("type") call
        # and violate the exit-0 invariant.
        task_metadata = task_data.get("metadata") or {}

        # Signal-task bypass: blocker/algedonic tasks MUST NOT emit a phantom
        # agent_handoff event (would pollute read_events("agent_handoff") +
        # mis-route secretary harvest). Shared predicate (SSOT) — the #869
        # lead-side emit in task_lifecycle_gate.py applies the same exclusion.
        if is_signal_task(task_metadata):
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)

        # Handoff-presence + type gate. Suppress emission AND skip marker
        # creation when `metadata.handoff` is absent, empty, or NOT A DICT.
        # Required so that a fire arriving before the teammate has stored
        # handoff cannot claim the O_EXCL marker with empty content; the
        # substantive completion (with handoff populated) claims it instead.
        # M1: the journal schema requires handoff to be a dict, so a
        # truthy-but-non-dict handoff (str/list) would pass a bare presence
        # check, claim the marker, then FAIL append_event's schema validation
        # — an orphaned/poisoned marker (the same failure class the #917
        # no-context deferral above closes for the unwritable case). isinstance
        # makes a malformed handoff DEFER (claim nothing) too.
        handoff = task_metadata.get("handoff")
        if not isinstance(handoff, dict) or not handoff:
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)

        # Idempotency guard — suppress duplicate fires for the same
        # (team, task_id, occupant). The marker is created ONLY when
        # handoff-presence is verified above; the optimistic ordering (marker
        # created before append_event completes) is now made safe by the #917
        # R1 compensating-unclaim below: a write that fails rolls the claim back
        # so a later writable/valid fire can re-emit. (Concurrency dedup is
        # preserved — the claim is still taken FIRST, so two simultaneous fires
        # cannot both write; only the loser-on-write rolls back its own marker.)
        #
        # Occupant-identity marker key (#887). A re-scoped subject → one
        # extra emit (biases to HANDOFF preservation, never loss).
        #
        # The CONTENT term is hashed from the SAME `handoff` dict passed to
        # make_event below, and never from a re-read of disk: that is what
        # makes the key a function of the event this fire is about to write.
        # A revised handoff derives a different key and emits again, where
        # the occupant-only key suppressed it for the team lifespan.
        occupant = occupant_hash(teammate_name, task_subject)
        content_key = handoff_content_key(handoff)
        if handoff_already_emitted(team_name, task_id, occupant, content_key):
            print(_SUPPRESS_OUTPUT)
            sys.exit(0)

        # Stderr warning fires here — after all bypass gates clear and
        # the marker is claimed, so noise is limited to fires that
        # actually attempt a journal write.
        if task_id_was_missing or task_subject_was_missing:
            print(
                f"agent_handoff_emitter: missing required field(s) in "
                f"TaskCompleted payload "
                f"(task_id={'MISSING' if task_id_was_missing else 'present'}, "
                f"task_subject={'MISSING' if task_subject_was_missing else 'present'}); "
                f"using fallback values to attempt preservation of agent_handoff event",
                file=sys.stderr,
            )

        # Journal-write — the sole purpose of this hook.
        # DO NOT forward additional CALLER-SUPPLIED stdin fields beyond these
        # 4 — the journal event payload contract is intentionally minimal, and
        # TestStdinShapePin asserts no leakage of session_id /
        # transcript_path / cwd / hook_event_name / team_name /
        # teammate_name / task_description into the event.
        #
        # `team` is NOT one of those stdin fields. It is `team_name` above —
        # the RESOLVER-derived task-store directory name, i.e. the store this
        # hook READ its task file from, which is the attribution the harvest
        # needs to tell two teams' same-numbered tasks apart. It is OMITTED
        # entirely when the resolver fails closed: a registered optional `str`
        # rejects a present empty value, append_event then returns False, and
        # the compensating unclaim turns that into a LOST event rather than a
        # missing attribution.
        #
        # #917 R1 (compensating-unclaim): we OWN the marker here (already_emitted
        # returned False = a fresh O_EXCL claim). If the write returns False
        # (schema rejection, or a resolvable-but-unwritable journal dir — the
        # paths the no-context deferral does not cover) OR raises, roll the
        # claim back so a later writable/valid fire can re-emit instead of being
        # permanently suppressed by the poisoned marker. Best-effort + fail-safe:
        # worst case the marker persists (today's pre-R1 behavior). F3 twin:
        # mirror this in task_lifecycle_gate._emit_lead_side_agent_handoff.
        fields = {
            "agent": teammate_name,
            "task_id": task_id,
            "task_subject": task_subject,
            "handoff": handoff,
        }
        # Omit, never write "": see the omit-when-empty rationale above.
        if isinstance(team_name, str) and team_name.strip():
            fields["team"] = team_name
        try:
            written = append_event(make_event("agent_handoff", **fields))
        except Exception:
            written = False
        if not written:
            handoff_unclaim(team_name, task_id, occupant, content_key)

        print(_SUPPRESS_OUTPUT)
        sys.exit(0)
    except SystemExit:
        # Re-raise — the explicit sys.exit(0) paths above are expected
        # control-flow, not errors; swallowing them would skip the intended
        # _SUPPRESS_OUTPUT emission side-effect on those paths.
        raise
    except Exception:
        # Outer catch-all: every code path must exit 0 suppressOutput. Any
        # unexpected error (including malformed task_data shapes not caught
        # by the `or {}` guard above) falls back to a clean no-op to
        # preserve the livelock-safe invariant.
        print(_SUPPRESS_OUTPUT)
        sys.exit(0)


if __name__ == "__main__":
    main()
