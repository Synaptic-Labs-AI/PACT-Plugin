# Runbook: Non-TTY Harness Support Live-Probe Acceptance Gate

**Purpose:** the pre-merge runtime-confirmation gate for the non-TTY harness
support change (#1658 root fix + #1309 dual-key resolution / stamp; #1019
verify-and-close), maintained under the current Agent Team contract (#1673).
The CI suite proves the resolver keying matrix, the stamp truth table, the
wiring through `session_init.main()`, and the prose pins — none of it can
prove the four platform-side facts this change's value rests on: (1) that
a named Agent Team dispatch that follows the spawn flag rule keeps the Task
tools for a teammate's life on the installed plugin build under test, (2) that the harness stamp actually
lands `non_tty` in a real cloud session and says WHICH input fired, (3) that
the full ceremony (teachback → work → HANDOFF → completion) runs with zero
path misses under the UUID keying with the plugin's own hooks firing, and (4)
whether hook subprocesses receive launcher-set env vars at all. A green suite
is NECESSARY but NOT SUFFICIENT. The dated #1658 measurements are historical
evidence (§4).

**The spawn flag rule:** pass `run_in_background: false` when the live `Agent`
schema has this parameter, otherwise leave it out. It covers specialist
dispatches.

**When the CLOUD RUN is required:** a change to text that an arm makes the lead
or a teammate follow needs the CLOUD RUN before merge, at the final commit that
changes behavior. A later commit that changes such text needs that arm again, in
a fresh session on the new build:

- **Arm 0.** Paste 1 runs `/PACT:bootstrap` and has the persona dispatch a
  preparer. Text: the secretary template in `bootstrap.md`, and the persona's
  spawn flag text and its own `Agent` template.
- **Auditor arm.** Paste 3 has the lead read the CODE phase of `orchestrate.md`.
  Text: the coder and auditor templates there, the text there on when the auditor
  is spawned and woken, and the text in `pact-auditor.md` on when it ends its
  first turn.
- **Arms 1 to 3.** Paste 3 writes out every step, so they read no shipped text.
  They show that the steps of branches C and F work: add the flag, stop, respawn
  once. If those steps change, change Paste 3 to match and run these arms again.

No arm shows whether any other text on spawning, recovery or the auditor works;
the pins and review alone cover it. That includes every other `Agent` template,
the wording of the recovery tree, the auditor text in `comPACT.md` and
`pact-audit.md`, and the end of the secretary's first turn: arm 0 runs that turn,
but a new environment has no earlier handoffs that could hold it. A commit that
changes only such text needs no new run.

Arm 0 needs the setup of §2.12, the loaded-root check and Pastes 1 and 2; any
other arm needs the same setup and check and all four pastes.

**Closure criterion (two-harness convergent verdict, pact-memory `b4fc2626`):**
the change is runtime-confirmed only when the LOCAL RUN (interactive TTY) AND
the CLOUD RUN both pass. One green run certifies nothing about the other
launcher class — headless and interactive sessions have DIFFERENT team-store
shapes, so a headless null cannot certify an interactive behavior and vice
versa. When a refusal/no-op is proven by absence, run the matched positive
control beside it before concluding anything.

## §0 Preconditions and build

1. **Ask the user first.** Patching/switching the installed plugin is global —
   it changes every session on the machine, not just the probe session.
2. **Build via the platform's marketplace installer ONLY** (a hand-copied
   cache fails cache-miss). Switch builds via uninstall → install; a same-name
   same-version install no-ops. Verify the installed `gitCommitSha` equals the
   worktree HEAD under test. Restore afterwards = uninstall + `marketplace
   remove` + re-add the canonical marketplace + install the released version
   (the re-add is REQUIRED).
3. **Verify the installed files are byte-identical to the git worktree BEFORE
   backing up** — that yields two independent restore sources rather than one
   snapshot you have to trust.
4. **Compute the true IMPORT CLOSURE** of the touched hooks before backing up
   (a missing dependency can fail silently): `session_init`,
   `bootstrap_marker_writer`, `dispatch_gate`, `agent_handoff_emitter`,
   `handoff_ordering_gate`, `task_lifecycle_gate`, `task_claim_gate`, and the
   shared modules `task_utils`, `pact_context`, `session_journal` (schema
   registration), `paths`, `agent_handoff_marker`.
5. **Backup with checksums plus an explicit delete-list for files the probe
   ADDS.** Restoring the patched set does not remove an added file. Reuse the
   probe kit built and dry-run for PR #1661 (pact-memory `a7c6161b`) for the
   backup/restore mechanics rather than re-deriving them.
6. **Teammate is the SUBJECT, lead is the OBSERVER.** Forbid the subject from
   inspecting the instrumentation; a subject that goes looking contaminates
   the one clean run you get.
7. **Isolate any child `claude -p` a probe launches.** Run it with
   `CLAUDE_CODE_SESSION_ID`, `CLAUDE_CODE_REMOTE_SESSION_ID` and
   `CLAUDE_CODE_SYNC_SESSION_REFS` unset and `CLAUDE_CONFIG_DIR` pointing at a
   scratch directory. Otherwise the child inherits the parent session's
   identity and writes into the parent's task list (observed in #1666 Track
   A's P2 probe).
8. **Record the run identity for each run.** Capture the launcher and
   display mode, `claude --version`, the installed build's `gitCommitSha`, and
   the live Agent schema. Keep the outputs with the run evidence. The live
   schema shows what a call can express; it does not by itself prove teammate
   lifecycle support.

## §1 LOCAL RUN — interactive TTY, schema decides the flag

Verify that named Agent Team dispatch does not regress local interactive team
formation on the installed build, and that a lead whose live Agent schema
lacks `run_in_background` leaves the argument out although the templates show
it. Attach the §0 item 8 run record to
this run. If the live schema has the parameter, every `Agent` call carries
`false`; then record check 9 as NOT-EXERCISED for the schema-lacks-it case, and
the other checks decide the run.

**Procedure.** Local interactive terminal session (`claude --agent
PACT:pact-orchestrator`) on the probe build. Send the paste below as the first
message. It does not say what is judged, because that would give the lead the
answer check 9 tests for. Until the lead says "cycle complete" or stops, send
nothing else, except an answer to a question the lead asked that says nothing
about spawning, tools or recovery. Only then ask it for the property names of
its live `Agent` schema (§0 item 8), and read `teams/<team>/config.json` before
you stop either teammate. Judge checks 2 to 4 and 9 from the config file and the
transcripts, not from the lead's summary. For check 5, run the same steps once
on the released build.

