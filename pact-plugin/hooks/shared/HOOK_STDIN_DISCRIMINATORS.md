# Hook-stdin role discriminators

Which stdin field tells a hook whether it is running in the **team-lead**, a
**teammate**, or a **plain / non-PACT** process — and which fields look usable
but are not. Read this before writing any predicate that branches on session
role.

## The one rule

**`agent_type` is the universal role discriminator.** It is the only field
present and correct on every hook event, in every process, under the tmux
(separate-process) teammate topology, with one exception: a lead resumed or
forked without `--agent` carries **no** `agent_type` at SessionStart, though its
later events carry the lead spelling (measured headless on Claude Code 2.1.285
and 2.1.286). session_init recovers a resumed lead from its own context file,
and bootstrap_prompt_gate records the rest at the first prompt that can. The signal is
**value-membership, not field-presence**:

| Role | `agent_type` value |
|------|--------------------|
| team-lead | `PACT:pact-orchestrator` **or** `pact-orchestrator` (both spellings the harness can stamp) |
| teammate (tmux) | the specialist value, e.g. `pact-architect`, `pact-backend-coder` |
| teammate (in-process) | **the teammate's own `name`**, e.g. `background-work-coder` — NOT the configured `agentType`. See the mode split below. |
| teammate (cloud session, no team `config.json`) | **its type**, e.g. `pact-preparer` — NOT its name, which the frame does not carry. See SubagentStop below. |
| plain / non-PACT primary | **field absent** |

`pact_context.is_lead()` / `classify_session_role()` are the single resolvers;
both test exact membership of `agent_type` in `LEAD_AGENT_TYPES`. A
`startswith("pact-")` test is WRONG — it misclassifies the unqualified lead
spelling `pact-orchestrator` as a teammate.

#### 🔴 `agent_type` IS NOT ALWAYS A TYPE — the in-process/tmux split

**An earlier version of this table said the teammate value is "the specialist
value" with no mode split. MEASURED FALSE 2026-09-11.** On a live in-process
Agent-Teams teammate `PostToolUse` `Bash` frame, `agent_type` carried the
teammate's **own name** (`background-work-coder`), while that member's
`agentType` in the team config was `pact-backend-coder`. **The frame's
`agent_type` and the config's `agentType` are different values.**

Fixture: `tests/fixtures/role_frames.py` ::
`captured_posttooluse_teammate_inprocess_bash_background` (real key set,
synthetic values).

**The same holds on `PreToolUse`, captured 2026-10-05 on Claude Code 2.1.289.**
A live in-process teammate's `PreToolUse` `Edit` frame carried the member's
name in `agent_type` (no `pact-` prefix), an `agent_id` with no `@`, and no
`agent_name`. Its keys: `agent_id`, `agent_type`, `cwd`, `effort`,
`hook_event_name`, `permission_mode`, `prompt_id`, `scratchpad_dir`,
`session_id`, `tool_input` (`file_path`, `new_string`, `old_string`,
`replace_all` as a bool), `tool_name`, `tool_use_id`, `transcript_path`. Fixture:
`tests/fixtures/role_frames.py` :: `captured_pretooluse_teammate_inprocess_edit`
(real key set and value types, synthetic values).

Consequences, because code in this repo reasons on the old premise:

- **Role classification is unaffected.** Both resolvers test membership in
  `LEAD_AGENT_TYPES`, and neither a name nor a type is in that set, so a
  teammate still classifies as a teammate either way.
- **Any code treating this field AS A TYPE is on a false premise** — including
  `resolve_agent_name`'s Step 4, which strips a `pact-` prefix (after one
  leading `PACT:`, when `pact-` follows it) and returns the remainder as a
  name. In-process there is no prefix to strip, so Step 4 returns the name
  verbatim and *happens* to be right. That is a coincidence
  of the value, not a property of the step.
- **An argument that excludes a Step-4 type-strip by observing distinct names
  across same-`agentType` members is INVALID.** Step 4 strips the FRAME's
  field, which already differs per member in-process.
