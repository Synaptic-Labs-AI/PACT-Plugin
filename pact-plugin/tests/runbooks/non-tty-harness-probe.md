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
F. **Replace the failed teammate once, after a correction.** Do this only
   when C, D or E corrected the call or its launch. The lead stops the
   failed teammate with `TaskStop`, by name, or by the agent ID its spawn
   returned when it had no name. The lead treats a not-found error as
   already stopped, leaves its tasks open under the same owner, and spawns
   one replacement: the corrected call, with the tasks' owner as its name
   and the same prompt. The lead sends nothing to the stopped teammate
   between the stop and the respawn. If C, D and E corrected nothing, or the
   replacement also lacks Task tools, do not respawn: go to G. The teammate
   never changes the dispatch.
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