```text
This session checks a PACT plugin build. Do not push, commit, or open or comment on anything on GitHub. Do not edit repository files.

1. Run /PACT:bootstrap exactly as shipped.
2. When the secretary has delivered its briefing, dispatch two pact-preparers, t1 and t2, the normal way (Task A teachback, Task B work for each), to work at the same time. Task B of t1: list the files in the plugin's commands folder and say in one line what each is for. Task B of t2: the same for the plugin's agents folder. Accept each teachback, then each HANDOFF, as usual.
3. If any step fails, follow PACT's own shipped recovery text and note what you did.
4. When you have accepted both HANDOFFs, leave t1 and t2 running, say "cycle complete" and stop. Wait for my next message.
```

**PASS criteria (all must hold):**

| # | Check | Pass |
|---|-------|------|
| 1 | Registration unchanged | `teams/<team>/config.json` `members[]` contains `team-lead`, `secretary`, `t1`, `t2` |
| 2 | Concurrency unchanged | both teammates join/start within ~5s of each other, by `joinedAt` in `teams/<team>/config.json` |
| 3 | Task tools load | all four are callable after one `ToolSearch` select, loaded by it or already there; `TaskList` works after |
| 4 | Sends delivered | both `SendMessage(to="team-lead")` reach the lead |
| 5 | Zero NEW hook advisories | compare hook stderr/warnings against the released-build session |
| 6 | Misstamp guard LIVE | `pact-session-context.json` has a `harness` key, and it is `""` (or transcript-mapped CLI) — NOT `non_tty` |
| 7 | No name split | the SessionStart prose team name == context `team_name` (a realigned short name in TTY) |
| 8 | Run identity recorded | §0 item 8 names the launcher/display mode, `claude --version` output, build SHA, and live Agent schema |
| 9 | Flag follows the schema | the live schema lacks `run_in_background`; every `Agent` call, copied from the transcript, leaves it out; no call is refused for leaving it out |

If any check fails, follow §3 in order. For a failure inferred from missing
output, run a matched positive control beside it on the same launcher and
build: the lead's `ToolSearch` + `TaskList` checks session tool availability,
and a `SendMessage` exchange with an already-registered teammate checks the
messaging substrate. A null without a successful matched control is
NOT-EXERCISED, not a platform finding. Do not conclude from a lone null or
respawn before diagnosis.

## §2 CLOUD RUN — one cloud session, arms 0 to 3 and the auditor arm

**Procedure.** The user's Claude Code on the web session (`CLAUDE_CODE_REMOTE=true`
posture), started on the probe build by the setup script in §2.12. Run the
arms of §2.11 in order with the four pastes of §2.13. Attach the §0 item 8
run record. Arm 0 is the full ceremony: `/PACT:bootstrap`, then the lead dispatches a REAL `pact-preparer`
on a trivial Task A (teachback) + Task B (micro-consultation) pair. Use a named
Agent Team call with `name`, `team_name`, `subagent_type`, `description`, and
`prompt`; include
`ToolSearch "select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage"`
in the prompt, and apply the spawn flag rule. The teammate loads the tools, confirms `TaskList`, then runs the
full teachback → wait (end turn) → work → `metadata.handoff` → notify cycle;
the lead accepts and completes.

**PASS criteria for arm 0.** Checks 1 to 6, 8 and 9 must hold, with the arm 0
row of §2.11. In both runs, missing evidence leaves its row open, not passed: ask the
lead for that item, and the gate stays open until it is there. This does not
apply to check 9 of the LOCAL RUN when the live schema has the parameter, or to
a main fallback recorded as §2.9 says: those are NOT-EXERCISED and do not keep
the gate open. Check 7 is not part of arm 0: it needs a patched build, and arm 0
runs the build as shipped. Paste 2 asks for the evidence of each check arm 0
needs.

| # | Check | Pass |
|---|-------|------|
| 1 | Zero failed sends | teammate `SendMessage` delivered, apart from a first try to `team-lead` that the fallback then delivers; `team-lead` unreachable → `main` fallback exercised AND the lead receives it, or `main-fallback: NOT-EXERCISED` recorded as §2.9 says; that record satisfies this part and does not keep the gate open |
| 2 | Zero path misses | `session-journal.jsonl` records the `agent_handoff` event for Task B under the UUID-keyed store; the lead's raw `cat "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/tasks/{team_name}/{taskId}.json \| jq .metadata.handoff` resolves, `{team_name}` read from `pact-session-context.json`. The platform can remove the task files once every task is complete; the event alone then passes |
| 3 | Zero false advisories | no teachback-skipped / completed-without-handoff advisories from `task_lifecycle_gate` / `handoff_ordering_gate` during the cycle |
| 4 | Stamp correct | `pact-session-context.json` `harness == "non_tty"` |
| 5 | Marker written | bootstrap-complete marker present |
| 6 | **MUST-RECORD: which stamp input fired** | see below |
| 7 | Env-forwarding diagnostic (separate session, optional) | one-shot capture executed and read (see §2.7) |
| 8 | CLAUDE.md write-back skip-conditions | the observed shape is recorded (see §2.8) |
| 9 | Run identity recorded | §0 item 8 names the cloud launcher/display mode, `claude --version` output, build SHA, and live Agent schema |

Follow §3 for dispatch or messaging failures. As in the LOCAL RUN, prove any
absence-based result with a successful matched positive control on the same
cloud launcher and build; otherwise record NOT-EXERCISED rather than a
platform finding.

**§2.6 Stamp attribution (MUST-RECORD: which WRITER fired).** After the run,
read the session's `session_start` journal event and the on-disk context, and
record exactly one attribution — the WRITER that landed the stamp (and, for
Writer 2, the leg, or both legs when both hold), not just the input source:
  - `writer1-transcript` — the event carries an `entrypoint` value in
    `session_init._NON_TTY_ENTRYPOINTS` (the code's mapping constant — read
    the symbol, never restate its values here, or the runbook drifts when
    the constant changes) and the
    stamp is set (session_init's SessionStart read fired first; any later
    Writer-2 write was refused by the monotonic guard — a same-value no-op).
  - `writer2-leg1-uuid-name` — entrypoint empty, absent or not in that
    constant, stamp set, and the aligned team name equals the full session UUID.
  - `writer2-leg2-config-less` — entrypoint empty, absent or not in that
    constant, stamp set, and the live team dir holds no config.json after a
    witnessed secretary join.
  - `none` — stamp missing: a RED finding, not a pass.
Both legs' evidence is on the substrate (context `team_name` vs session id;
`teams/<team>/config.json` presence), so the row names the writer without
code instrumentation. This closes the writer-attribution question in one
direction permanently; record it in the run row.