- A caller needing identity from this field must VALIDATE it — membership in
  the team config's `members[]` `name` list — rather than trust its shape. See
  `shared/subagent_meta.py` :: `agent_type_names_a_member` (re-exported by
  `shared/background_work.py`), including its
  stated residual.

**tmux is UNTESTED for this field on a `Bash` `PostToolUse` frame.** The tmux
row above rests on a captured `PreToolUse` frame. No tmux team was available
on the machine where this was measured, so the Bash path went unexercised —
**that bounds the verification, not the behaviour.** The tmux row is
therefore the LEAST certain row in this table, and a reader who needs it
should re-measure rather than cite it.

### Do NOT key a role decision on these

- **`agent_id` / `agent_name`** — ABSENT on tmux hook stdin (a tmux teammate
  frame and the lead's frame carry no `agent_id`). (On some older bundles a
  teammate `PostToolUse` frame carried `agent_id`; it is not dependable across
  bundles. `is_lead` deliberately never reads it.) **Mode-dependent (Claude Code
  2.1.177, captured):** an *in-process* subagent `PreToolUse` frame DOES carry
  `agent_id` — under the in-process topology the subagent shares the lead's
  `session_id` (the identity collapse), so `agent_id` is the only in-frame
  differentiator there — but it is ABSENT on tmux-teammate and lead frames.
  Present in one topology and absent in the other, it is NOT a reliable
  cross-mode role signal: key role on `agent_type` (present in both), never
  `agent_id`. The member check reads only the exact shape of `agent_id`, to
  tell an in-process teammate from an Agent-tool subagent, and falls back to
  `agent_type` when the id is absent; lead versus teammate never keys on it.
  On TaskCompleted, an in-process teammate frame carries the teammate's own
  `agent_type` (a non-lead value) and passes `is_canonical_journal_frame`.
  Such a frame also fires at the teammate's TURN END while it holds an
  in-progress task, so it is not a completion signal. Measured live with the
  4.9.5 plugin: a teammate's turn-end TaskCompleted fire wrote an
  `agent_handoff` row for a task that still read `in_progress` after the fire,
  so the fire does not complete the task. Two live probes recorded each hook's
  stdin, one across three completion paths and one where a teammate ended its
  turn twice on an in-progress task; every in-process teammate TaskCompleted
  fire they recorded (8) carried the teammate's own `agent_type`.
  `agent_handoff_emitter` skips its handoff emit on an owned task in a
  resolved task store for every frame with a non-blank, non-lead `agent_type`
  that passes `is_canonical_journal_frame`: in-process teammates and
  Agent-tool subagents. That is harmless for both, because the lead-side emit
  writes the row at the `TaskUpdate(status=completed)` that completes the
  task. An unowned task, a lead frame, a frame with no `agent_type`, a frame
  with no team config and a task read with no resolved task store keep the
  emit. A teachback task gets no row from such a frame, because the lead-side
  emit never writes a teachback task.
- **`team_name`** — absent on most events; present on stdin only for a
  **teammate `TaskCompleted`** frame (see the table). It identifies the team,
  not the role, and it is NOT a "this is a teammate" flag you can rely on for
  any other event.
- **`teammate_name`** — present only on `TaskCompleted` (and `TeammateIdle`),
  and only for a teammate. Not a general role signal.

## Per-event truth table

