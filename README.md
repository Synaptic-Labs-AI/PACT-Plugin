# PACT — Orchestration Harness for Claude Code

> **Stop vibe coding. Start orchestrating.** PACT turns a single Claude Code session into a managed team of specialist AI agents that prepare, design, build, and test your code systematically.

## The Problem

You ask Claude Code to build a feature. It starts coding immediately — no research, no design, no plan. Halfway through, it loses context and starts guessing. You end up with code that sort of works but wasn't thought through.

This is **vibe coding**: one AI trying to do everything at once, with no structure and no memory.

## The Solution

PACT turns one AI into a coordinated dev team. Instead of a single Claude guessing at everything, **12 specialist agents** plus an orchestrator handle what they're best at — research, architecture, implementation, concurrent audit, testing — through a systematic **Prepare, Architect, Code, Test** cycle.

| Without PACT | With PACT |
| --- | --- |
| AI starts coding immediately | Research and planning happen first |
| Context lost mid-task | Each specialist gets a fresh context window |
| One agent guesses at everything | Dedicated researchers, architects, coders, auditors, testers |
| No memory between sessions | Persistent memory system across sessions |
| No durable workflow state | Append-only session journal survives compaction and task GC |
| Same mistakes repeated | Lessons learned are captured and reused |

---

## Quick Start