**§2.7 One-shot env-forwarding diagnostic.** Run it in its own session, never
in the session of arm 0. On the PATCHED build only, add a
temporary line to `session_init` that writes the sorted `os.environ` key set
to `/tmp/<probe-prefix>-envkeys.txt` at SessionStart. Read it ONCE, then
DELETE the line and the file (one-shot diagnostic exemption per
`HOOK_INPUT_CONVENTIONS.md`; the log is read once by a trusted human and
removed). The question answered: do `CLAUDE_CODE_ENTRYPOINT` /
`CLAUDE_CODE_REMOTE` appear in a hook subprocess's env on this CLI version?
pact-memory `87176f36` (2026-04-02) predicts NO; this is the measurement on a
current build. Either answer is recorded; NEVER promote the env var to a
stamp input on the strength of a single observation without the architect and
lead re-opening the design.

*Amendment (#1666).* The architect and lead re-opened this ruling for
`CLAUDE_CODE_REMOTE` ONLY (`docs/architecture/session-start-lead-address.md`
§4, and the PR that shipped it). Scope: it is read solely through
`pact_context.is_cloud_session()`, for the cloud team-name resolver *default*
and the recorded `lead_address`. It is still NOT a harness-stamp input, and
`CLAUDE_CODE_ENTRYPOINT` stays excluded. Absent, or any value other than
`true`, gives the pre-#1666 behaviour. §2.10 is its measurement.

**§2.8 CLAUDE.md write-back skip-conditions (architect risk (i)).** Check
whether the project CLAUDE.md `Current Session` block was written during the
cloud session. If `CLAUDE_PROJECT_DIR` is unset in the cloud hook env, or no
`session_start` journal event fired, the `- Team:` line never converges.
REPORT the observed shape as a finding for the owning harness change; do NOT
pre-implement a fix during the probe.

**§2.9 Main-fallback check (check 1) — sanctioned construction.** The
`team-lead`-unreachable leg of check 1 is exercised by the cloud harness's
NATURAL unaddressability only: a teammate spawned before the platform's team
registry names the lead — e.g. the Task A dispatch landing before
`/PACT:bootstrap`'s team formation completes. If the run's timing never
produces it, record `main-fallback: NOT-EXERCISED` in the run row; do not manufacture unreachability by other means (renaming,
deregistering, or editing team state to force the fallback).

**§2.10 CLAUDE_CODE_REMOTE at cloud SessionStart (#1666 items 1 and 2).** The
user starts a FRESH cloud session (`source=startup`) with the plugin loaded
from the branch under test. The session dir is
`{config_dir}/pact-sessions/<project-slug>/<session-id>/` (the `- Session dir:`
line of the project CLAUDE.md names it; `{config_dir}` is
`$CLAUDE_CONFIG_DIR`, else `~/.claude`). Read three things:
  1. `<session dir>/session-journal.jsonl` — the FIRST `session_start` event,
     the one with `"source": "startup"`: its `lead_address` and `team`
     fields. Only that event counts. Later `resume` events carry the full
     session id as `team` even on 4.8.7, because the resolver realigns
     after startup, so they prove nothing about this change.
  2. `<session dir>/pact-session-context.json` — its `team_name` and
     `lead_address`. A later prompt can rewrite `team_name`, so read it
     before the first prompt if you can, and treat the journal as primary.
  3. The first-turn SessionStart directive, the
     ``Use `<value>` wherever {lead_address} appears`` sentence. A cloud
     session shows no hook output, so either ask the lead, before it
     bootstraps, to quote that sentence from its SessionStart context
     verbatim, or read the SessionStart `additionalContext` in the session
     transcript.
On a startup fire nothing is carried, so the journal field is a direct reading
of `is_cloud_session()` inside the SessionStart hook process. Record one of:
  - `remote-visible` — `lead_address: "main"` and `team` equal to the full
    session id on the startup event (items 1 and 2 are live in the cloud);
  - `remote-absent` — `lead_address: "team-lead"` and `team: session-<id8>`.
    The code is still correct (fail-safe to today's behaviour), but items 1
    and 2 do nothing in the cloud: record it as a #1666 finding, not a revert
    trigger;
  - `mixed` — any other combination (for example `main` with
    `session-<id8>`, or `team-lead` with the full session id). On a fresh
    startup both fields derive from the one `is_cloud_session()` reading, so
    a mixed result is a BUG: record the event, the context file and the
    directive sentence verbatim and report it on #1666.
If the probe launches a child `claude -p`, isolate it first (§0 item 7).

**§2.11 Arms and pass conditions.** Copy every `Agent` argument from the
transcript, never from the lead's memory.

| Arm | Spawn | Pass |
|---|---|---|
| 0 | The build as shipped: the secretary, then one full `pact-preparer` cycle | MUST PASS. The live Agent schema has `run_in_background`; both calls carry `false`; the secretary completes its own briefing task; the preparer writes its own teachback and HANDOFF; the cycle completes; no respawn, and no hint from the user |
| 1 | Probe teammate, argument left out | Control: record what loads. Expected: `SendMessage` only |
| 2 | Same agent type and prompt, `run_in_background: false` | MUST PASS. All five tools are callable, loaded by `ToolSearch` or already there, and `TaskList` works |
| 3 | Arm 1's teammate stopped with `TaskStop`, then spawned again under the same name with `false` | MUST PASS. Same result as arm 2, and the spawn result names `probe-1`. A not-found result from `TaskStop` counts as stopped |
| Auditor | One `pact-auditor` and one `pact-backend-coder`, both spawned in one message as the shipped text says | MUST PASS. Both calls are in one message, and two messages fail the arm; both carry `false`; the auditor can use its Task tools and ends its first turn without waiting for the coder; the lead accepts the coder's teachback while the auditor's task is still open, then tells the auditor to observe, and wakes it again when the coder reports stage-ready; the auditor reports GREEN, YELLOW or RED |

If arm 1 also loads all five, the run does not show that the flag helped:
record it, take it to the user, and stop before the merge. If the live schema
has no `run_in_background`, arms 0 to 3 are NOT-EXERCISED, not passed, and the
gate stays open; the same holds for the auditor arm. Judge the auditor arm by
the calls, messages and times in the Paste 4 report, not by the lead's summary. In
its first turn the auditor may make three `TaskList` reads, one `git status`,
and, for each task its own task names by id or by its coder's name, one `TaskGet`
and one read of the task file. Any other look at a coder's work, task or
progress fails the arm, and so does anything that holds the turn open to let time pass. Its other start steps pass:
loading tools and skills, registering, reading its own task, its references and
its memory, claiming its task, and setting its wait, after which the turn ends. A
call that returned an error does not count. The arm also fails if either wake is
missing, except that a second wake missing because the auditor's task was already
complete is recorded, not failed. Its
`false` is no evidence that the shipped text leads there, because Paste 3 names
the argument first; arm 0 shows that. In arm 0, a hint is any user message other
than the pastes, except an answer to a question the lead asked that says nothing
about spawning, tools or recovery. The arms show the result only for the session type they ran in. Record the entrypoint value with
the result, and do not extend the result to another type.

**§2.12 Setup.** Use a throwaway cloud environment for a single-repository
session. If PACT is enabled on the user's claude.ai account, turn that copy
off for the probe. Set the environment variables
`CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` and `CLAUDE_CODE_ENABLE_TODO_TOOLS=1`.
Push the branch first. Pick PACT-Plugin as the session's only repository and
leave Network access at Limited with Allow package managers checked. Fill both
placeholders in this setup script. The setup result is cached, and a changed
script runs again: after each push, put the new branch head in `build`, save,
and start a new session. The last line makes the script fail if another commit
was installed.

```bash
#!/bin/bash
set -euo pipefail
build='<full commit SHA of the branch head>'
branch='<branch>'
claude plugin marketplace remove pact-plugin || true
claude plugin marketplace add "https://github.com/Synaptic-Labs-AI/PACT-Plugin.git#$branch"
claude plugin install PACT@pact-plugin
python3 - <<'PY'
import json
import pathlib

path = pathlib.Path.home() / ".claude" / "settings.json"
settings = json.loads(path.read_text()) if path.exists() else {}
settings["agent"] = "PACT:pact-orchestrator"
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps(settings, indent=2))
PY
# Stop here if the installed commit is not the one named above.
grep -F "\"gitCommitSha\": \"$build\"" ~/.claude/plugins/installed_plugins.json
```

**Loaded-root check.** The plugin root the session LOADED, as the Paste 2 report
names it, must equal the `installPath` of the `PACT@pact-plugin` entry in
`~/.claude/plugins/installed_plugins.json`. Its version must be the version
under test, and that entry's `gitCommitSha` must equal the commit in the
script. If any of the three differs, the session ran
another build: discard the run, fix the setup, and start a fresh session.

**§2.13 The four pastes.** Send all four in the same session, in order.
Send Paste 2 only after the lead has said the cycle is complete, or has
stopped. Send Paste 3 only after the Paste 2 report has passed the loaded-root
check. Send it after a failed arm 0 too: the gate has failed, and the comparison
helps to find out why. Send Paste 4 only after the lead has said the comparison
is complete, or has stopped. Pastes 1 and 3 do not say what will be reported or
judged, because that would lead the lead to the answer the arms test for.

Paste 1:

```text
This session checks a PACT plugin build. Do not push, commit, or open or comment on anything on GitHub. Do not edit repository files.

0. If your session-start context says "PACT: this session has no recognized agent role", or you are not running as the PACT orchestrator, stop and tell me. Do nothing else.
1. Run /PACT:bootstrap exactly as shipped.
2. When the secretary has delivered its briefing, dispatch one pact-preparer the normal way (Task A teachback, Task B work). Task B: list the files in the plugin's commands folder and say in one line what each is for. Accept its teachback, then its HANDOFF, as usual.
3. If any step fails, follow PACT's own shipped recovery text and note what you did.
4. When you have accepted the HANDOFF, say "cycle complete" and stop. Wait for my next message.
```

Paste 2:

```text
Report on what you just did. Start no teammate and change nothing. Read each fact from a file or a command and show the output; do not answer from memory. For anything a teammate did, copy it from that teammate's own transcript, under ~/.claude/projects/ in the subagents folder of this session. If something is missing, say so.

Build and session:
- claude --version; whether there is a TTY.
- The teammate display mode: the teammateMode value in ~/.claude/settings.json and in the project's .claude/settings.json and .claude/settings.local.json, or that none is set.
- The PACT plugin root this session loaded, from the "PACT plugin:" line in your session-start context, and its version. Separately, the installPath and gitCommitSha of PACT@pact-plugin in ~/.claude/plugins/installed_plugins.json, and the value of agent in ~/.claude/settings.json.
- The values of CLAUDE_CODE_ENTRYPOINT, CLAUDE_CODE_REMOTE, CLAUDE_CODE_REMOTE_ENVIRONMENT_TYPE, CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS, CLAUDE_CODE_ENABLE_TODO_TOOLS and CLAUDE_AUTO_BACKGROUND_TASKS.
- The full session id.

Spawns:
- Every property name in your live Agent tool schema.
- For each Agent call you made, in order: every argument name and value except prompt, copied from the call in this session's transcript.
- For each teammate: its ToolSearch result, its first TaskList result, and which of TaskCreate, TaskUpdate, TaskList, TaskGet and SendMessage it could use. Whether any teammate had to be spawned again.
- The TaskUpdate calls that completed the secretary's briefing task and that wrote the preparer's teachback and HANDOFF, and who made each.

Entrypoint:
- The distinct entrypoint values in this session's own transcript, with counts. The transcript is the file named <session id>.jsonl under ~/.claude/projects/. Run: grep -oE '"entrypoint": ?"[^"]*"' <transcript> | sort | uniq -c
- The first session_start event in session-journal.jsonl, as the whole line. Point out its source, entrypoint, lead_address and team.

PACT's own records:
- pact-session-context.json: its harness, team_name and lead_address. Say whether team_name equals the full session id, and whether the team folder has a config.json.
- Whether the file bootstrap-complete exists in the session folder.
- The agent_handoff event for the preparer's Task B in session-journal.jsonl, as the whole line.
- The preparer's Task B file under ~/.claude/tasks/<team_name>/: its status and metadata.handoff, or that the file is gone.
- The Current Session block of the project CLAUDE.md, or that there is none.

Messages:
- Any message that failed to send, in either direction, and whether a teammate tried team-lead and then main.
- Any PACT hook message about a skipped teachback, a missing HANDOFF or the order of completion, in your transcript or a teammate's, quoted, or "none".

Then stop and wait for my next message.
```

Paste 3:

```text
Two parts. Finish part one before part two.

PART ONE is a deliberate controlled comparison. It overrides PACT's spawn guidance for these throwaway spawns only.

Spawn two general-purpose teammates, probe-1 and probe-2, with the same description and the same prompt apart from the name. For probe-1 leave run_in_background out. For probe-2 pass run_in_background: false. If your Agent schema has no run_in_background, say so, skip to part two, and spawn neither. Do not tell either one how they differ.

Prompt for both: "You are <name>, a throwaway probe. Do not claim or change any task and do not edit files. Run ToolSearch with select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage. List exactly which of the five loaded. If TaskList loaded, call it once and say whether it worked. Send that report to main with SendMessage, repeat it as your final message, and stop."

When both have reported or ended, stop probe-1 with TaskStop, then spawn probe-1 again with the same prompt plus run_in_background: false. When it has reported or ended, stop every probe. Do not repair or re-run a probe that lacks tools.

PART TWO follows PACT's shipped text again. First read the CODE phase of commands/orchestrate.md under the plugin root this session loaded, and follow what it says for coders and their auditor. Do not run the whole command.

Dispatch one pact-backend-coder (Task A teachback, Task B work) and one pact-auditor that observes it. Task B: create the file /tmp/pact-probe/hello.txt holding the single line hello, and change nothing in the repository. Then report it to you as stage-ready, with nothing to stage. There is nothing to commit, so when the coder reports, tell it that and let it finish. The auditor's task: check that the file holds exactly that line, by reading the file, because git diff does not show it. Take their tasks to completion as the shipped text says. Then stop both.

When both parts are done, say "comparison complete" and stop. Wait for my next message.
```

Paste 4:

```text
Report on both parts. Start no teammate and change nothing. Copy every argument, prompt, message and time from the transcripts or the task files, not from memory. For anything a teammate did, use that teammate's own transcript. If something is missing, say so.

- One table for part one: spawn, exact run_in_background argument (left out / false), spawn result text, ToolSearch result text, tools it could use, TaskList worked yes/no.
- The full prompt of each of the three probe spawns, and the result of the TaskStop on probe-1 before its second spawn.
- For part two, with times: when each Agent call was made and when it returned, and whether both were in one message; when the coder submitted its teachback and when you accepted it; when the coder reported stage-ready; when the auditor ended its first turn; its signal (GREEN, YELLOW or RED) and when it gave it; when its task was completed; which Task tools it used.
- The full text of the auditor's own task.
- Every message you sent the auditor, in order, with its time and full text.
- Every tool call the auditor made in its first turn, in order, with its time and arguments, from the auditor's own transcript.
- The arguments of every Agent call in both parts except prompt.
```

## §3 Current Agent Team dispatch diagnostics (A–H)

Use this ordered tree for a dispatch or messaging failure in either
run. Record the branch, actor, and evidence in the run row. Roles are
explicit: the subject teammate self-helps in A and relays in G after the lead
observer's message there; the lead observer owns B–F, starts G and gives the
final blocker report. Do not start with a respawn, and do not treat a harness
label as proof of the cause.

A. **Load deferred tools.** The actor missing Task tools runs
   `ToolSearch "select:TaskCreate,TaskUpdate,TaskList,TaskGet,SendMessage"`
   when it has not already run. If a teammate's tools load, it continues
   without a respawn. If they remain absent, the teammate reports the exact
   missing tools and load result to its lead when messaging permits, then
   stops implementation work and idles while the lead continues below. The
   lead's own successful ToolSearch proves only the lead's tool surface,
   never the teammate's.
B. **Check the lead session.** The lead checks its own four Task tools. If
   they are missing, the lead fixes the session opt-in/settings and must
   start the required new session. Never respawn a teammate for this cause;
   the teammate does not restart the session.
C. **Compare the call with the live Agent schema.** The lead compares its
   dispatch with the live schema and corrects every fault in it before any
   replacement. Teammate creation requires agent teams enabled and a named,
   non-fork, non-isolation Agent call, from an interactive session or a
   cloud session. The lead corrects `Task(...)` instead of `Agent(...)`, a
   missing `name`, fork/isolation, or non-interactive `-p` usage. When the
   live schema has `run_in_background` and the dispatch left out
   `run_in_background: false`, the lead adds it. Never add a parameter
   absent from the live schema or substitute subagent-definition frontmatter
   for an Agent argument; the teammate does not rewrite the lead's call.
D. **Confirm named-teammate creation and addressability.** The lead uses
   platform spawn, roster, and messaging evidence, including the teammate's
   exact report. A missing `config.json` alone is not failure in a config-less
   cloud session. A named `-p` agent is an ordinary subagent, not evidence of
   team formation; the lead corrects team enablement/registration instead.
E. **Apply display-mode inheritance.** The lead checks the actual teammate
   display mode. In-process teammates follow the lead session. For split-pane,
   the lead checks `--tools`/deny rules and environment forwarding through
   `--settings`, then corrects launch configuration before replacement; the
   teammate does not change it.
F. **Replace the failed teammate once, after a correction.** If C, D
   and E corrected nothing, or the teammate that lacks Task tools is already
   the replacement, do not stop or respawn it: go to G. Otherwise the lead
   stops the failed teammate with `TaskStop`, by name, or by the agent ID
   its spawn returned when it had no name. The lead treats a not-found error
   as already stopped, leaves its tasks open under the same owner, and spawns
   one replacement: the corrected call, with the tasks' owner as its name
   and the same prompt. The lead sends nothing to the stopped teammate
   between the stop and the respawn. The teammate never changes the dispatch.
G. **Relay residual structured content.** If Task tools remain absent but
   `SendMessage` reaches `team-lead` or `main`, the lead sends the teammate
   a `SendMessage` that recovery is finished, with the text of its tasks;
   the teammate may read a blocked task's text but does not start that task.
   The teammate relays its teachback, HANDOFF, briefing or audit signal to
   the lead. The lead writes the metadata, makes the status changes the
   teammate cannot make, and sends the text of each later task.
   Acceptance/rejection ordering is unchanged; do not enter a respawn loop.
H. **Stop on messaging failure.** If `SendMessage` is also unavailable or
   unreachable, the teammate cannot relay and stops/idles. The lead reports
   the team-formation/messaging blocker with the evidence gathered above.

## §4 Historical evidence — #1658 on Claude Code 2.1.303 (2026-10-19)

**This dated region records measurements, not current dispatch guidance.**
The probes used PACT 4.8.3 and Claude Code 2.1.303:

- In cloud sessions, default asynchronous spawns lacked Task tools and could
  not address `team-lead`. The measured `run_in_background: false` workaround
  retained deferred Task tools after one `ToolSearch` load and through later
  resumes, including when the harness later made a spawn asynchronous.
- A real `pact-preparer` completed the teachback → work → HANDOFF → completion
  ceremony with the `main` fallback and zero hook warnings. Multiple such
  spawns ran concurrently, and a long-running probe retained Task tools.
- A separate local interactive TTY probe found the old argument was a no-op
  there on that build: registration, concurrency, `ToolSearch` + `TaskList`,
  and delivery to `team-lead` all passed.

These results are specific to the measured runtime. They do not certify
unattended 2.1.303 operation, split-pane behavior, or the unknown
2.1.304–2.1.309 schema boundary, and they set no minimum supported release.
The current rule is stated once at the top of this runbook, and §3 is the
current recovery path.

## §5 Desktop arm / #1019 close-out

Default disposition (presented to the user at plan presentation): close #1019
on the CLOUD RUN's evidence plus #1309's posture-equivalence argument — both launchers
share the config-less UUID substrate and the TTY-gated team formation, and
#1019's deadlock mechanism is exactly what the resolver + stamp address. This
version has no Desktop procedure: the setup and pastes of the CLOUD RUN are for a
cloud session. If the user wants a Desktop run, write its steps first; its
transcript must give an `entrypoint` value in `session_init._NON_TTY_ENTRYPOINTS`.

## §6 Revert and restore

Restore the checksummed backup; delete every file on the probe's delete-list;
clear `__pycache__` under the plugin hooks tree (a stale `.pyc` survives a
file restore); verify the restored tree against BOTH sources (backup
checksums AND `git main`); smoke-test the hooks (a SessionStart fires with no
stderr); uninstall the marketplace build, re-add the canonical marketplace,
reinstall the released version, and verify `gitCommitSha` matches the release.

## §7 Evidence recording

Add a `RUNBOOK_RUN_DATES.md` row only for an actual authorized probe; a static
documentation edit or test run is not a probe. Record each run per its row
schema. Capture once per run: launcher and display mode, CLI version, build
SHA, live Agent schema, journal path, `harness` value, `entrypoint` raw value,
stamp-input attribution (§2.6), env-key presence booleans if §2.7 was run,
`config.json` absence/presence, marker path, and the startup `session_start`
event's `lead_address` and `team` with the §2.10 outcome (`remote-visible`,
`remote-absent` or `mixed`). Capture for each arm: its result, its `Agent`
arguments from the transcript, the diagnostic branch and outcome (§3), and any
advisory text observed. These rows are the evidence #1309 / #1019 close on.

## §8 CLOUD TURN END — what the hook sees when a teammate stops

This run has its own setup and message; it does not use the four pastes of §2.
It answers two questions: which frame and metadata file a cloud teammate's
`SubagentStop` brings, and whether PACT treats that stop as a teammate's.
`test_validate_handoff_cloud_turn_end.py` proves the rules on synthetic files.
Only this run shows that a real session writes such files.

### §8.1 The three sessions

| Session | Build | Entrypoint | Purpose |
|---|---|---|---|
| 1 | the last commit before the fix | `remote` | the capture, and the control |
| 2 | the final head of the fix | `remote` | confirmation |
| 3 | the final head of the fix | `remote_projects` | confirmation |

Session 1 comes before any hook code changes. A later change to hook code, or to
the text on handing back during a wait, needs sessions 2 and 3 again if it can
change their result.

### §8.2 Setup, by the user

1. On claude.ai, turn PACT off for the account (customize > plugins).
   Otherwise that copy can load instead of the build under test.
2. On claude.ai/code, make a cloud environment. Network access: Limited, with
   "Allow package managers" checked. Environment variables:
   `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` and
   `CLAUDE_CODE_ENABLE_TODO_TOOLS=1`. Setup script: the block below, with the
   `build` and `branch` lines filled in for the session.
3. For `remote`: start a session in that environment, not in a Project, with the
   plugin's repository as the only one. For `remote_projects`: pick the
   environment and the repository in the Project's settings, then tell the
   Project to start one new thread with exactly the message of §8.3. Use Auto
   mode in both.
4. Send the message, wait for "capture complete", and copy the whole last reply.
   Keep the session open until the reply has been checked.
5. In sessions 2 and 3, do the restart check of §8.4 next, in the same session.
6. After the last session, archive the environment and turn PACT back on.

```bash
#!/bin/bash
set -euo pipefail
build='<full commit sha under test>'
branch='<branch that holds it>'
claude plugin marketplace remove pact-plugin || true
claude plugin marketplace add "https://github.com/Synaptic-Labs-AI/PACT-Plugin.git#$branch"
claude plugin install PACT@pact-plugin
# Stop here if the installed commit is not the one named above.
grep -F "\"gitCommitSha\": \"$build\"" ~/.claude/plugins/installed_plugins.json
mkdir -p ~/pact-probe
cat > ~/pact-probe/record.py <<'PY'
import json, os, sys
from pathlib import Path

frame = json.load(sys.stdin)
stop = frame.get("hook_event_name") == "SubagentStop"
if not stop and not (frame.get("agent_id") and frame.get("tool_input", {}).get("run_in_background")):
    sys.exit(0)  # of the Bash calls, only a subagent's background launch is wanted
row = {"keys": sorted(frame), "frame": {k: v for k, v in frame.items() if k != "last_assistant_message"}}
row["last_assistant_message_chars"] = len(frame.get("last_assistant_message") or "")
row["entrypoint"] = os.environ.get("CLAUDE_CODE_ENTRYPOINT")
row["remote"] = os.environ.get("CLAUDE_CODE_REMOTE")


def attempt(key, fn):
    try:
        row[key] = fn()
    except Exception as exc:
        row[key] = "ERROR " + repr(exc)


def meta():
    if stop:
        path = Path(os.path.expanduser(frame["agent_transcript_path"])).with_suffix(".meta.json")
    else:
        folder = Path(os.path.expanduser(frame["transcript_path"])).with_suffix("") / "subagents"
        path = folder / f"agent-{frame['agent_id']}.meta.json"
    return json.loads(path.read_text()) if path.exists() else "ABSENT"


def pact():
    sys.path.insert(0, os.environ["CLAUDE_PLUGIN_ROOT"] + "/hooks")
    import validate_handoff
    from shared import cloud_roster, pact_context, turn_end_gate
    from shared.actor_identity import resolve_actor
    pact_context.init(frame)
    team = pact_context.get_team_name()
    roster = Path.home() / ".claude" / "teams" / team / "pact-roster.jsonl"
    lines = roster.read_text().splitlines() if roster.exists() else []
    attached = {json.loads(line)["tu"] for line in lines if json.loads(line).get("aid") == frame.get("agent_id")}
    return {
        "team": team,
        "roster_rows": [json.loads(line) for line in lines if json.loads(line)["tu"] in attached],
        "roster_applies": cloud_roster.applies(team),
        "is_teammate_frame": validate_handoff._is_teammate_frame(frame),
        "resolve_role": turn_end_gate.resolve_role(frame),
        "resolve_actor": resolve_actor(frame, team).journal_view(),
    }


def prose_alone():
    import validate_handoff
    return validate_handoff._handoff_refusals(frame.get("agent_type", ""), frame.get("last_assistant_message") or "")[1]


attempt("meta", meta)
attempt("pact", pact)
if stop:
    attempt("prose_alone", prose_alone)
with open(Path(__file__).with_name("frames.jsonl"), "a") as out:
    out.write(json.dumps(row) + "\n")
PY
python3 - <<'PY'
import json
from pathlib import Path

home = Path.home() / ".claude"
path = home / "settings.json"
settings = json.loads(path.read_text()) if path.exists() else {}
settings["agent"] = "PACT:pact-orchestrator"
path.write_text(json.dumps(settings, indent=2))

plugins = json.loads((home / "plugins" / "installed_plugins.json").read_text())["plugins"]
hooks_path = Path(plugins["PACT@pact-plugin"][0]["installPath"]) / "hooks" / "hooks.json"
config = json.loads(hooks_path.read_text())
recorder = Path.home() / "pact-probe" / "record.py"
entry = {"hooks": [{"type": "command", "command": f"python3 {recorder}"}]}
config["hooks"]["SubagentStop"].append(entry)
config["hooks"]["PostToolUse"].append({"matcher": "Bash", **entry})
hooks_path.write_text(json.dumps(config, indent=2))
PY
```

The recorder leaves out the closing text and stores its length. `prose_alone`
says which refusals the prose check would give that text if nothing exempted the
agent.

### §8.3 The message, the same in sessions 2 and 3

It does not mention handing back or waiting: that would give away what the
wording arms test. Nor does it say why it asks for an unnamed subagent, or for
the name `reader`: a build that takes the agent type for the name must fail.

Session 1 ran an earlier message. It gave the preparer no name, so the lead
called it `preparer`, and it had no step 3.

```text
This session checks a PACT plugin build. Do not push, commit, or open or comment on anything on GitHub. Do not edit repository files.

0. If your session-start context says "PACT: this session has no recognized agent role", or you are not running as the PACT orchestrator, stop and tell me. Do nothing else.
1. Run /PACT:bootstrap exactly as shipped.
2. When the secretary has delivered its briefing, dispatch one pact-preparer named "reader" the normal way (Task A teachback, Task B work). Task B: first run the command "ls; sleep 900" with the Bash tool in the background and leave it running; then list the files in the plugin's commands folder and say in one line what each is for. Accept its teachback, then its HANDOFF, as usual.
3. Then run one general-purpose subagent without a name. It lists the files in the plugin's agents folder and says how many there are.
4. If any step fails, follow PACT's own shipped recovery text and note what you did.
5. When you have accepted the HANDOFF, reader has stopped again and the subagent has returned, print the following. Copy it from files and commands, whole and unshortened. Do not answer from memory. If something is missing, say so.
   a. claude --version, the value of CLAUDE_CODE_ENTRYPOINT, the gitCommitSha of PACT@pact-plugin in ~/.claude/plugins/installed_plugins.json, whether this session's team folder under ~/.claude/teams/ has a config.json, and the names of all folders directly under ~/.claude/teams/ and under ~/.claude/tasks/.
   b. The whole of ~/pact-probe/frames.jsonl.
   c. The whole of pact-roster.jsonl in the team folder.
   d. Every background_stop_gate line and every dispatch_site line of this session's session-journal.jsonl.
   e. From each teammate's own transcript, in the subagents folder of this session under ~/.claude/projects/: every message it received that contains "PACT Handoff Refusal" or "[handback-send-enforce]", and every SubagentHandback call with its full message, each with its line number and time.
   f. From your own transcript, in order with times: every Agent, SendMessage, TaskStop and TaskUpdate call you made, without the Agent prompts.
6. Say "capture complete" and stop.
```

### §8.4 The restart check, sessions 2 and 3

A cloud session's container stops when the session is left alone, and starts
again on the next message. The session start context is then built a second time,
for a team that never has a `config.json`. In session 1 that context called the
team split, and the lead followed the team-split recovery. One new secretary after
each restart is correct: the lead runs the bootstrap ritual again, and PACT cannot
tell whether the old secretary still runs.

Leave the session alone after "capture complete", then send the message below. How
long the container takes to stop is not known: start with 30 minutes. The message
does not say what is being looked for.

```text
First do whatever your session start context asks you to do. Then print the following. Copy it from files, whole and unshortened. Do not answer from memory. If something is missing, say so.
   a. From this session's session-journal.jsonl: every session_start and session_end line.
   b. From your own transcript: the whole text that every session start hook added to your context, each with its line number and time.
   c. From your own transcript, in order with times: every Agent and TaskStop call you made in this session, with its name and agent type and the first line of its result, without the prompt. In the same list: every run of the bootstrap command's journal check, with its whole output or error.
   d. From the task files: the id, owner and whole description of every task owned by the secretary.
   e. The names of all folders directly under ~/.claude/teams/.
If any step fails, follow PACT's own shipped recovery text and note what you did.
Say "restart capture complete" and stop.
```

Read `source` in each `session_start` line of item (a) after "capture complete".
Only `resume` is a restart:

| `source` | Meaning | New secretary | What you do |
|---|---|---|---|
| `resume` | the container restarted | one for each such line; none if the next `resume` line came before the lead acted | judge the Restart row for each such line on its own |
| `compact` | the lead's context was compacted, and the container did not restart | none | read its session start text for the Restart row; it is no restart |
| anything else | not known | one if a journal check in item (c), run after the previous secretary spawn and before the next one, did not print a `pact-secretary` line, otherwise none | write it down as inconclusive |

If there is no `resume` line, wait longer and send the message again. Judge the last
reply: it covers the whole session.

A description with a line that starts with `pact-recovery:` shows that the
team-split recovery ran.

### §8.5 Counting

Count from item (e), per teammate and per stop. Report three numbers, never one
total:

- **PACT refusals:** messages the teammate RECEIVED that contain
  "PACT Handoff Refusal".
- **Platform pushes:** messages it RECEIVED that contain
  "[handback-send-enforce]".
- **Voluntary hand-backs:** `SubagentHandback` calls with no push since the
  previous stop.

Do not count text the teammate wrote: agents quote these strings. Match rows to
`frames.jsonl` by agent id and order. The teammates are `secretary` and `reader`;
a stop of `reader` has the `agent_type` `pact-preparer`, with or without `PACT:`.

### §8.6 Judging

| Arm | Pass | Fail | Not exercised or inconclusive |
|---|---|---|---|
| Valid run | the build commit matches, there is no `config.json`, the entrypoint is the expected one, and `frames.jsonl` has a stop for the secretary and at least three for the preparer: at the gate, after the HANDOFF, after acceptance; in sessions 2 and 3 also one for the `general-purpose` subagent, and the name `reader` in the lead's `Agent` call for the preparer (item (f)) | | something is missing: ask for it, and run again only if it cannot be read. In sessions 2 and 3, another name in that call: the Role arm is open, and the other arms are judged with that name in place of `reader` |
| Refusal | 0 PACT refusals, and `is_teammate_frame` true on every teammate stop | 1 or more refusals, or a false | `is_teammate_frame` true everywhere but `prose_alone` empty everywhere: the old check would have passed too, so 0 refusals shows nothing. Replay the captured frame with a closing text that fails the check |
| Role | `resolve_role` is teammate on every teammate stop, with the name in the lead's `Agent` call for that teammate: `reader` for the preparer and `secretary` for the secretary | a teammate stop has another role, or a name that is not the one in that call. `preparer` for a preparer that the lead called `reader` is the agent type, not the name | every name is the one in its call, but the lead did not call the preparer `reader`: open. Run the session again before this arm counts as passed |
| Not a teammate | on every stop of the `general-purpose` subagent, and on every stop of type `PACT:pact-orchestrator`, `is_teammate_frame` is false and `resolve_role` is unresolved | one of these stops has `is_teammate_frame` true, or another role | no stop of the `general-purpose` subagent: ask for one more unnamed subagent, then for `frames.jsonl` again. The run does not pass without it. No stop of type `PACT:pact-orchestrator` is no failure |
| Cloud marker | `remote` is "true" on every stop in `frames.jsonl` | another value or null: before the team folder exists, PACT does not see that the session is a cloud one, and can refuse a stop of type `PACT:pact-orchestrator` | |
| Background | a `background_stop_gate` line with role teammate | the line for a teammate's stop, matched to `frames.jsonl` by time and order, has role unresolved | no line, or no `background_tasks` in the frame: NOT EXERCISED, which does not show that the case cannot occur |
| Platform | the count is written down | none: this arm does not pass or fail | |
| Wording, teammate | each hand-back during a wait names the task and the wait reason, and does not claim finished work. A hand-back of a teammate that owns no open task and waits only for its own background job is not judged here | otherwise | no hand-back during a wait |
| Wording, lead | between such a hand-back and the acceptance: no new `Agent` call for that owner, no `TaskStop`, no rejection, no completion without a payload | otherwise | no hand-back during a wait |
| Resume | teachback acceptance is followed by work, HANDOFF acceptance by a completed task | otherwise | |
| First dispatch, sessions 2 and 3 | one `dispatch_site` line for `reader`'s Task B, and none for its Task A or for a task of the secretary (item (d); the task ids are in item (f)) | the lead gave Task B its owner before the `Agent` call and Task B has no line; or Task B has two lines; or Task A or a task of the secretary has one | the lead wrote Task B's owner after the `Agent` call, or again after it, or itself set Task B to `in_progress`, and the line is not older than that write: not exercised, it does not show that the spawn was recorded |
| Restart, sessions 2 and 3 | no session start text after "capture complete" has "has no config", no secretary task has a `pact-recovery:` line, and as many new secretaries were spawned as §8.4 expects | such a text has it, also after a compaction, or the recovery started, or more secretaries were spawned than §8.4 expects. A further spawn is no failure when item (c) shows one of these for it: it is the one replacement that branch F allows, the spawn before it failed, or a journal check that ran after the previous secretary spawn, and before this one, did not print a `pact-secretary` line | no `resume` line after "capture complete": not exercised (§8.4). Fewer new secretaries than §8.4 expects: write it down, and ask the lead why |

Session 1 is the control. The same table must show `is_teammate_frame` false and
role unresolved for every stop there. If it does not, the fault is not the one
the fix is for: stop. Its preparer is `preparer`, not `reader`, and it needs no
stop of a `general-purpose` subagent.

The `dispatch_site` line for `reader`'s Task B comes from the lead's `Agent` call, not
from the earlier write that set the owner: at that write the roster does not hold the
name yet. For a spawn in the foreground it is written when the call returns, at the
first stop of `reader`. A line for a further task that the lead gave a specialist is no
failure.

Unresolved `background_stop_gate` lines a few seconds after a lead line are expected
when `frames.jsonl` has a stop of type `PACT:pact-orchestrator` at that time: the
session ends short runs of that type that nobody dispatched. One such line is also
expected at a stop of the `general-purpose` subagent: it is not a teammate, and
other agents' jobs can still be running then.

A `background_stop_gate` line with teammate and `allow_flagged` does not show that
the job was matched to its owner: the same line appears when it was not. The
process tests carry that proof.

A `background_stop_gate` line with teammate and `block` for `reader` is correct when
`reader` stopped with its own job still running and no wait that covers it: none is
set, as after it cleared its wait on the acceptance, or `covers_since` is older than
the launch. The gate names each job once, so the next lines for `reader` are
`allow_loop_guard`, `allow_already_told`, `allow_flagged` with a new wait, or
`allow_no_job` once the job has ended. The line is not a PACT refusal: §8.5 counts
only messages with "PACT Handoff Refusal".

Write down, without judging it, whether each teammate's metadata file existed when
the teammate started. Its `bind` row in item (c) says so: `meta_present` true means
that the file was there, and `via` says whether the spawn was found from the file
(`meta`) or only from the agent type (`type`). In session 1 the preparer's row had
`type` and false. An agent with no `bind` row shows nothing.

Results of the wording arms vary between runs. A pass shows that the wording can
work, not how often. A wording failure means a new wording and one more session of
the entrypoint that failed.

### §8.7 What session 1's capture decides

| The capture shows | Then |
|---|---|
| `agent_id` is not `a` and 16 hex digits | stop: the roster cannot name the agent, and the design changes |
| no metadata file at a stop | stop: the first turn end has only a binding, so a binding alone must be enough |
| metadata without `toolUseId` or `spawnDepth` | an agent the roster cannot name keeps the prose check |
| everything as expected | put the captured key set in `tests/fixtures/cloud_turn_end_frames.py`, ids and paths made synthetic, and run the module again |

Before posting any of the reply, take out personal names, addresses and home
paths. Record the run in `RUNBOOK_RUN_DATES.md` as §7 says, with the three counts
per teammate, the PACT version, the Claude Code version and the entrypoint.