Values below are grounded in verbatim stdin captured under tmux (Claude Code
2.1.167) for **SessionStart, UserPromptSubmit, PostToolUse, and TaskCompleted**,
and under Claude Code 2.1.177 for **PreToolUse** (three real frames: a tmux
teammate, a lead, and an in-process subagent — confirming `agent_type` is stamped
on `PreToolUse` in both topologies), plus an in-process teammate's **PreToolUse**
`Edit` frame on Claude Code 2.1.289 (2026-10-05). **PostCompact** was captured live on
2026-08-26 (#1504 step 0): a lead manual `/compact` in an in-process session —
`agent_type` carries the qualified lead spelling as the matrix inferred, and the
frame also carries `session_id`, `trigger`, `prompt_id`, and a non-empty
`compact_summary` (committed shape: `tests/fixtures/role_frames.py`
`postcompact_lead_manual`). "journal-resolvable in this process?" = does
`session_journal.get_journal_path()` return a non-empty path — i.e. can THIS
process write the canonical session journal. It is **process-scoped**: a
teammate process has no persisted session-context file, so its journal path is
empty.

| Hook event | Role field | Lead value | Teammate value | Plain | `team_name` in stdin? | journal-resolvable here? |
|---|---|---|---|---|---|---|
| SessionStart | `agent_type` (an in-process teammate's `source: compact` frame carries the lead's value, so no field marks it as a teammate; absent for a lead resumed or forked without `--agent`) | lead spelling; absent for a lead resumed or forked without `--agent` | `pact-<specialist>`; an in-process teammate's `source: compact` frame carries the lead spelling | absent | no | lead: yes (persists context) · in-process: yes (the lead's journal) · separate-process: no |
| UserPromptSubmit | `agent_type` | lead spelling | *(no teammate fire path — see note)* | absent | no | lead: yes |
| PreToolUse | `agent_type` | lead spelling | separate-process: `pact-<specialist>` · in-process: the member's name, with an `agent_id` | — | **no** | lead: yes · in-process: not measured and not tested · separate-process: no |
| PostToolUse (incl. `TaskCreate` / `TaskUpdate`) | `agent_type` | lead spelling | separate-process: `pact-<specialist>` · in-process: the member's name | — | **no** | lead: yes · in-process: yes (the lead's journal; tested by `tests/test_canonical_journal_frame_gate.py::TestSubprocessOrderingPin::test_in_process_teammate_emits_through_a_real_hook_process`) · separate-process: no |
| TaskCompleted | `agent_type` | lead spelling | separate-process (tmux): `pact-<specialist>` · in-process: the member's name, with an `agent_id` (canonical; the fire may be a turn end, not a completion) | — | lead: **no** · teammate: **yes** (also `teammate_name`) | lead: yes · in-process: yes (the lead's journal; tested by `tests/test_emitter_in_process_turn_end.py::test_in_process_turn_end_writes_no_handoff_row_but_still_snapshots`) · separate-process: no |
| SubagentStop | `agent_type` | — | cloud: the TYPE, with an `agent_id` (captured) · in-process: not captured · separate-process: never fires (its turn end is a `Stop`) | — | **no** | not measured |
| PreCompact | `agent_type` (an in-process teammate's frame carries the lead's value, so no field marks it as a teammate) | lead spelling | in-process: lead spelling · separate-process: `pact-<specialist>` (inferred) | — | no | not read |
| PostCompact | `agent_type` (an in-process teammate's frame carries the lead's value, so no field marks it as a teammate) | lead spelling | in-process: lead spelling · separate-process: `pact-<specialist>` (inferred) | — | no | lead: yes · in-process: yes (the lead's journal) · separate-process: no |

PostCompact capture provenance: live append-only hook dump, 2026-08-26, lead
manual `/compact` in the in-process dogfood session (PACT 4.6.44). The committed
verbatim shape is `tests/fixtures/role_frames.py` `postcompact_lead_manual`; its
`session_id` presence is the premise the #1504 session-scoped writer resolves on.
In-process teammates DO compact on their own, and their compaction frames were
captured live on 2026-09-14. PreCompact, SessionStart with `source: compact` and
PostCompact all fire in the lead's process carrying the lead's `agent_type`,
`session_id` and `transcript_path`, and no `agent_id`, `agent_name` or
`agent_transcript_path`. No field separates them from the lead's own compaction
frames, so `is_lead` is True for both. In every capture, the transcript records
that tell them apart landed after the compaction hooks had returned, so
`shared/compaction_owner.py` stages each PostCompact summary and settles whose
it was later, from the transcripts, in `postcompact_archive`, `session_init` and
`bootstrap_gate`. Committed shapes: `tests/fixtures/role_frames.py`
`captured_compaction_teammate_*` and `captured_compaction_lead_*`.
Separate-process (tmux) teammate compaction frames and plain PostCompact shapes
remain matrix-inferred.
`is_lead` is READ on PreToolUse and PostCompact (and SessionStart /
UserPromptSubmit / PostToolUse) but is NOT read on TaskCompleted — that frame is
captured for the #917 emit-path, which gates on `team_name` + journal
writability rather than this predicate. On PreToolUse, `is_lead` is read via the
match-all `bootstrap_gate` (matcher `''`, so it fires before every tool —
including `TaskCreate` / `TaskUpdate`), the `Edit` / `Write` pin gates, and the
`TaskUpdate`-matched `handoff_ordering_gate` (which gates both of its rules on
`is_lead`). `TaskCreate` has no PreToolUse-matched hook — its only
task-lifecycle observer is the PostToolUse-matched `task_lifecycle_gate` (the
row above).

### PostToolUseFailure carries `error`, not `tool_response`

A failed tool call fires `PostToolUseFailure`, not `PostToolUse`. Its keys,
captured 2026-10-05 on Claude Code 2.1.289 from a headless primary session on
`ls /nonexistent-probe-path` (exit 1): `agent_type`, `cwd`, `duration_ms`,
`effort`, `error`, `hook_event_name`, `is_interrupt`, `permission_mode`,
`prompt_id`, `session_id`, `tool_input`, `tool_name`, `tool_use_id`,
`transcript_path`. It carries no `tool_response`. A hook's `additionalContext`
on this event reached the model. Only the key set was recorded, not the value
types, and no teammate's failure frame was captured, so whether one carries
`agent_id` is unmeasured. Fixture: `tests/fixtures/role_frames.py` ::
`captured_posttoolusefailure_bash_headless`.

### SubagentStop in a cloud session

Captured on Claude Code 2.1.358 (entrypoint `remote`), at the first turn end of a
teammate spawned as `name="preparer"`, `subagent_type="pact-preparer"`. Its keys:
`session_id`, `transcript_path`, `cwd`, `scratchpad_dir`, `prompt_id`,
`permission_mode`, `agent_id`, `agent_type`, `effort`, `model`,
`context_window`, `hook_event_name`, `stop_hook_active`,
`agent_transcript_path`, `last_assistant_message`, `background_tasks`,
`session_crons`. `last_assistant_message` is absent when the agent ends with no
text.

`agent_type` was `pact-preparer`, the type. No key held the name: it was only in
the agent's `agent-<agent_id>.meta.json`. So an `agent_type` match against member
names cannot identify a cloud teammate; `shared/actor_identity.py` ::
`roster_backed_name` does, through the cloud roster. Fixture:
`tests/fixtures/cloud_turn_end_frames.py` :: `SUBAGENT_STOP` (real key set,
synthetic values).

### Agent spawn frames: what each one carries (the cloud roster's join)

Measured 2026-10-25 on Claude Code 2.1.310 from a child headless session that
spawned two foreground `general-purpose` subagents in one message and one
background subagent. No single frame carries a spawned agent's name, type and
`agent_id` together, so `shared/cloud_roster.py` joins them through
`tool_use_id`:

| Frame | Carries | Lacks |
|---|---|---|
| PreToolUse `Agent` (lead) | `tool_use_id`; `tool_input` {`description`, `name`, `prompt`, `run_in_background`, `subagent_type`} | `agent_id` |
| PreToolUse `Agent` (nested: a subagent spawning) | the SPAWNER's `agent_id` and `agent_type`; `tool_use_id`; `tool_input` as above. Measured live (test-roster, 2.1.310, spawn depth 2): it runs immediately before the nested agent's SubagentStart. dispatch_gate records it as a cloud-roster `foreign` spawn | the nested agent's own id |
| SubagentStart | `agent_id` (`a` + 16 hex), `agent_type` (the TYPE, e.g. `general-purpose`), `cwd`, `hook_event_name`, `prompt_id`, `scratchpad_dir`, `session_id`, `transcript_path` | `tool_use_id`, `name` |
| PostToolUse `Agent` (lead), foreground | `tool_use_id`; `tool_response` {`agentId`, `agentType`, `status: "completed"`, usage fields} | — |
| PostToolUse `Agent` (lead), background | `tool_use_id`; `tool_response` {`agentId`, `status: "async_launched"`, `isAsync`, `outputFile`} | `agentType` |

Order and timing, as measured:

- Each spawn's PreToolUse and SubagentStart ran back to back, even for the
  two spawns in one message: Pre(p1), Start(p1), Pre(p2), Start(p2).
- A foreground spawn's PostToolUse fires only when the agent first hands
  back.
- A background spawn's PostToolUse fires at launch, BEFORE its
  SubagentStart.
- The subagent's `agent-<agent_id>.meta.json` did NOT exist yet at
  SubagentStart. The `subagents/` folder was missing at the first spawn. The
  file appears before the agent's first tool call. Its `toolUseId` equals the
  lead's `tool_use_id`, for all three spawns.

`roster_writer.py` records `meta_present` on each SubagentStart bind, so a
later platform change that writes meta.json earlier shows up in the field.

### UserPromptSubmit has no teammate fire path

An `Agent`-spawned team teammate never fires `UserPromptSubmit`: it wakes via
inbox delivery, a context injection that fires no `UserPromptSubmit` in the
recipient. (The sender's `SendMessage` call does reach `PreToolUse`; its
`PostToolUse` is unmeasured, not refuted. Neither runs in the recipient.) So the
`if not is_lead: return` guard in the bootstrap hooks
(`bootstrap_marker_writer.py`, `bootstrap_prompt_gate.py`) is a **plain /
non-PACT primary-session** guard — it is NOT discriminating teammates. (A
*headless* `--agent pact-<specialist> -p` launch is a primary process, not a
team teammate, and CAN fire `UserPromptSubmit` — but that is a different launch
mode, not the team topology.)

### `UserPromptSubmit` carries no `source`

`source` (e.g. `"startup"`) is a **SessionStart-only** field. A real
`UserPromptSubmit` frame does not carry it. A fixture or test that asserts
`source` on a `UserPromptSubmit` frame is modeling a shape the platform does
not deliver.

## Why marker-claim and journal-write must share a precondition

The two facts a teammate `TaskCompleted` frame exposes together are the trap:
its stdin **carries `team_name`** (enough to resolve a team-scoped path) while
its process **cannot resolve the canonical journal** (no persisted
session-context file → empty journal path). A side-effect that resolves the
first precondition but not the second — for example, claiming a team-scoped
dedup marker and then writing the journal — will **claim without writing**: the
marker is taken, the write is lost, and a later writable process (the lead) is
permanently suppressed by the now-poisoned marker.

The rule that follows: **any optimistic "we did it" marker must be gated on the
writability of the thing it promises.** Resolve the marker-claim precondition
and the write precondition from the **same** process-scoped signal
(`get_journal_path()` non-empty), so a process that cannot write defers to one
that can rather than poisoning the shared marker. Do not substitute `is_lead`
for this: the load-bearing question is "can THIS process write the journal," not
"is this the lead" — they usually coincide but the writability test is the
precise one.

## See also

- `HOOK_INPUT_CONVENTIONS.md` (sibling) — conventions for consuming
  `hook_event_name` and pinning the verbatim platform stdin shape.
- `pact-plugin/tests/fixtures/role_frames.py` — the committed real captured
  frames substantiating this table (the `captured_*` accessors, including the
  Claude Code 2.1.177 `PreToolUse` captures: tmux teammate, lead, and in-process
  subagent), each carrying `_meta.capture_method` provenance.
- `pact-plugin/hooks/shared/pact_context.py` — `is_lead` / `classify_session_role`
  (the resolvers) and `get_journal_path` resolution via the session context.
