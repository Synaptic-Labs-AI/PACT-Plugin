# PACT — Orchestration Harness for Claude Code

> **Version**: 4.9.6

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
- **12 Commands** — From full orchestration (`/PACT:orchestrate`) to quick single-specialist fixes (`/PACT:comPACT`), plus pause/resume (`/PACT:pause`) and pin-memory management (`/PACT:pin-memory`, `/PACT:prune-memory`)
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
/PACT:pause                       # Consolidate memory, persist state, shut down teammates
```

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

When a task completes before the session context file exists, PACT cannot write the task's `agent_handoff` journal row. The hook then exits 0 with suppressed output and prints one line to stderr:

```
PACT handoff emit deferred: reason=session_context_unavailable frame=<lead|teammate> source=<agent_handoff_emitter|task_lifecycle_gate> task_id=<id>
```

| Field | Values |
|---|---|
| `reason` | Always `session_context_unavailable`. |
| `frame` | `lead`: the lead's session, which includes an in-process teammate (it shares the lead's session). `teammate`: a frame with a `teammate_name` that no team config matches to the lead's session: a separate-process (tmux) teammate, or an in-process teammate whose team config is missing or names an out-of-date lead session. |
| `source` | `agent_handoff_emitter`: the TaskCompleted hook. `task_lifecycle_gate`: the lead-side emit at `TaskUpdate(status=completed)`. |
| `task_id` | The task id in the form the journal stores it (path separators, `..` and control characters removed), so a line groups with its row; `unknown` when the id is missing or empty, or when nothing printable is left once those characters are removed (for example an id made only of control or invisible characters). |

When it prints:

- `agent_handoff_emitter` prints on every TaskCompleted fire with no session context except for a teachback task (its `task_subject` is a teachback subject). It cannot read the task, so the line does not prove the task carried a HANDOFF. TaskCompleted also fires at an in-process teammate's turn end, which prints `frame=lead` and is not a completion: a line shows a lost row only when the task is completed and has no row.
- `task_lifecycle_gate` prints only at a `TaskUpdate(status=completed)` from a lead started with `--agent` (its `agent_type` is a PACT lead spelling), and only for a completion that would have written a row: the task has an owner, is not a teachback or signal task, and carries a HANDOFF. It always prints `frame=lead`. With no session context it finds the task in the team whose `config.json` `leadSessionId` is the hook's `session_id`, or else in the task list named by that `session_id`; when neither exists, or both exist and differ, it prints nothing.
- A frame with no PACT lead `agent_type`, no team whose `leadSessionId` is this session, and no `teammate_name` prints nothing. That includes a lead started without `--agent` before its team config exists, so a row it loses then leaves no line.
- One completion can print several lines, one per TaskCompleted fire plus one from the lead-side emit. Group them by `task_id`.

Failure log: only `task_lifecycle_gate` writes it, once per completion, alongside its stderr line: one JSONL entry appended to `<config>/pact-sessions/_session_init_failures.log` (100-entry ring buffer), where `<config>` is `$CLAUDE_CONFIG_DIR` or `~/.claude`. The entry has `classification` = `handoff_emit_deferred`, `error` = the stderr line, the hook's `cwd`, a UTC `ts`, and no `source`. Claude Code does not show exit-0 stderr, so under plain Claude Code this entry is the only lasting record, and only an `--agent` lead's eligible completion leaves one.

What a host may do:

- Once the session context is persisted, re-dispatching TaskCompleted for the task from the frame that printed the line is safe (for a `source=task_lifecycle_gate` line, use the lead's frame). No emitted-marker was claimed, so a re-dispatch writes at most one row, and the content-keyed marker turns any further re-dispatch into a no-op.
- A re-dispatch writes the row for a frame whose `agent_type` is a PACT lead spelling or absent, and for an in-process teammate whose team config is missing (`frame=teammate`).
- A re-dispatch writes no row for a tmux teammate, for an in-process teammate (`frame=lead`, or `frame=teammate` when its team config names an out-of-date lead session), or for a task with no HANDOFF. For those frames the lead-side emit writes the row when the lead completes the task with `TaskUpdate(status=completed)`.
- An in-process teammate that completes its own task before the session context is persisted gets no row at completion. Only the emitter's stderr line records it: the lead-side emit does not run, no failure-log entry is written, and re-dispatching TaskCompleted writes no row. To write the row, once the session context is persisted, re-write the task's `metadata.handoff` with `TaskUpdate` from the lead or that teammate; the post-completion write emits the row once.
- A HANDOFF stored on a task that is never completed gets no row, and the HANDOFF harvest does not recover it: the harvest reads completed tasks only. A task nobody completed is not accepted work.
- PACT does not retry inside the hook.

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
