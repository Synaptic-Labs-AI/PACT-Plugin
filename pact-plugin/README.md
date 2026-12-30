# PACT — Orchestration Harness for Claude Code

> **Version**: 4.10.0

Turn a single Claude Code session into a managed team of specialist AI agents that prepare, design, build, and test your code systematically.

> **Breaking change in v4.0:** PACT now delivers the orchestrator persona via the `--agent PACT:pact-orchestrator` flag (or settings.json / `pact` script convention) instead of CLAUDE.md routing. See the [v4.0 upgrade guide](https://github.com/Synaptic-Labs-AI/PACT-Plugin#upgrading-from-v3x-to-v40) for details — also requires [Agent Teams enabled](https://github.com/Synaptic-Labs-AI/PACT-Plugin#enabling-agent-teams) per v3.0+.

## Install in 30 Seconds

```bash
/plugin marketplace add Synaptic-Labs-AI/PACT-Plugin
/plugin install PACT@pact-plugin
cp ~/.claude/plugins/cache/pact-plugin/PACT/*/CLAUDE.md ~/.claude/CLAUDE.md
```

Then add `~/.claude/teams` and `~/.claude/pact-sessions` to your `additionalDirectories` and PACT allow rules in `~/.claude/settings.json` to prevent permission prompts during agent operations:

```json
{
  "env": {
    "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "1",
    "CLAUDE_CODE_ENABLE_TODO_TOOLS": "1"
  },
  "permissions": {
    "additionalDirectories": [
      "~/.claude/teams",
      "~/.claude/pact-sessions"
    ],
    "allow": [
      "Write(~/.claude/agent-memory/**)",
      "Read(~/.claude/agent-memory/**)",
      "Edit(~/.claude/agent-memory/**)",
      "Write(~/.claude/pact-sessions/**)",
      "Read(~/.claude/pact-sessions/**)",
      "Edit(~/.claude/pact-sessions/**)",
      "Write(~/.claude/pact-memory/**)",
      "Read(~/.claude/pact-memory/**)",
      "Edit(~/.claude/pact-memory/**)",
      "Write(~/.claude/pact-telegram/**)",
      "Read(~/.claude/pact-telegram/**)",
      "Edit(~/.claude/pact-telegram/**)"
    ]
  }
}
```

> **Note:** If you set `CLAUDE_CONFIG_DIR`, the `agent-memory`, `teams` and `pact-sessions` entries above mean those directories inside `$CLAUDE_CONFIG_DIR`, so write those entries with that directory in place of `~/.claude`, and in an `allow` rule start an absolute path with `//`, as in `Write(//opt/claude/agent-memory/**)`. The `pact-memory` and `pact-telegram` rules keep `~/.claude` either way, because PACT's memory database and Telegram config live under your home directory by default, and `CLAUDE_CONFIG_DIR` does not move them. PACT's hooks also keep session tracking in `pact-memory/session-tracking` inside the config directory, which needs no permission rule. With `CLAUDE_CONFIG_DIR` set, the global settings file is `$CLAUDE_CONFIG_DIR/settings.json`.

> **Host requirement:** the host's shell must be able to reach the Claude config directory (`~/.claude`, or `$CLAUDE_CONFIG_DIR` when set), including its `agent-memory`, `teams`, `tasks`, `pact-sessions` and `protocols` directories and, on a default install, its `plugins` directory, because PACT's instructions read those from the shell. With `CLAUDE_CONFIG_DIR` set, the shell must also reach `~/.claude/pact-memory`, where the memory database stays, and `~/.claude/pact-backlog`, where the cross-session backlog stays, and `~/.claude/pact-auto-mode`, where auto-mode state stays. Agent-memory writes use the file tools, not the shell. PACT does not support a host whose shell cannot reach these directories. `CLAUDE_CONFIG_DIR` must be an absolute path, because PACT's shell commands do not expand a leading `~` in it.

> **Note:** Bash allow rules are intentionally omitted — they are [fragile](https://docs.anthropic.com/en/docs/claude-code/settings#permission-settings) for commands with arguments. When agents run `mkdir` or `rm` in `~/.claude/` paths, select **"Yes, and always allow from this project"** to add the rule automatically.

The two `env` values are prerequisites and they gate different things: Agent Teams, and the task tools PACT must have to bootstrap. If specialists will not spawn, see [If specialist agents will not spawn](https://github.com/Synaptic-Labs-AI/PACT-Plugin#if-specialist-agents-will-not-spawn).

If spawned specialists report Task tools missing, follow [current Agent Team dispatch recovery](#current-agent-team-dispatch-recovery) below rather than inferring a spawn-mode cause. The ordered checks cover deferred tools, lead-session settings, the live Agent schema, named-teammate creation, display mode, and messaging.

Then restart Claude Code. Requires [Agent Teams enabled](https://github.com/Synaptic-Labs-AI/PACT-Plugin#enabling-agent-teams) and the `--agent` flag wired up — see [Loading PACT at session start](https://github.com/Synaptic-Labs-AI/PACT-Plugin#upgrading-from-v3x-to-v40) for the three convenience patterns (per-project `.claude/settings.json`, the `pact` shell wrapper, or manual `claude --agent PACT:pact-orchestrator`).

### Current Agent Team dispatch recovery

Use this ordered tree for a dispatch or messaging failure. Roles are explicit: the affected teammate self-helps in A and relays in G; the lead owns B–F and the final blocker report. Do not start with a respawn, and do not treat a harness label as proof of the cause.

A. **Load deferred tools.** The actor missing Task tools runs `ToolSearch "select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage"` when it has not already run. If a teammate's tools load, it continues without a respawn. If they remain absent, the teammate reports the exact missing tools and load result to its lead when messaging permits, then stops implementation work and idles while the lead continues below. The lead's own successful ToolSearch proves only the lead's tool surface, never the teammate's.
B. **Check the lead session.** The lead checks its own four Task tools. If they are missing, the lead fixes the session opt-in/settings and must start the required new session. Never respawn a teammate for this cause; the teammate does not restart the session.
C. **Compare the call with the live Agent schema.** The lead compares its dispatch with the live schema. Current teammate creation requires an interactive session, agent teams enabled, and a named, non-fork, non-isolation Agent call. The lead corrects `Task(...)`, a missing `name`, fork/isolation, or non-interactive `-p` usage. Never add a parameter absent from the live schema or substitute subagent-definition frontmatter for an Agent argument; the teammate does not rewrite the lead's call.
D. **Confirm named-teammate creation and addressability.** The lead uses platform spawn, roster, and messaging evidence, including the teammate's exact report. A missing `config.json` alone is not failure in a config-less cloud session. A named `-p` agent is an ordinary subagent, not evidence of team formation; the lead corrects team enablement/registration instead.
E. **Apply display-mode inheritance.** The lead checks the actual teammate display mode. In-process teammates follow the lead session. For split-pane, the lead checks `--tools`/deny rules and environment forwarding through `--settings`, then corrects launch configuration before replacement; the teammate does not change it.
F. **Use the legacy-only branch only after A–E.** For an older non-TTY runtime exhibiting the #1658 symptom, only the lead follows the single operational legacy note in `pact-plugin/README.md`; the teammate never applies legacy dispatch. Do not copy its dispatch template into current guidance or treat schema presence alone as lifecycle evidence.
G. **Relay residual structured content.** If Task tools remain absent but `SendMessage` reaches `team-lead` or `main`, the teammate relays the teachback/HANDOFF content and the lead writes metadata. Acceptance/rejection ordering is unchanged; no hook suppression logic or relay marker is involved, and no respawn loop follows.
H. **Stop on messaging failure.** If `SendMessage` is also unavailable or unreachable, the teammate cannot relay and stops/idles. The lead reports the team-formation/messaging blocker with the evidence gathered above.

### Legacy non-TTY compatibility note

**This is not current dispatch guidance.** It is only for an older non-TTY runtime exhibiting the #1658 Task-tool-loss symptom. Do not copy it into current Agent blocks; it never permits an Agent `background` replacement.

1. Confirm that the runtime is an older non-TTY environment exhibiting the #1658 Task-tool-loss symptom.
2. Complete current recovery branches A–E.
3. Confirm that the live Agent schema exposes `run_in_background`. Schema presence is expressibility, not necessity; alone it neither satisfies this branch nor proves lifecycle support or justifies respawn.
4. Only then, the measured #1658 `run_in_background: false` workaround MAY be used.
5. Verify the result with a post-spawn `TaskList` check, and require a full teachback → work → HANDOFF → completion ceremony before any support claim.

## What You Get

- **12 Specialist Agents** — Preparer, Architect, Backend/Frontend/Database/DevOps Coders, n8n, Test/Security/QA Engineers, Auditor (concurrent observation during CODE), Secretary
- **15 Commands** — From full orchestration (`/PACT:orchestrate`) to quick single-specialist fixes (`/PACT:comPACT`), plus on-demand unattended runs (`/PACT:auto-mode`), pause/resume (`/PACT:pause`) and pin-memory management (`/PACT:pin-memory`, `/PACT:prune-memory`)
- **20 Skills** — On-demand domain knowledge for architecture, coding, testing, security, n8n, plus operational skills (agent teams, teachback, handoff harvest, memory, worktree)
- **Persistent Memory** — SQLite + vector embeddings for cross-session learning; additive list merge so lessons grow monotonically
- **Durable Workflow State** — Append-only session journal (`~/.claude/pact-sessions/`) survives compaction, task GC, and crashes
- **Adaptive Complexity** — Light process for simple tasks, full ceremony for complex ones; calibration data feeds back into variety scoring (Bateson's Learning II)
- **Safety Discipline** — Harness-Origin Distinction (harness-origin text ≠ user consent), two-call atomic acceptance pair, structural verification against `git diff` ground truth

## Quick Start

```
/PACT:orchestrate <task>          # Full multi-agent workflow
/PACT:comPACT <domain> <task>     # Self-contained tasks, no PACT phases
/PACT:plan-mode <task>            # Strategic planning before implementation
/PACT:auto-mode [status | dry-run | answer <item> <text>]  # On-demand unattended run; requires .pact/auto-mode.toml on the default branch
/PACT:pause                       # Consolidate memory, persist state, shut down teammates
```

`/PACT:auto-mode` requires the repository to provide `.pact/auto-mode.toml` on its default branch: required keys `schema_version` (`1`), `motions`, `open_pr_cap`, `trusted_authors`, `checks`, `judges`, `boundary_extra_paths`, `rules`; optional `security_source`, `security_label`, `motion_labels`, `climb_targets`, `main_red_local_checks`. The `.pact/auto-mode.toml` in the PACT-Plugin repository is the example; its shipped PACT-Plugin policy is conservative — nearly every tracked path is boundary-classified (built-in boundary classes such as `secrets`, `data_deletion_or_migration`, `permissions`, `billing`, `ci_scripts_instructions` and `releases`, plus policy `judges` and `policy_extra`/`boundary_extra_paths`), so `lint-gate`'s PR-side paths are effectively inert for existing tracked paths (only a newly added path outside the covered classes can reach it, and it still runs under `check --main`); consumers write their own policy for a permissive setup. The shipped `lint-gate` check needs `ruff` on `PATH`: the fresh detached check worktree symlinks the main checkout's `.venv` in when present, and the shipped `lint-gate` check's own run command prepends `.venv/bin` to `PATH`, so it works without a global `ruff`; with no `.venv` and no other `ruff` on `PATH`, `verify-local-lint-gate.sh` exits 2 (recorded as `check_failed`). When `main_red_local_checks` is true, a failing or un-runnable local check (recorded as `check_failed`) also makes main health red even when GitHub check-runs are green, so `select` proposes a `main-red` item ahead of the queue.

## What's New in v4.0+

- **`--agent` flag persona delivery**: Orchestrator persona ships at the system-prompt tier via `--agent PACT:pact-orchestrator`, durable under context compaction (replaces v3.x CLAUDE.md routing)
- **Lazy-load protocols**: Persona body cross-references protocols on demand instead of bootstrapping them all up front, reducing baseline token cost
- **Restored session-start ritual** (v4.1): Scaled-down `/PACT:bootstrap` command + `bootstrap_gate.py` injection re-establish the first-turn ritual under the new delivery model
- **Communication Charter**: Async-at-idle-boundary delivery model formalized for inter-agent `SendMessage` mechanics
- **Concurrent Audit** (v4.2): Auditor agent observes CODE phase via `git diff` rather than messaging — catches architecture drift before it compounds, with structural verification discipline against ground truth

## Configuration

Environment variables that tune PACT behavior. Full detail — types, precedence, and the two `settings.json` gotchas — is in [reference/config.md](reference/config.md).

| Variable | Default | Allowed values | Effect |
|---|---|---|---|
| `PACT_PR_GREEDY_FIX` | `0` (off) | `1` / `0` | When on, peer-review greedily auto-delegates **all** minor + future reviewer findings as reversible fixes; `merge` / `close` / `push` stay user-gated and SACROSANCT is never overridden. Off = the default per-finding review gate. |
| `PACT_AUTONOMOUS_SCOPE_DETECTION` | `0` (off) | `1` / `0` | When on, scope detection may auto-decompose without user confirmation when all strong signals fire. Off = the Confirmed tier (proposes; user confirms). Replaces the retired `autonomous-scope-detection: enabled` CLAUDE.md marker. |
| `PACT_DISPATCH_INLINE_MISSION_MODE` | `warn` | `warn` / `deny` / `shadow` | Disposition of the dispatch-gate inline-mission heuristic (flags dispatchers inlining mission text into `prompt=` instead of using the canonical "check `TaskList`" form). `warn` emits an advisory `additionalContext`; `deny` blocks the spawn (flip only after empirically confirming `additionalContext` injection is reliable under PreToolUse — see `pact-plugin/hooks/dispatch_gate.py` for the matcher-fidelity discussion); `shadow` journals only — the trigger is observable but neither WARNs nor DENYs (calibration / first-session safety net). The other dispatch-gate rules (name/team presence, name validation, specialist registry, session-team match, member uniqueness, task-assignment) are unaffected by this env-var. Unknown values fall back to `warn`. |
| `PACT_DISPATCH_VARIETY_MODE` | `deny` | `warn` / `deny` / `shadow` | Disposition of the handoff-ordering dispatch-variety enforcement — the one option that ships ENFORCING: a dispatch-wiring `TaskUpdate` whose Task B carries no resolvable `metadata.variety` is blocked. Set `warn` (advisory `additionalContext`) or `shadow` (journal only) to opt down. An UNSET variable enforces; an UNRECOGNIZED one falls back to `warn` (the row's declared `invalid_fallback`) with a stderr line naming what it resolved to — absence is consent to the shipped posture, an unparseable value is not. |

Bool options parse `1` / `true` / `yes` / `on` → on; everything else (including `0` and unset) → off.

## Host contract: handoff emit deferral

When a hook cannot resolve the session journal, PACT cannot write the task's `agent_handoff` row and prints one line to stderr instead:

```
PACT handoff emit deferred: reason=<session_context_missing|session_context_no_project_dir> frame=<lead|teammate> source=<agent_handoff_emitter|task_lifecycle_gate> task_id=<id>
```

Each bullet names the committed test that pins it (`cov` = `tests/test_handoff_deferral_coverage.py`, `nc` = `tests/test_handoff_deferral_no_context.py`, `te` = `tests/test_emitter_in_process_turn_end.py`, `wp` = `tests/test_handoff_writability_parity.py`). Unless marked "unit", the test runs the real hook as a child process.

The line:

- `reason=session_context_missing`: the session context file is absent, unreadable, or holds no values, or it loaded with a `project_dir` but the journal still cannot be resolved (its `session_id` is blank). (cov::test_b2_hook_process_defers_with_the_same_token; cov::test_b2_late_handoff_writes_with_a_blank_context_session_id_print_missing_and_log_once; cov::test_b2_two_completions_without_a_context_file_print_twice_and_log_once; unit: tests/test_frame_role.py::TestDeferralLine::test_exact_format; unit: tests/test_frame_role.py::TestUnavailableReason::test_no_context_loaded_is_missing; unit: tests/test_frame_role.py::TestUnavailableReason::test_project_dir_with_a_blank_session_id_is_missing)
- `reason=session_context_no_project_dir`: the context file loaded with at least one value, but its `project_dir` is blank, whatever its `session_id`. (cov::test_emitter_context_without_project_dir_prints_one_deferral_line; cov::test_b2_late_handoff_writes_print_each_time_and_log_once; unit: tests/test_frame_role.py::TestDeferralLine::test_exact_format_without_project_dir; unit: tests/test_frame_role.py::TestUnavailableReason::test_values_without_session_id_or_project_dir_is_no_project_dir; unit: tests/test_frame_role.py::TestUnavailableReason::test_session_id_alone_without_project_dir_is_no_project_dir)
- On that fire the hook writes no row and claims no emitted-marker (unit: wp::TestWritabilityGateParity::test_unwritable_fire_defers_no_marker_no_event; unit: nc::test_lead_side_twin_defers_with_the_same_token), and exits 0 with `{"suppressOutput": true}` (cov::test_unwritable_failure_log_still_exits_zero_with_the_token; cov::test_b2_hook_process_defers_with_the_same_token).
- `task_id` is the id the journal row would hold, with control and invisible characters removed and cut at 128 characters; `0` prints `0`; any other empty value, such as `false`, `[]` or `{}`, prints `unknown`; an id with nothing left, such as `..`, prints `unknown` and is never journaled. (cov::test_deferral_line_task_id_is_the_journal_row_task_id_made_report_safe; unit: tests/test_frame_role.py::TestDeferralLine::test_falsy_non_integer_task_id_is_unknown; unit: tests/test_emitter_robustness.py::TestMalformedStdin::test_falsy_non_integer_task_id_is_missing)
- Both hooks print the same `task_id` for the same completion. (cov::test_both_writers_render_the_task_id_the_same)

Who prints:

- The emitter (`source=agent_handoff_emitter`, the TaskCompleted hook) prints on every no-journal fire, including for a task with no HANDOFF, except the four cases below. (cov::test_repeated_emitter_fires_and_a_b2_fire_write_one_entry; cov::test_no_context_task_without_a_handoff_still_gets_the_token)
- It prints `frame=teammate` for a frame whose non-lead `agent_type` names a PACT specialist (`pact-<name>`, or `PACT:pact-<name>`), with no `teammate_name`: a PACT Agent-tool subagent. Another plugin's qualifier, such as `other:pact-x`, does not count, nor does a further qualifier after the name, such as `pact-x:y`. (te::test_no_context_pact_specialist_frame_defers_as_teammate; unit: tests/test_frame_role.py::TestClassifyFrame::test_pact_specialist_agent_type_alone_is_teammate; unit: tests/test_frame_role.py::TestClassifyFrame::test_foreign_qualified_pact_name_without_teammate_name_is_unknown; unit: tests/test_frame_role.py::TestIsPactSpecialistType::test_other_qualifiers_and_names_are_not; unit: tests/test_frame_role.py::TestIsPactSpecialistType::test_bare_or_pact_qualified_name_is_a_specialist)
- It prints `frame=teammate` for a frame with a non-blank `teammate_name` and a non-lead `agent_type` that names no PACT specialist: an in-process teammate, whose `agent_type` is its member name. (nc::test_in_process_teammate_frame_prints_as_teammate; te::test_no_context_agent_id_frame_defers_as_teammate; unit: tests/test_frame_role.py::TestClassifyFrame::test_non_pact_agent_type_with_teammate_name_is_teammate)
- It prints `frame=teammate` for a frame with a non-blank `teammate_name`, no `agent_type` and no team whose `leadSessionId` is this session. (nc::test_teammate_frame_defers_with_stderr_only)
- It prints `frame=teammate` for a separate-process (tmux) teammate, whose frame carries both a `pact-<name>` `agent_type` and a `teammate_name`. (nc::test_separate_process_teammate_frame_defers_with_stderr_only)
- It prints `frame=lead` for a frame with no `agent_type` whose `session_id` is a team's `leadSessionId`: a lead started without `--agent`. (nc::test_lead_without_agent_type_found_by_team_config_is_lead; cov::test_lead_without_agent_type_or_teammate_name_is_lead_by_team_config)
- It prints `frame=lead` for a frame whose `agent_type` is a lead spelling with surrounding whitespace, such as ` pact-orchestrator `; the lead-side emit stays silent there, so this line is the only report. (unit: tests/test_frame_role.py::TestClassifyFrame::test_padded_lead_agent_type_is_lead)
- The line also prints on a teammate's ordinary no-context completions, at an in-process teammate's turn end (which is not a completion and owes no row), and for tasks with no HANDOFF, so the line alone does not mean a row was lost. (te::test_in_process_turn_end_writes_no_handoff_row_but_still_snapshots; cov::test_no_context_task_without_a_handoff_still_gets_the_token)
- A separate-process (tmux) teammate prints the line on every TaskCompleted, because only a lead persists the session context. (unit: tests/test_session_context_writers_are_lead_only.py::TestSessionInitWriter::test_a_non_lead_start_writes_no_context_file; nc::test_separate_process_teammate_frame_defers_with_stderr_only) That line is not by itself a sign of a lost row and is not a re-dispatch trigger, since a re-dispatch in that frame still has no context: the lead-side emit writes the row when the lead completes the task through `TaskUpdate(status=completed)` (unit: tests/test_lead_side_handoff_emit.py::TestLeadEmits::test_lead_with_handoff_emits_one), and the lead-side failure-log entry is the loss signal.
- It prints nothing in a frame whose `agent_type` is a lead spelling (a lead started with `--agent`); the lead-side emit reports that completion. (nc::test_lead_frame_defers_silently; te::test_no_context_lead_agent_type_frame_prints_nothing_from_the_emitter)
- It prints nothing for a teachback task. (cov::test_emitter_no_context_line_skips_a_teachback_subject)
- It prints nothing for a frame with no `agent_type`, no team whose `leadSessionId` is this session and no `teammate_name`, such as a lead started without `--agent` before its team config exists. (cov::test_no_role_and_no_matching_team_is_unknown_and_silent)
- It prints nothing for a frame whose non-lead `agent_type` names no PACT specialist and that has no `teammate_name`, such as an `Explore` or `general-purpose` subagent. (te::test_no_context_non_pact_subagent_frame_prints_nothing; unit: tests/test_frame_role.py::TestClassifyFrame::test_non_pact_agent_type_without_teammate_name_is_unknown)
- The lead-side emit (`source=task_lifecycle_gate`) prints at `TaskUpdate(status=completed)` from a lead started with `--agent`, once per fire, also when a later lifecycle rule raises. (cov::test_b2_hook_process_defers_with_the_same_token; cov::test_b2_rule_raising_after_the_emit_prints_the_line_once)
- It also prints at each later `TaskUpdate` that writes `metadata.handoff` on a completed task. (cov::test_b2_late_handoff_writes_print_each_time_and_log_once; cov::test_b2_late_handoff_writes_with_a_blank_context_session_id_print_missing_and_log_once; cov::test_b2_late_handoff_write_without_a_context_file_defers_on_a_completed_task)
- It prints nothing for a task with no owner, a teachback or signal task, or a task with no HANDOFF. (unit: nc::test_lead_side_twin_ineligible_completion_does_not_defer)
- It prints nothing in a frame whose `agent_type` is not a lead spelling. (unit: nc::test_lead_side_twin_non_lead_frame_without_journal_is_silent)
- With no context file it reads the task, at a completion and at a later HANDOFF write, from the store of the team whose `leadSessionId` is the hook's `session_id`, and if that store does not hold it, from the task list named by that `session_id`; when neither holds it, it prints nothing. A later HANDOFF write prints only when the task it reads is completed. (cov::test_b2_late_handoff_write_without_a_context_file_defers_on_a_completed_task; cov::test_b2_no_context_reads_the_one_candidate_store_holding_the_task; cov::test_b2_no_context_reads_the_team_store_before_the_session_store; cov::test_b2_no_context_reads_only_the_named_store; cov::test_b2_no_context_reads_a_store_reached_by_two_spellings) It reads the store the same way when the `TaskUpdate` response carries the task without metadata. (cov::test_b2_response_task_without_metadata_reads_the_store; nc::test_lead_side_twin_keeps_a_response_task_with_metadata_on_a_store_miss) A whitespace-only `session_id` reads no store, even when a team's `leadSessionId` has that value. (unit: cov::test_no_context_lookup_reads_nothing_for_a_whitespace_session_id)

The failure log (`<config>/pact-sessions/_session_init_failures.log`, where `<config>` is `$CLAUDE_CONFIG_DIR` or `~/.claude`):

- Only the lead-side emit writes a `handoff_emit_deferred` entry; the emitter writes none. (nc::test_lead_frame_defers_silently; nc::test_in_process_teammate_frame_prints_as_teammate; cov::test_b2_hook_process_defers_with_the_same_token)
- An entry signals a lost row only for a task completed in a lead started with `--agent`. These losses write no entry, so no entry does not mean no row was lost:
  - a teammate that completes its own task before the context is persisted; the emitter's `frame=teammate` line is its only report (te::test_teammate_self_completion_without_a_journal_path_is_reported_by_the_emitter). A separate-process teammate never has the context, and the lead-side emit stays silent in its frame (unit: tests/test_canonical_journal_frame_gate.py::TestLeadSideAgentHandoffSite::test_arm_d_tmux_teammate_stays_silent);
  - a completion in a lead started without `--agent`; the emitter's `frame=lead` line is its only report (unit: nc::test_lead_side_twin_non_lead_frame_without_journal_is_silent; nc::test_lead_without_agent_type_found_by_team_config_is_lead);
  - in a lead started with `--agent` and no context file: a completion whose task neither candidate store holds; it prints no line (cov::test_b2_no_context_reads_the_one_candidate_store_holding_the_task);
  - a lead-side fire whose stdin has no `session_id`, or a blank one; it prints no line (cov::test_b2_no_context_with_a_blank_session_id_reads_no_store; cov::test_b2_no_session_id_with_the_task_in_the_response_does_not_defer).
- The entry holds `classification` = `handoff_emit_deferred`, `error` = the stderr line cut at 200 characters, the hook's `cwd`, and no `source`; that `error` is the line the hook printed to stderr, cut at 200 characters, so it holds the whole `task_id` only when the id fits: up to 95 characters with `reason=session_context_missing` and up to 88 with `reason=session_context_no_project_dir`. A longer id is cut in `error`; `dedupe_key` still hashes the full id. (cov::test_b2_hook_process_defers_with_the_same_token; cov::test_b2_a_second_task_gets_its_own_entry; cov::test_both_writers_render_the_task_id_the_same; unit: tests/test_failure_log.py::TestAppendRecordFormat::test_truncates_error_to_200_chars)
- It also holds `dedupe_key`, a 64-character sha256 hex. (cov::test_b2_two_sessions_deferring_one_task_id_log_two_entries)
- `dedupe_key` is the sha256 of the hook's stdin `session_id`, the source hook and the task's journal-form `task_id`, uncut (cov::test_b2_raw_ids_with_one_journal_form_log_one_entry; cov::test_b2_two_sessions_deferring_one_task_id_log_two_entries; unit: cov::test_note_deferral_keeps_one_entry_per_source; cov::test_b2_task_ids_sharing_a_long_prefix_log_two_entries; unit: tests/test_failure_log.py::TestAppendRecordFormat::test_dedupe_key_is_hashed_whole_not_cut; unit: tests/test_failure_log.py::TestAppendRecordFormat::test_dedupe_key_with_a_lone_surrogate_writes_one_entry). A task id with no journal form, such as `..`, is keyed by its raw value instead, so two such ids get two entries and a repeat of one id gets one. (unit: cov::test_note_deferral_keeps_distinct_unjournalable_ids_apart) While an entry with the same classification and `dedupe_key` is among the 99 newest in the log (the entries an append keeps), a later deferral adds none, also when several hooks append at once, though its stderr line still prints (cov::test_b2_two_completions_without_a_context_file_print_twice_and_log_once; cov::test_b2_late_handoff_writes_print_each_time_and_log_once; unit: tests/test_failure_log.py::TestAppendRecordFormat::test_dedupe_key_skips_only_a_repeat_of_the_same_classification; unit: tests/test_failure_log.py::TestRotation::test_dedupe_ignores_an_entry_the_rotation_drops; unit: tests/test_failure_log.py::TestConcurrency::test_concurrent_repeats_of_one_dedupe_key_log_once).
- A different session gets its own entry for the same task id. (cov::test_b2_two_sessions_deferring_one_task_id_log_two_entries)
- A different task id gets its own entry, also when two ids share a long prefix. (cov::test_b2_a_second_task_gets_its_own_entry; cov::test_b2_task_ids_sharing_a_long_prefix_log_two_entries)
- A different source hook gets its own entry. (unit: cov::test_note_deferral_keeps_one_entry_per_source)
- Through the real lead-side emit, a fire whose stdin has no `session_id`, or a blank or whitespace-only one, does not defer at all: no line and no entry, even when the `TaskUpdate` response carries the task. (cov::test_b2_no_context_with_a_blank_session_id_reads_no_store; cov::test_b2_no_session_id_with_the_task_in_the_response_does_not_defer)
- A direct `note_deferral` call with no `session_id` writes no `dedupe_key` and appends on every call. (unit: cov::test_note_deferral_without_a_session_id_appends_every_call)
- The log is a bounded ring buffer. (unit: tests/test_failure_log.py::TestRotation::test_rotation_caps_at_max_entries)

Recovery:

- PACT does not retry inside the hook. (unit: wp::test_no_context_fire_does_not_retry_inside_the_hook)
- Once the context is persisted, re-dispatching TaskCompleted from a frame whose `agent_type` is a lead spelling or absent writes the row exactly once; a further re-dispatch writes nothing. (nc::test_redispatch_after_the_context_persists_emits_exactly_once; te::test_lead_without_agent_type_keeps_the_emit)
- A re-dispatch from an in-process teammate frame on an owned task writes no row (te::test_in_process_turn_end_writes_no_handoff_row_but_still_snapshots); the lead-side emit writes it when the task is completed through `TaskUpdate(status=completed)` (te::test_teammate_self_completion_through_the_real_gate_writes_exactly_one_row; te::test_subagent_frame_steps_aside_and_the_gate_writes_the_row).
- An in-process teammate that completed its own task before the context was persisted recovers by re-writing `metadata.handoff` once the context exists: that writes the row once, and re-writing the identical HANDOFF again writes nothing. (te::test_self_completion_without_a_journal_path_recovers_by_a_handoff_rewrite)
- A HANDOFF on an owned task in a resolved task store that is never completed gets no row from an in-process teammate or Agent-tool subagent frame. (te::test_in_process_turn_end_writes_no_handoff_row_but_still_snapshots; unit: tests/test_handoff_write_after_completion_backstop.py::TestBackstopScoping::test_no_emit_when_task_not_yet_completed)
- A teachback task's HANDOFF on an owned task in a resolved task store gets no row from an in-process teammate or Agent-tool subagent frame, because the lead-side emit never writes a teachback task. (te::test_in_process_turn_end_writes_no_handoff_row_but_still_snapshots; unit: tests/test_lead_side_handoff_emit.py::TestEmitEligibilityMirrorsB1::test_teachback_subject_no_emit)
- An unowned task, a frame with no team config, or a task the emitter reads with no resolved task store still gets a row at that frame's TaskCompleted fire, completed or not. (te::test_unowned_task_keeps_the_emit; te::test_agent_id_frame_with_no_team_config_keeps_the_emit; te::test_no_resolved_store_keeps_the_in_process_emit)

## Full Documentation

For installation options, detailed features, examples, and technical reference:
**[github.com/Synaptic-Labs-AI/PACT-Plugin](https://github.com/Synaptic-Labs-AI/PACT-Plugin)**

## Reference

- [Protocols](protocols/) — 22 coordination protocols (scope detection, algedonic signals, audit, state recovery)
- [Algedonic Signals](protocols/algedonic.md) — Emergency escalation protocol
- [Communication Charter](protocols/pact-communication-charter.md) — Async-at-idle-boundary inter-agent delivery model
- [Completion Authority](protocols/pact-completion-authority.md) — Lead-only completion + Task A+B dispatch shape
- [Concurrent Audit](protocols/pact-audit.md) — Auditor observation cycles and structural verification discipline
- [State Recovery](protocols/pact-state-recovery.md) — Resume + recovery semantics across sessions
- [S5 Policy](protocols/pact-s5-policy.md) — Non-negotiable rules layer (security, quality, ethics, integrity)
- [S4 Tension](protocols/pact-s4-tension.md) — Strategic-vs-operational tension management
- [VSM Glossary](reference/vsm-glossary.md) — Viable System Model terminology in PACT context

## License

MIT — See [LICENSE](../LICENSE)