> **Prerequisite:** PACT requires [Agent Teams](#enabling-agent-teams), which is experimental and disabled by default. Add `"CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "1"` and `"CLAUDE_CODE_ENABLE_TODO_TOOLS": "1"` to the `"env"` section of your `~/.claude/settings.json` before installing. The first enables Agent Teams. The second restores the task tools PACT must have to bootstrap.

**1. Install the plugin**

```
/plugin marketplace add Synaptic-Labs-AI/PACT-Plugin
/plugin install PACT@pact-plugin
```

**2. Set up the orchestrator** ([detailed options below](#installation))

```
cp ~/.claude/plugins/cache/pact-plugin/PACT/*/CLAUDE.md ~/.claude/CLAUDE.md
```

**3. Allow team file access** (prevents permission prompts during agent operations)

Add team directory access and PACT permission allow rules to your `~/.claude/settings.json` — see [Enabling Agent Teams](#enabling-agent-teams) for the full settings block.

**4. Restart Claude Code and go**

```
/PACT:orchestrate Build user authentication with JWT
```

> See [full installation](#installation) for all options including auto-updates.

### Loading PACT at session start

PACT is delivered through the `--agent` flag — `claude --agent PACT:pact-orchestrator` launches Claude Code with the orchestrator persona loaded directly. Two convenience options:

**Per-project: `.claude/settings.json` convention**

Add the agent setting to your project's `.claude/settings.json` so every session in that repo opens with the orchestrator persona:

```json
{
  "agent": "PACT:pact-orchestrator"
}
```

Plain `claude` in the project root then loads PACT automatically.

**Global: bundled `pact` shell script (recommended for global use)**

The plugin ships a ready-to-use launcher script at `pact-plugin/bin/pact`. Symlink it onto a directory on your `PATH`:

```
ln -s "$HOME/.claude/plugins/cache/pact-plugin/PACT/<version>/pact-plugin/bin/pact" \
      "$HOME/.local/bin/pact"
```

(Replace `<version>` with the installed version — check via `ls ~/.claude/plugins/cache/pact-plugin/PACT/`.)

Then `pact` (with any flags `claude` accepts) launches a PACT-loaded session from anywhere. The script is a thin wrapper around `claude --agent PACT:pact-orchestrator "$@"`.

**Upgrade and trust-model notes for the symlink pattern**:

- The symlink target is **version-pinned** — after a plugin upgrade, the old version directory is removed and the symlink dangles. Re-create the symlink after each minor/major upgrade by re-running the `ln -s` above with the new `<version>`. (For automatic upgrade-resilience, wait for the first-class CLI wrapper roadmapped below, or use the shell-function alternative.)
- The symlink **follows plugin updates atomically** — whatever `bin/pact` ships in the next plugin version becomes your `pact` command on next invocation. This is convenient (auto-patching ergonomic improvements) but it means a compromised plugin distribution would auto-execute on next `pact` invocation. Trade-off: symlink follows updates / shell function (or manual copy) is one-shot tamper-evident. Symlink is reasonable as default for the same reason the rest of the plugin tree is — the entire plugin cache is user-trust-bounded — but it's a documented choice, not unstated default.

**Global: alternative `pact()` shell function**

If you prefer not to symlink, add this to your `~/.zshrc` or `~/.bashrc`:

```
pact() { claude --agent PACT:pact-orchestrator "$@"; }
```

Same effect as the symlinked script.

> **Roadmap**: Install automation, a manpage, and package-manager integration remain unbuilt and unscheduled. The launcher script and shell function above are the supported paths.

---

## See It In Action

*Simplified for illustration. Actual output varies by task and project.*

### Building a feature from scratch

```
You:   "I need user authentication with JWT tokens"

PACT:  [PREPARE]   Researching JWT best practices, library options, security patterns...
       [ARCHITECT]  Designing auth flow, token structure, middleware, refresh strategy...
       [CODE]       Backend coder implementing AuthService, JWT middleware, token rotation...
                    Auditor observing concurrently for architecture drift...
       [TEST]       Test engineer verifying login, refresh, expiration, edge cases...

Result: Production-ready auth system — researched, designed, built, audited, tested.
```

### Quick fix with a single specialist

```
You:   /PACT:comPACT backend Fix the null check in validateToken

PACT:  [Backend Coder] Analyzed the issue, fixed null check, added guard clause,
       verified build passes. Done.
```

### Planning before building

```
You:   /PACT:plan-mode Design a caching strategy for our API

PACT:  [Preparer]  Researching Redis vs Memcached vs in-memory options...
       [Architect]  Designing cache invalidation strategy, TTL policies...
       [Database]   Analyzing query patterns for optimal cache keys...

       Plan saved to docs/plans/api-caching-plan.md — ready for your approval.
```

---

## How It Works

### The PACT cycle

Every task flows through four phases, each handled by the right specialist:

```
┌─────────────────────────────────────────────────────────────┐
│                    /PACT:orchestrate                        │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│   PREPARE ──► ARCHITECT ──► CODE ──► TEST                   │
│      │            │           │         │                   │
│      ▼            ▼           ▼         ▼                   │
│   Research    Design      Implement   Verify                │
│   Docs        Blueprint   Backend     Unit tests            │
│   APIs        Contracts   Frontend    Integration           │
│   Context     Schema      Database    E2E tests             │
│                           ↑                                 │
│                       Auditor observes concurrently         │
│                                                             │
└─────────────────────────────────────────────────────────────┘
```

The orchestrator manages the cycle, delegating each phase to the appropriate specialist. Simple tasks get light process (`/PACT:comPACT`); complex tasks get the full ceremony (`/PACT:orchestrate`). PACT scales its rigor to match the complexity of the work.

### The specialist team

| Agent | What They Do |
| --- | --- |
| **Preparer** | Research, gather requirements, read docs |
| **Architect** | Design systems, create blueprints, define contracts |
| **Backend Coder** | Implement server-side logic, APIs, middleware |
| **Frontend Coder** | Build user interfaces, client-side logic |
| **Database Engineer** | Design schemas, optimize queries, migrations |
| **DevOps Engineer** | CI/CD, Docker, infrastructure, build systems |
| **n8n Specialist** | Build workflow automations |
| **Test Engineer** | Write and run comprehensive tests |
| **Security Engineer** | Adversarial security code review |
| **QA Engineer** | Runtime verification, exploratory testing |
| **Auditor** | Concurrent observation during CODE — catches architecture drift before it compounds |
| **Secretary** | Research assistant, knowledge distiller, context preservation |

> **About the Auditor**: The Auditor is architecturally distinct from every other specialist. It runs **concurrently** during the CODE phase rather than sequentially, performing observation cycles via `git diff` and Read (not messaging) to minimize coder disruption. It emits structural signals — GREEN (on track), YELLOW (worth noting), RED (intervene now) — based on diff-verifiable evidence, not coder self-attestation. Concurrent audit during code generation is uncommon in agentic dev tools, and the Auditor's structural verification discipline ensures GREEN signals trace back to actual diff content rather than agreeable prose. See [`protocols/pact-audit.md`](pact-plugin/protocols/pact-audit.md) for the full protocol.

---

## Commands

| Command | Purpose | When to Use |
| --- | --- | --- |
| `/PACT:orchestrate` | Full multi-agent workflow | New features, complex tasks |
| `/PACT:comPACT` | Single specialist, light process | Quick fixes, focused tasks |
| `/PACT:plan-mode` | Planning consultation (no code) | Before complex implementations |
| `/PACT:rePACT` | Nested PACT cycle for sub-tasks | Complex sub-problems during CODE |
| `/PACT:imPACT` | Triage when blocked | Hit a blocker, need help deciding |
| `/PACT:peer-review` | Commit, PR, multi-agent review | Ready to merge |
| `/PACT:bootstrap` | Session-start ritual after `--agent` loads | Invoked automatically; manual override available |
| `/PACT:pause` | Consolidate memory, persist state, shut down teammates | PR open but not ready to merge; end of day |
| `/PACT:wrap-up` | Full end-of-session cleanup (worktree, tasks, session decision) | Ending a work session |
| `/PACT:pin-memory` | Pin critical context permanently | Gotchas, key decisions to preserve |
| `/PACT:prune-memory` | Interactively evict an existing pin | When `pin_caps_gate` blocks a new pin |
| `/PACT:telegram-setup` | Set up Telegram notifications | Interact with sessions from mobile |
| `/PACT:auto-mode` | On-demand unattended run loop, one job at a time; requires `.pact/auto-mode.toml` on the repository's default branch | Take queued work to an open PR or a parked item; never merges |

`/PACT:auto-mode` requires the repository to provide a `.pact/auto-mode.toml` policy on its default branch: required keys `schema_version` (`1`), `motions`, `open_pr_cap`, `trusted_authors`, `checks`, `judges`, `boundary_extra_paths`, `rules`; optional `security_source`, `security_label`, `motion_labels`, `climb_targets`, `main_red_local_checks`. The `.pact/auto-mode.toml` in the PACT-Plugin repository is the example; its shipped PACT-Plugin policy is conservative — nearly every tracked path is boundary-classified (built-in boundary classes such as `secrets`, `data_deletion_or_migration`, `permissions`, `billing`, `ci_scripts_instructions` and `releases`, plus policy `judges` and `policy_extra`/`boundary_extra_paths`), so `lint-gate`'s PR-side paths are effectively inert for existing tracked paths (only a newly added path outside the covered classes can reach it, and it still runs under `check --main`); consumers write their own policy for a permissive setup. The shipped `lint-gate` check needs `ruff` on `PATH`: the fresh detached check worktree symlinks the main checkout's `.venv` in when present, and the shipped `lint-gate` check's own run command prepends `.venv/bin` to `PATH`, so it works without a global `ruff`; with no `.venv` and no other `ruff` on `PATH`, `verify-local-lint-gate.sh` exits 2 (recorded as `check_failed`). When `main_red_local_checks` is true, a failing or un-runnable local check (recorded as `check_failed`) also makes main health red even when GitHub check-runs are green, so `select` proposes a `main-red` item ahead of the queue.

### comPACT examples

Target a specific specialist directly:

```
/PACT:comPACT backend   Fix the authentication bug
/PACT:comPACT frontend  Add loading spinner to submit button
/PACT:comPACT database  Add index to users.email column
/PACT:comPACT test      Add unit tests for payment module
/PACT:comPACT architect Should we use microservices here?
/PACT:comPACT prepare   Research OAuth2 best practices
```

---

## Features

### Specialist agents

Twelve agents plus an orchestrator, with distinct expertise — from research to security to concurrent audit. Each gets a fresh context window, so no single agent is overloaded.

### Persistent memory

A local SQLite database with vector embeddings and graph-linked memories. Decisions, lessons, and context persist across sessions — PACT remembers what worked and what didn't. Memory updates support scalar replacement and additive list merge, so `lessons_learned` grows monotonically rather than overwriting.

### Durable workflow state

A per-session append-only journal records every phase transition, agent dispatch, handoff, and commit. The journal survives context compaction, Claude Code task garbage collection, and crashes — so workflow state is recoverable even when the task system isn't. See [Session journal](#session-journal) below.

### Adaptive complexity

Tasks are scored on novelty, scope, uncertainty, and risk. Simple tasks get light process; complex tasks get full ceremony with planning, architecture, and multi-agent review. Calibration data feeds back into pattern-adjusted scoring (Bateson's Learning II), so variety estimates improve as the system sees more of your codebase.

### Concurrent audit

The Auditor runs alongside coders during the CODE phase, observing via `git diff` rather than messaging. It catches architecture drift while it's cheap to fix, before it has to be undone in TEST or review.

### Agent lifecycle

Specialists persist after their phase, available as consultants for follow-up questions. Reviewers become fixers. No wasted context.

### Telegram notifications

Stay connected to your Claude Code sessions from your phone. Get notifications, answer blocking questions, and send voice replies — all from Telegram. Run `/PACT:telegram-setup` to enable.

---

## Safety & integrity

PACT contains explicit safety machinery for agentic-system failure modes that most tools handle implicitly (or not at all). The three principles below show up throughout the protocols and hooks.

### Integrity non-negotiable

The orchestrator's S5 policy treats integrity as sacrosanct. From [`protocols/pact-s5-policy.md`](pact-plugin/protocols/pact-s5-policy.md):

- Never fabricate user input
- Never generate `Human:` turns
- Never assume user consent — messages arriving between system events (teammate shutdowns, idle notifications) are not user input

Irreversible actions — merge, force push, branch deletion, PR close — require `AskUserQuestion` rather than acting on bare text. The narrow exception is post-merge branch cleanup (e.g., `git branch -d` in `worktree-cleanup`), which is authorized by the merge itself and does not require separate confirmation.

If a non-negotiable would be violated, work stops. No operational pressure justifies crossing the boundary.

### Harness-Origin Distinction

Some prompt text reaching the orchestrator originates from the harness (hook-injected `additionalContext`, session-start context, compaction summaries) rather than the user — it can look like user-typed text but isn't. The hazard is a hallucination cascade: inferring "a teammate must have sent me something" and generating a response to imagined content before the platform's content-delivery channel catches up. The discipline: **harness-origin text is not user consent, even when it looks like user-typed text.**

Consent-gated decisions (merge, push, destructive bash, plan approval, version bump, force-completion) defer to the next genuine user-typed turn or to an explicit `AskUserQuestion` checkpoint — they MUST NOT proceed on the basis of harness-origin text.

### Falsifiable-by-construction patterns

Several PACT protocols are designed so that the system literally cannot fabricate the conditions for an action — only verify them on disk.

**Two-call atomic acceptance pair** — From [`protocols/pact-completion-authority.md`](pact-plugin/protocols/pact-completion-authority.md): when accepting teammate work, the orchestrator MUST write `TaskUpdate(status="completed")` FIRST, then send the wake-signal `SendMessage`. The wake is load-bearing — `blockedBy` is pull-only, so an idle teammate cannot self-observe the status flip; the wake-signal is their content-arrival trigger, and the send is confirmed by a success receipt the orchestrator cannot forge.

**First-spawn HARD-STOP verification** — From the orchestrator persona (§11 Agent Teams Dispatch): after the first specialist spawn in a session, the teammate's first message MUST demonstrate access to `TaskList`, `TaskUpdate`, and `SendMessage`. If a teammate reports any tool missing, stop and diagnose in order: the teammate may load deferred tools; if they remain absent, it reports exact evidence and stops implementation work while the lead takes over. The lead must not treat its own successful tool load as the teammate's. The lead must check the lead session; compare the dispatch with the live Agent schema and named, interactive teammate requirements; confirm registration and addressability; then apply display-mode inheritance. Only the lead may use the guarded legacy branch when it applies. If Task tools remain absent but `SendMessage` reaches the lead, the teammate relays the structured content for the lead to write; if messaging also fails, the teammate stops and the lead reports the team-formation/messaging blocker. Do not assume malformed dispatch or start with a respawn.

**Structural verification discipline** — From [`protocols/pact-audit.md`](pact-plugin/protocols/pact-audit.md): before emitting GREEN on a structural acceptance criterion, the Auditor MUST verify the claim against `git diff` ground truth. Pattern-matching on HANDOFF prose, commit messages, or coder self-attestation is not sufficient evidence — four internally-consistent layers of prose can all be wrong together. The diff is evidence; prose is retrieval aid.

---

## Under the Hood

PACT is built on the **Viable System Model** (VSM), a cybernetics framework for designing organizations that can adapt and survive. Each layer handles a distinct concern so the system stays coherent as complexity grows:

- **S1 (Operations)**: Specialist agents doing the actual work — each autonomous within their domain
- **S2 (Coordination)**: Protocols preventing agents from stepping on each other's work
- **S3 (Control)**: The orchestrator managing current execution — tracking progress, clearing blockers
- **S3\* (Audit)**: Independent ground-truth observation — approximated through the Auditor and risk-tiered testing
- **S4 (Intelligence)**: Strategic assessment — is the plan still valid? Should we adapt?
- **S5 (Policy)**: Non-negotiable rules — security, quality, ethics, integrity — that no operational pressure overrides

For canonical VSM terminology in the PACT context, see [`reference/vsm-glossary.md`](pact-plugin/reference/vsm-glossary.md).

### Hooks (automation)

PACT registers hooks across 11 Claude Code event surfaces, including `SessionStart`, `UserPromptSubmit`, `PreCompact`, `PostCompact`, `PreToolUse`, `PostToolUse`, `SubagentStart`, `SubagentStop`, `SessionEnd`, `TaskCompleted`, and `TeammateIdle`. Selected hooks:

| Hook | Trigger | Purpose |
| --- | --- | --- |
| `session_init.py` | SessionStart | Initialize PACT environment, generate team, restore prior session |
| `bootstrap_gate.py` | PreToolUse | Inject session-start ritual directive on first turn |
| `validate_handoff.py` | SubagentStop | Verify HANDOFF output quality |
| `track_files.py` | PostToolUse (Edit/Write/Bash) | Track files for memory graph, and clear the pin-staleness marker when the condition clears |
| `agent_handoff_emitter.py` | TaskCompleted | Write `agent_handoff` event to session journal |
| `dispatch_gate.py` | PreToolUse (Agent) | Catch malformed teammate spawns at dispatch time |
| `pin_caps_gate.py` | PreToolUse (Edit/Write) | Enforce caps on CLAUDE.md pinned-memory section |
| `postcompact_archive.py` | PostCompact | Archive pre-compaction state for recovery |

**What the hooks cost you per shell call.** `track_files.py` is registered for `Bash` as well as for Edit and Write, because the pin archive command writes through a script and emits no Edit or Write event. So this hook starts one process on each shell call in each session. Measured twice on developer machines, 20 sequential runs each: the hook process took a median of 48.9 ms against a bare-interpreter control of 13.8 ms in one run, and 100.8 ms against 38.9 ms in the other. The absolute figures do not cross machines, and these two runs differ by roughly a factor of two. What holds across the two is the shape: the hook costs about three times a bare interpreter start. Read that against the load that was there before, because a cost with no baseline reads as a new category. A shell call started 5 hook processes before this registration and starts 6 after. Counting rule for that pair: one process for each command entry in a `PreToolUse` or `PostToolUse` group of `hooks.json` whose matcher admits `Bash`, with an absent matcher key read as match-all. A shell call raises those two events and no others, so a count over all event types is a different population and gives a larger number.

See [`pact-plugin/hooks/hooks.json`](pact-plugin/hooks/hooks.json) for the full registration matrix, which registers 25 distinct hook scripts; the [`hooks/`](pact-plugin/hooks/) directory holds those plus 2 co-located helper modules (`pin_caps.py`, `staleness.py`) — 27 top-level `.py` files in all — alongside `shared/` utilities and a `refresh/` subsystem for transcript replay and checkpoint reconstruction.

### Protocols

Twenty-two protocols cover agent communication, phase transitions, scope detection and decomposition, completion authority, teachback, algedonic signals, variety management, audit, and state recovery. They are loaded lazily by the orchestrator via cross-references — only the protocols relevant to the current situation enter the context window. See [`protocols/pact-protocols.md`](pact-plugin/protocols/pact-protocols.md) for the index, and [`protocols/`](pact-plugin/protocols/) for individual files.

### Session journal

PACT maintains a per-session append-only JSONL journal at `~/.claude/pact-sessions/{slug}/{session_id}/session-journal.jsonl`. Implementation in [`pact-plugin/hooks/shared/session_journal.py`](pact-plugin/hooks/shared/session_journal.py).

- **Schema-versioned events** with per-type required-field validation. Event types include `session_start`, `session_end`, `session_paused`, `session_consolidated`, `variety_assessed`, `phase_transition`, `checkpoint`, `agent_dispatch`, `agent_handoff`, `commit`, `s2_state_seeded`, `review_dispatch`, `review_finding`, `remediation`, `pr_ready` (see [`pact-plugin/hooks/shared/session_journal.py`](pact-plugin/hooks/shared/session_journal.py) for the complete registry of 16 types)
- **Append-only with `fcntl.flock(LOCK_EX)`** advisory locking around short-write loops to handle concurrent hooks + orchestrator CLI calls safely
- **Tail-window reverse scan** (32 KB) for fast `read-last` operations; falls back to full-file slurp when needed
- **Best-effort durability** — no `fsync` per write (hot path), but cross-process visibility is immediate after lock release
- **Single-host scope** — advisory locks don't cross machines, which is fine because `pact-sessions` is per-host already

The journal is the durable backbone of workflow state. It survives context compaction, Claude Code task garbage collection, `TeamDelete`, and crashes. The wrap-up command harvests journal events to pact-memory before session close; the session directory, journal included, is removed 30 days after the newest modification time of the directory or of a file or folder directly inside it, or 180 days after that time for a session that was paused or refreshed. A directory past its limit is kept while its journal holds HANDOFFs not yet consolidated to memory.

Knowledge memory (pact-memory) and workflow state (session journal) are intentionally separate: pact-memory captures durable lessons and decisions; the journal captures where the workflow is right now and what artifacts have been produced. The [`pact-state-recovery.md`](pact-plugin/protocols/pact-state-recovery.md) protocol documents the recovery hierarchy across both.

### Conversation Theory

PACT uses Gordon Pask's Conversation Theory to ensure shared understanding between agents. Every specialist dispatch creates a Task A (teachback) + Task B (work) pair with `blockedBy=[A]`. The teammate writes `metadata.teachback_submit` restating their understanding, idles on `awaiting_lead_completion`, and waits. The orchestrator reviews the teachback against the dispatched task, then accepts via a two-call atomic pair (`TaskUpdate(A, completed)` first, then the wake-signal `SendMessage`), which auto-unblocks Task B. Misunderstandings surface before they propagate. Full protocol in [`pact-ct-teachback.md`](pact-plugin/protocols/pact-ct-teachback.md).

---

## Requirements

- **Claude Code** (the CLI tool): `npm install -g @anthropic-ai/claude-code`
- **Agent Teams enabled** (see [Enabling Agent Teams](#enabling-agent-teams) below)
- **Python 3.12+** (for memory system and hooks). Hooks launch on your host's `python3` whatever version it is — on a host whose bare `python3` is older than 3.12, a hook using 3.12 syntax exits 1 at parse time and deny-shaped hooks fail open. Migrate the interpreter before relying on hooks; pre-3.12 hosts are out of support, not protected.
- **macOS or Linux** (Windows support coming soon)

### Enabling Agent Teams

> **Required since PACT v3.0.** PACT's specialist agents run as an Agent Team — a coordinated group of Claude Code instances with shared tasks and inter-agent messaging. Agent Teams are experimental in Claude Code and **disabled by default**.

Add the following to your `settings.json` (global `~/.claude/settings.json` or project-level `.claude/settings.json`):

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

The `env` settings enable Agent Teams and restore the task tools PACT must have to bootstrap. The `permissions.additionalDirectories` entries allow agents to access team coordination files in `~/.claude/teams/` and session journals in `~/.claude/pact-sessions/` without permission prompts. The `permissions.allow` rules prevent recurring prompts for agent memory, session state, and Telegram config file operations.

> **Note:** If you set `CLAUDE_CONFIG_DIR`, the `agent-memory`, `teams` and `pact-sessions` entries above mean those directories inside `$CLAUDE_CONFIG_DIR`, so write those entries with that directory in place of `~/.claude`, and in an `allow` rule start an absolute path with `//`, as in `Write(//opt/claude/agent-memory/**)`. The `pact-memory` and `pact-telegram` rules keep `~/.claude` either way, because PACT's memory database and Telegram config live under your home directory by default, and `CLAUDE_CONFIG_DIR` does not move them. PACT's hooks also keep session tracking in `pact-memory/session-tracking` inside the config directory, which needs no permission rule. With `CLAUDE_CONFIG_DIR` set, the global settings file is `$CLAUDE_CONFIG_DIR/settings.json`.

> **Host requirement:** the host's shell must be able to reach the Claude config directory (`~/.claude`, or `$CLAUDE_CONFIG_DIR` when set), including its `agent-memory`, `teams`, `tasks`, `pact-sessions` and `protocols` directories and, on a default install, its `plugins` directory, because PACT's instructions read those from the shell. With `CLAUDE_CONFIG_DIR` set, the shell must also reach `~/.claude/pact-memory`, where the memory database stays, and `~/.claude/pact-backlog`, where the cross-session backlog stays, and `~/.claude/pact-auto-mode`, where auto-mode state stays. Agent-memory writes use the file tools, not the shell. PACT does not support a host whose shell cannot reach these directories. `CLAUDE_CONFIG_DIR` must be an absolute path, because PACT's shell commands do not expand a leading `~` in it.

> **Note:** Bash allow rules are intentionally omitted — they are [fragile](https://docs.anthropic.com/en/docs/claude-code/settings#permission-settings) for commands with arguments. When agents run `mkdir` or `rm` in `~/.claude/` paths, select **"Yes, and always allow from this project"** to add the rule automatically.

Without the Agent Teams `env` setting, PACT commands like `/PACT:orchestrate` and `/PACT:comPACT` cannot spawn specialist agents. A missing task-tools `env` setting stops the spawn for a different cause. See [If specialist agents will not spawn](#if-specialist-agents-will-not-spawn) below, which covers that case.

> **Note:** Agent Teams have [known limitations](https://code.claude.com/docs/en/agent-teams#limitations) around session resumption, task coordination, and shutdown behavior. See the Claude Code docs for details.

#### If specialist agents will not spawn

**Symptom.** Every attempt to start a specialist is refused, and the refusal blames a missing task assignment. Creating that task is itself impossible, because the tools that create tasks are absent from the session. The bootstrap step does not complete, so file edits and later spawns stay blocked as well. For the cause, read the vendor statement below.

**First, confirm this is what you are hitting.** In the stuck session, ask Claude:

```
Can you see all four of these tools right now: TaskCreate, TaskUpdate, TaskList,
TaskGet? If your tools load on demand, run ToolSearch with the query
select:TaskCreate,TaskUpdate,TaskList,TaskGet and tell me which of the four
are present.
```

- **Any of the four missing after the load attempt** — in the lead session, the opt-in setting below is required; start a new session after setting it. If only a spawned teammate is missing them, use the recovery tree below instead of assuming the lead setting is the cause.
- **All four present** — this is *not* the lead-session availability problem, and the setting below will not help. Use the recovery tree to find the actual cause; this check rules out one cause, not the rest.

**When the lead has the task tools but a teammate does not, or when the spawn shape is uncertain, use this ordered recovery tree.** Do not infer the cause from a harness label or start with a respawn.

Roles are explicit: the affected teammate self-helps in A and relays in G; the lead owns B–F and the final blocker report.

A. **Load deferred tools.** The actor missing Task tools runs `ToolSearch "select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage"` when it has not already run. If a teammate's tools load, it continues without a respawn. If they remain absent, the teammate reports the exact missing tools and load result to its lead when messaging permits, then stops implementation work and idles while the lead continues below. The lead's own successful ToolSearch proves only the lead's tool surface, never the teammate's.
B. **Check the lead session.** The lead checks its own four Task tools. If they are missing, the lead fixes the session opt-in/settings and must start the required new session. Never respawn a teammate for this cause; the teammate does not restart the session.
C. **Compare the call with the live Agent schema.** The lead compares its dispatch with the live schema. Current teammate creation requires an interactive session, agent teams enabled, and a named, non-fork, non-isolation Agent call. The lead corrects `Task(...)`, a missing `name`, fork/isolation, or non-interactive `-p` usage. Never add a parameter absent from the live schema or substitute subagent-definition frontmatter for an Agent argument; the teammate does not rewrite the lead's call.
D. **Confirm named-teammate creation and addressability.** The lead uses platform spawn, roster, and messaging evidence, including the teammate's exact report. A missing `config.json` alone is not failure in a config-less cloud session. A named `-p` agent is an ordinary subagent, not evidence of team formation; the lead corrects team enablement/registration instead.
E. **Apply display-mode inheritance.** The lead checks the actual teammate display mode. In-process teammates follow the lead session. For split-pane, the lead checks `--tools`/deny rules and environment forwarding through `--settings`, then corrects launch configuration before replacement; the teammate does not change it.
F. **Use the legacy-only branch only after A–E.** For an older non-TTY runtime exhibiting the #1658 symptom, only the lead follows the single operational legacy note in `pact-plugin/README.md`; the teammate never applies legacy dispatch. Do not copy its dispatch template into current guidance or treat schema presence alone as lifecycle evidence.
G. **Relay residual structured content.** If Task tools remain absent but `SendMessage` reaches `team-lead` or `main`, the teammate relays the teachback/HANDOFF content and the lead writes metadata. Acceptance/rejection ordering is unchanged; no hook suppression logic or relay marker is involved, and no respawn loop follows.
H. **Stop on messaging failure.** If `SendMessage` is also unavailable or unreachable, the teammate cannot relay and stops/idles. The lead reports the team-formation/messaging blocker with the evidence gathered above.

**The setting.** Add `CLAUDE_CODE_ENABLE_TODO_TOOLS` to the `env` block of your `~/.claude/settings.json`, alongside the Agent Teams setting, then start a new session:

```json
{
  "env": {
    "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "1",
    "CLAUDE_CODE_ENABLE_TODO_TOOLS": "1"
  }
}
```

The value is the string `"1"`, which is the form measured to work.

**Why the Agent Teams setting does not cover this.** The two values gate different things, and one does not replace the other. `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` enables Agent Teams. `CLAUDE_CODE_ENABLE_TODO_TOOLS` restores the task tools. A session with Agent Teams enabled and no task tools shows the symptom above. That is why the Agent Teams setting did not prevent it.

**Where this comes from.** The vendor documents the gate: "In Claude Code v2.1.233 and later, the following tools aren't available on Opus 4.8, Sonnet 5, Fable 5, Mythos 5, or later versions of those families unless you opt in: `TodoWrite`, `TaskCreate`, `TaskGet`, `TaskUpdate`, and `TaskList`." See [Task tool availability](https://code.claude.com/docs/en/tools-reference#task-tool-availability), which records other opt-in routes as well. This page gives the `env` block, because it persists across sessions.

**If you set `DISABLE_GROWTHBOOK` on earlier advice, it is retired, and it is not neutral.** With `CLAUDE_CODE_ENABLE_TODO_TOOLS` absent, that setting forces the declared default, and the declared default withholds the tools. So it reproduces the symptom above rather than only failing to help. It is not the one setting that does this. `DISABLE_TELEMETRY` reaches the same declared default by a different route. Those are two known routes, and not a full list.

**Setting `CLAUDE_CODE_ENABLE_TODO_TOOLS` is the remedy. Removal of a retired setting is hygiene.** The two together are measured to work, so a reader who sets the new value and keeps a retired setting is safe. A reader who removes a retired setting and sets nothing can stay blocked, because a second route reaches the same default.

The retired setting is blunt: it stops the remote configuration channel of Claude Code fully, each remotely-controlled option reverts to its built-in default, and Remote Control stops working. That channel is also the fastest route the vendor has to send a mitigation between releases. It is not a standing recommendation, so remove it. If you set it deliberately to close the remote-configuration channel, keep it and set `CLAUDE_CODE_ENABLE_TODO_TOOLS` as well, because what you keep is one cause of the symptom above.

**To remove a setting.**

To find out whether you still need a setting, delete that entry, **start a new shell, and start a new session from that shell**, then run the check above. All three steps matter, because environment values propagate asymmetrically: a value added to `settings.json` reaches processes that are already running, but removing it does not retract it from them; a value set in a shell profile only affects shells started afterwards; and a value exported by hand in a live shell survives both. Deleting the line and re-testing in place tells you nothing.

### Optional dependencies

```
# For memory system with embeddings
pip install sqlite-vec

# For n8n workflows
# Requires n8n-mcp MCP server
```

---

## Installation

### Option A: Let Claude set it up (easiest)

**Quick version** — give Claude this prompt:

```
Read the PACT setup instructions at https://github.com/Synaptic-Labs-AI/PACT-Plugin/blob/main/README.md
and help me install the PACT plugin with auto-updates enabled.
```

**Step-by-step version** — if you prefer more control, give Claude this instead:

```
Help me install the PACT plugin for Claude Code:

1. Add the marketplace: /plugin marketplace add Synaptic-Labs-AI/PACT-Plugin
2. Install the plugin: /plugin install PACT@pact-plugin
3. Enable auto-updates via /plugin → Marketplaces → pact-plugin → Enable auto-update
4. Set up the orchestrator by appending PACT's CLAUDE.md to my existing ~/.claude/CLAUDE.md
   (or create it if I don't have one)
5. Configure my settings.json per the "Enabling Agent Teams" section of this README
   (env, additionalDirectories, and permission allow rules)
6. Tell me to restart Claude Code
```

### Option B: Manual installation

**Step 1: Add the marketplace**

```
/plugin marketplace add Synaptic-Labs-AI/PACT-Plugin
```

**Step 2: Install the plugin**

```
/plugin install PACT@pact-plugin
```

**Step 3: Enable auto-updates**

- Run `/plugin`
- Select **Marketplaces**
- Select **pact-plugin**
- Enable **Auto-update**

**Step 4: Set up the Orchestrator**

The PACT Orchestrator needs to be in your global `CLAUDE.md`:

```
# If you DON'T have an existing ~/.claude/CLAUDE.md:
cp ~/.claude/plugins/cache/pact-plugin/PACT/*/CLAUDE.md ~/.claude/CLAUDE.md

# If you DO have an existing ~/.claude/CLAUDE.md, append PACT to it:
cat ~/.claude/plugins/cache/pact-plugin/PACT/*/CLAUDE.md >> ~/.claude/CLAUDE.md
```

**Step 5: Allow team file access**

Add the Agent Teams environment variable, team directory access, and PACT permission allow rules to your `~/.claude/settings.json`. See [Enabling Agent Teams](#enabling-agent-teams) for the full settings block.

> **Note:** Merge with any existing keys in your `settings.json` — don't replace the whole file.

**Step 6: Restart Claude Code**

```
exit
claude
```

### Option C: Clone for development

If you want to contribute or customize PACT:

```
git clone https://github.com/Synaptic-Labs-AI/PACT-Plugin.git
cd PACT-Plugin
claude
```

### Restart required

After installing, you **must restart Claude Code**:

1. Type `exit` or close the terminal
2. Run `claude` again

This loads all agents, hooks, and skills properly.

### Verifying installation

After restart, test with:

```
/PACT:orchestrate Hello, confirm PACT is working
```

You should see the PACT Orchestrator respond.

---

## Skills (20 modules)

PACT ships 20 skill modules — domain knowledge that loads on-demand, plus operational skills used internally by the orchestrator.

### PACT phase skills

| Skill | Triggers On |
| --- | --- |
| `pact-prepare-research` | Research, requirements, API exploration |
| `pact-architecture-patterns` | System design, C4 diagrams, patterns |
| `pact-coding-standards` | Clean code, error handling, conventions |
| `pact-testing-strategies` | Test pyramid, coverage, mocking |
| `pact-security-patterns` | Auth, OWASP, credential handling |

### Operational skills

| Skill | Purpose |
| --- | --- |
| `pact-agent-teams` | Teammate-side protocol for Agent Teams operations |
| `pact-teachback` | Teachback submission, idle, rejection, and revise mechanics |
| `pact-handoff-harvest` | Secretary harvest of completed-task HANDOFFs into pact-memory |
| `pact-memory` | Memory CRUD CLI, save-vs-update dedup, graph-enhanced search |
| `worktree-setup` | Create isolated git worktree for a feature |
| `worktree-cleanup` | Tear down a worktree after merge |
| `request-more-context` | Specialist request for additional context from the orchestrator |
| `telegram-guide` | Telegram bridge usage from inside the team |

### n8n workflow skills

| Skill | Triggers On |
| --- | --- |
| `n8n-workflow-patterns` | Workflow architecture, webhooks |
| `n8n-node-configuration` | Node setup, field dependencies |
| `n8n-expression-syntax` | Expressions, `$json`, `$node` |
| `n8n-code-javascript` | JavaScript in Code nodes |
| `n8n-code-python` | Python in Code nodes |
| `n8n-validation-expert` | Validation errors, debugging |
| `n8n-mcp-tools-expert` | MCP tool usage |

---

## Memory System

PACT includes a persistent memory system for cross-session learning. Every
memory operation goes through the `pact-memory` CLI:

```bash
# Save context, decisions, lessons learned
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" save '{
    "context": "Building authentication system",
    "goal": "Add JWT refresh tokens",
    "lessons_learned": ["Always hash passwords with bcrypt"],
    "decisions": [{"decision": "Use Redis", "rationale": "Fast TTL"}],
    "entities": [{"name": "AuthService", "type": "component"}]
}'

# Semantic search across all memories
python3 "${CLAUDE_SKILL_DIR}/scripts/cli.py" search "rate limiting"
```

**Features:**

- Local SQLite database with vector embeddings
- Graph network linking memories to files
- Semantic search across sessions
- Additive list merge on update (lessons grow monotonically; scalars replace)
- Prefix-based ID lookup (7+ chars, case-insensitive; ambiguous prefix refused)
- Pinned memories in CLAUDE.md gated by `pin_caps_gate` with eviction via `/PACT:prune-memory`
- Auto-prompts to save after significant work

**Storage:** `~/.claude/pact-memory/` (persists across projects)

---

## Telegram Bridge (Optional)

Stay connected to your Claude Code sessions from Telegram. The bridge runs as an opt-in MCP server and provides four tools:

- **`telegram_notify`** — Send one-way notifications (HTML/Markdown)
- **`telegram_ask`** — Ask a blocking question with inline keyboard buttons; accepts text or voice replies
- **`telegram_check_replies`** — Poll for queued replies to notifications (non-blocking)
- **`telegram_status`** — Health check (connection, uptime, voice availability)

Messages are prefixed with `[ProjectName]` so you can track multiple sessions. Voice replies are transcribed via OpenAI Whisper (optional).

**Setup:** Run `/PACT:telegram-setup` and follow the interactive prompts. See [telegram-setup.md](pact-plugin/commands/telegram-setup.md) for details.

---

## Project Structure

### Plugin installation (recommended)

When installed as a plugin, PACT lives in your plugin cache:

```
~/.claude/
├── CLAUDE.md                   # Orchestrator (copy from plugin)
├── plugins/
│   └── cache/
│       └── pact-plugin/
│           └── PACT/
│               └── 4.10.0/     # Plugin version
│                   ├── agents/
│                   ├── commands/
│                   ├── skills/
│                   ├── hooks/
│                   ├── protocols/
│                   └── reference/
├── pact-memory/                # Memory database (shared)
│   ├── memory.db
│   └── models/
│       └── all-MiniLM-L6-v2.gguf
└── pact-sessions/              # Session journals (per-host)
    └── {slug}/
        └── {session_id}/
            └── session-journal.jsonl
```

### Your project

```
your-project/
├── CLAUDE.md                   # Project-specific config (optional)
└── docs/
    ├── plans/                  # Implementation plans
    ├── architecture/           # Design documents
    ├── decision-logs/          # Implementation decisions
    └── preparation/            # Research outputs
```

### Development clone

If you cloned this repo for development/contribution:

```
PACT-Plugin/
├── .claude-plugin/
│   └── marketplace.json        # Self-hosted marketplace definition
├── pact-plugin/                # Plugin source (canonical)
│   ├── .claude-plugin/
│   │   └── plugin.json         # Plugin definition
│   ├── agents/                 # 12 specialist agents + 1 orchestrator
│   ├── commands/               # 15 PACT workflow commands
│   ├── skills/                 # 20 skill modules
│   ├── hooks/                  # Lifecycle automation (27 top-level + shared/ + refresh/)
│   ├── protocols/              # 22 coordination protocols
│   ├── reference/              # VSM glossary
│   ├── telegram/               # Telegram bridge MCP server
│   ├── templates/              # Settings and environment-model templates
│   └── tests/                  # 147 test files
└── docs/
```

---

## Configuration

Runtime options — the `PACT_*` environment variables (e.g. `PACT_PR_GREEDY_FIX`, `PACT_AUTONOMOUS_SCOPE_DETECTION`) — are documented in [`pact-plugin/reference/config.md`](pact-plugin/reference/config.md). The section below covers `CLAUDE.md` orchestrator configuration.

### CLAUDE.md

The `CLAUDE.md` file configures the orchestrator. Key sections:

```
# MISSION
Act as PACT Orchestrator...

## S5 POLICY (Non-Negotiables)
- Security: Never expose credentials
- Quality: Tests must pass before merge
- Ethics: No deceptive content
- Integrity: Never fabricate user input or assume consent
- Delegation: Always delegate to specialists

## PACT AGENT ORCHESTRATION
- When to use each command
- How to delegate effectively
```

### Customization

1. **Add project-specific context** to your project's `CLAUDE.md`
2. **Create project-local skills** in your project's `.claude/skills/` (Claude Code feature)
3. **Create global skills** in `~/.claude/skills/` for use across all projects
4. **Fork the plugin** if you need to modify agents or hooks for your domain

---

## Upgrading from v3.x to v4.0

PACT v4.0 is a **breaking change**. The orchestrator persona delivery model migrated from CLAUDE.md routing → `--agent` flag. Sessions launched without the new flag (or one of the convenience patterns that sets it) will run as default Claude Code, not as the PACT Orchestrator.

### What changed

| Aspect | v3.x (CLAUDE.md routing) | v4.0 (`--agent` flag) |
| --- | --- | --- |
| **Persona delivery** | `Skill("PACT:bootstrap")` invoked from CLAUDE.md `PACT_ROUTING` block | Agent body delivered directly via `--agent PACT:pact-orchestrator` |
| **Invocation** | Plain `claude` in a PACT project (CLAUDE.md routing did the work) | `claude --agent PACT:pact-orchestrator` (or settings.json / `pact` script convention) |
| **Bootstrap mechanics** | Multi-step skill chain loaded protocol files at runtime | Persona body inline at session start; protocols loaded lazily on demand |
| **CLAUDE.md routing block** | Required (`PACT_ROUTING` block injected by `session_init`) | Removed — block is stripped on session start during the v4.0.x–v4.2.14 deprecation window |
| **Session-start ritual** | Bundled into the bootstrap skill chain (loaded protocols + ran ritual together) | Restored as a ritual-only `/PACT:bootstrap` command + `bootstrap_gate.py` injection (persona delivery is now via `--agent`; the command performs the ritual only) |

### What you need to do

1. **Restore plain-`claude` ergonomics via one of three paths**:
  - **Per-project (recommended for your PACT projects)** — add to your project's `.claude/settings.json`:

```json
{
  "agent": "PACT:pact-orchestrator"
}
```
Plain `claude` in the project root then auto-loads PACT.

  - **Global (recommended for cross-project use)** — symlink the bundled `pact` script onto your `PATH`:

```
ln -s "$HOME/.claude/plugins/cache/pact-plugin/PACT/<version>/pact-plugin/bin/pact" \
      "$HOME/.local/bin/pact"
```
Then `pact` invokes a PACT-loaded session from anywhere. Replace `<version>` with the installed version (`ls ~/.claude/plugins/cache/pact-plugin/PACT/`).

  - **Manual flag (no setup)** — invoke `claude --agent PACT:pact-orchestrator` every time.
2. **Don't be confused by the silent muscle-memory failure**: if you type `claude` in your PACT project from v3.x muscle memory and your `.claude/settings.json` doesn't have the `agent` key set, you'll get default Claude Code without the orchestrator persona. The session will work, just without PACT. Add the settings.json entry once and the muscle memory works again.
3. **Your CLAUDE.md migration is mostly automatic** — one manual cleanup step for direct v3.x upgraders. Specifically:
  - **Project CLAUDE.md `PACT_ROUTING` block — manual removal for direct v3.x → v4.3.0+ upgraders**: v4.0.x through v4.2.14 shipped an orphan-stripper that auto-removed the stale `<!-- PACT_ROUTING_START ... --> ... <!-- PACT_ROUTING_END -->` block from your project CLAUDE.md on each session start. The stripper retired in v4.3.0 (no v4.2.15 was released; the deprecation-window-closing version is v4.3.0). If you ran any v4.0.x, v4.1.x, or v4.2.0–v4.2.14 session, the block is already gone. If you upgrade directly from v3.x to v4.3.0+ without an interim session, delete the `<!-- PACT_ROUTING_START ... -->` ... `<!-- PACT_ROUTING_END -->` block from your project CLAUDE.md manually before first session start.
  - **Other PACT-managed sections continue unchanged**: `## Current Session` (auto-managed by session_init), `## Retrieved Context`, `## Pinned Context`, and `## Working Memory` (all auto-managed by the pact-memory skill) keep working as in v3.x. Your saved memories, pinned context, and working memory are not touched by the upgrade.
  - **Structural migration is idempotent**: if your project CLAUDE.md uses the v3.x layout (no `PACT_MANAGED_START`/`PACT_MANAGED_END` outer boundary), v4.0.x wraps PACT-managed content in the new boundary structure on first session start. Runs once; subsequent sessions detect the structure is current and skip the migration.
  - **Your global `~/.claude/CLAUDE.md` is user-owned**: PACT does NOT auto-modify the global file. Any custom content you added there manually persists untouched.
4. **Restart Claude Code** after upgrading the plugin.

### Why the change

Empirical investigation (documented in plugin memory chain `4fa2311 → 27aa95e`) found the v3.x bootstrap-via-CLAUDE.md model fragile under context compaction — protocol files loaded by the bootstrap skill weren't reliably restored when the session was compacted, leading to silent governance loss. The `--agent` flag delivers persona content via a different durability tier (system prompt) that survives compaction architecturally rather than relying on lazy reload. Lazy-load fidelity for protocol detail (the orchestrator's pre-commitment + imperative cross-references) was empirically validated in the manual launch-and-isolation runbook before the v4.0.0 release tag.

---

## Upgrading from v2.x to v3.0

PACT v3.0 is a **breaking change**. The agent execution model migrated from subagents to **Agent Teams** — a flat team of coordinated Claude Code instances with shared task lists and direct inter-agent messaging.

### What changed

| Aspect | v2.x (Subagents) | v3.0 (Agent Teams) |
| --- | --- | --- |
| **Execution model** | Subagents within a single session | Independent Claude Code instances per specialist |
| **Communication** | Results returned to orchestrator only | Teammates message each other directly |
| **Task tracking** | Orchestrator-managed | Shared task list with self-coordination |
| **Lifecycle** | Ephemeral (one task, then gone) | Persistent (remain as consultants after their phase) |

### What you need to do

1. **Enable Agent Teams** in your `settings.json` (see [Enabling Agent Teams](#enabling-agent-teams))
2. **Update CLAUDE.md**: Re-copy the orchestrator config from the plugin — the orchestration instructions changed significantly

```
# Back up your existing CLAUDE.md first
cp ~/.claude/CLAUDE.md ~/.claude/CLAUDE.md.bak
# Then re-copy from the updated plugin
cp ~/.claude/plugins/cache/pact-plugin/PACT/*/CLAUDE.md ~/.claude/CLAUDE.md
```
If you have custom content in `~/.claude/CLAUDE.md`, manually merge the updated PACT section (between `<!-- PACT_START -->` and `<!-- PACT_END -->` markers) instead of overwriting.

3. **Restart Claude Code**

---

## Contributing

1. Fork the repository
2. Create a feature branch
3. Make changes following PACT principles
4. Run `/PACT:peer-review` for multi-agent code review
5. Submit PR

---

## License

MIT License - See [LICENSE](LICENSE) for details.

---

## Links

- [Claude Code Documentation](https://code.claude.com/docs)
- [Report Issues](https://github.com/Synaptic-Labs-AI/PACT-Plugin/issues)
- [VSM Background](https://en.wikipedia.org/wiki/Viable_system_model)
- [Conversation Theory (Pask)](https://en.wikipedia.org/wiki/Conversation_theory)
